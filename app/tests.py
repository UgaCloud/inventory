"""Regression tests for stock-integrity fixes (see git history, Nov 2026)."""
import json
from django.test import TestCase
from django.contrib.auth.models import User
from django.urls import reverse

from app.models.products import Product, UnitOfMeasure, ProductUnitPrice, StoreLocation, Inventory
from app.models.transactions import (
    InventoryBatch, Sales, SalesItem, StockTransfer, StockTransferItem, TransferRequest,
)


class StockIntegrityRegressionTests(TestCase):
    """Transfer item deletion, sale deletion and atomic transfer completion."""

    def setUp(self):
        self.user = User.objects.create_superuser('t', 't@example.com', 'pw')
        self.client.force_login(self.user)
        self.piece = UnitOfMeasure.objects.create(name='Piece', abbreviation='pc')
        self.carton = UnitOfMeasure.objects.create(name='Carton', abbreviation='ctn')
        self.p = Product.objects.create(name='Sugar')
        ProductUnitPrice.objects.create(product=self.p, unit=self.piece, conversion_factor=1, price=100)
        ProductUnitPrice.objects.create(product=self.p, unit=self.carton, conversion_factor=10, price=1000)
        self.a = StoreLocation.objects.create(name='Alpha')
        self.b = StoreLocation.objects.create(name='Beta')
        Inventory.objects.create(product=self.p, store=self.a, quantity_in_stock=100)
        InventoryBatch.objects.create(product=self.p, store=self.a, quantity=100,
                                      remaining_quantity=100, unit_cost=50)

    def stock(self, store):
        return Inventory.objects.get(product=self.p, store=store).quantity_in_stock

    # Fix 1 -------------------------------------------------------------
    def test_deleting_pending_transfer_item_does_not_create_stock(self):
        st = StockTransfer.objects.create(from_store=self.a, to_store=self.b, status='pending')
        item = StockTransferItem.objects.create(stock_transfer=st, product=self.p, quantity=2, units=self.carton)
        self.assertEqual(self.stock(self.a), 100)
        item.delete()
        self.assertEqual(self.stock(self.a), 100)
        st.delete()
        self.assertEqual(self.stock(self.a), 100)

    # Fix 2 -------------------------------------------------------------
    def make_sale(self):
        sale = Sales.objects.create(store=self.a, recorded_by=self.user, total_amount=2000, balance=2000)
        SalesItem.objects.create(order=sale, product=self.p, unit=self.carton, quantity=2, sale_price=1000)
        return sale

    def test_delete_sale_returns_base_units(self):
        sale = self.make_sale()
        self.assertEqual(self.stock(self.a), 80)
        r = self.client.post(reverse('sales_delete_view', args=[sale.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Sales.objects.filter(pk=sale.pk).exists())
        self.assertEqual(self.stock(self.a), 100)  # was 82 before the fix

    def test_delete_sale_via_get_is_refused(self):
        sale = self.make_sale()
        self.client.get(reverse('sales_delete_view', args=[sale.pk]))
        self.assertTrue(Sales.objects.filter(pk=sale.pk).exists())
        self.assertEqual(self.stock(self.a), 80)

    def test_cancelled_sale_not_double_returned(self):
        sale = self.make_sale()
        ok, msg = sale.cancel_sale(self.user, 'test')
        self.assertTrue(ok, msg)
        self.assertEqual(self.stock(self.a), 100)
        self.client.post(reverse('sales_delete_view', args=[sale.pk]))
        self.assertTrue(Sales.objects.filter(pk=sale.pk).exists())
        sale.delete()  # even a direct delete must not return stock again
        self.assertEqual(self.stock(self.a), 100)

    # Fix 3 -------------------------------------------------------------
    def post_status(self, st, status):
        return self.client.post(reverse('update_transfer_status', args=[st.pk]),
                                data=json.dumps({'status': status}), content_type='application/json')

    def test_complete_transfer_moves_stock_and_syncs_request(self):
        tr = TransferRequest.objects.create(requested_by=self.user, from_store=self.a, to_store=self.b,
                                            status='in_transit')
        st = StockTransfer.objects.create(from_store=self.a, to_store=self.b, status='in_transit',
                                          transfer_request=tr)
        StockTransferItem.objects.create(stock_transfer=st, product=self.p, quantity=3, units=self.carton)
        r = self.post_status(st, 'completed')
        self.assertEqual(r.status_code, 200, r.content)
        st.refresh_from_db(); tr.refresh_from_db()
        self.assertEqual(st.status, 'completed')
        self.assertTrue(st.inventory_changes_applied)
        self.assertEqual(tr.status, 'completed')
        self.assertEqual(self.stock(self.a), 70)
        self.assertEqual(self.stock(self.b), 30)

    def test_failed_completion_rolls_back_status(self):
        InventoryBatch.objects.all().update(remaining_quantity=5)  # batches out of sync
        tr = TransferRequest.objects.create(requested_by=self.user, from_store=self.a, to_store=self.b,
                                            status='in_transit')
        st = StockTransfer.objects.create(from_store=self.a, to_store=self.b, status='in_transit',
                                          transfer_request=tr)
        StockTransferItem.objects.create(stock_transfer=st, product=self.p, quantity=3, units=self.carton)
        r = self.post_status(st, 'completed')
        self.assertEqual(r.status_code, 400)
        st.refresh_from_db(); tr.refresh_from_db()
        self.assertEqual(st.status, 'in_transit')  # still retryable
        self.assertFalse(st.inventory_changes_applied)
        self.assertEqual(tr.status, 'in_transit')
        self.assertEqual(self.stock(self.a), 100)
