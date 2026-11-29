from django.db.models.signals import post_save, pre_save, post_delete
from django.dispatch import receiver
from django.db import transaction
from django.db.models import Q
from app.models.transactions import SalesItem
from app.models.products import Inventory, ProductUnitPrice
from app.models.transactions import StockMovement
from app.models.transactions import InventoryBatch
from datetime import date

@receiver(post_save, sender=SalesItem)
def update_inventory_on_sale(sender, instance, created, **kwargs):
    with transaction.atomic():
        unit_price = ProductUnitPrice.objects.filter(product=instance.product, unit=instance.unit).first()
        
        conversion_factor = unit_price.conversion_factor if unit_price else 1.0
        
        inventory, _ = Inventory.objects.get_or_create(
            product=instance.product,
            store=instance.order.store
        )
        
        quantity_base = instance.quantity * conversion_factor
        
        if created:
            # FIFO: Deduct from oldest, non-expired batches first
            batches = InventoryBatch.objects.filter(
                Q(expiry_date__gte=date.today()) | Q(expiry_date__isnull=True),product=instance.product,
                store=instance.order.store,
                remaining_quantity__gt=0,
                
            ).order_by('expiry_date', 'received_date')
            to_deduct = quantity_base
            
            for batch in batches:
                print(f"Batch {batch.id}")
                if batch.remaining_quantity >= to_deduct:
                    batch.remaining_quantity -= to_deduct
                    batch.save()
                    break
                else:
                    to_deduct -= batch.remaining_quantity
                    batch.remaining_quantity = 0
                    batch.save()
            
            inventory.quantity_in_stock -= quantity_base
            inventory.save()
            
            StockMovement.objects.create(
                product=instance.product,
                store=instance.order.store,
                transaction_type='OUT',
                quantity=-quantity_base,
                transaction_id=instance.order.id,
                note='Sale',
                units_in_stock=inventory.quantity_in_stock,
                user=getattr(instance.order, 'recorded_by', 'system')
            )
        else:
            if hasattr(instance, '_old_quantity'):
                diff = instance.quantity - instance._old_quantity
                diff_base = diff * conversion_factor
                
                if diff_base > 0:
                    batches = InventoryBatch.objects.filter(
                        product=instance.product,
                        store=instance.order.store,
                        remaining_quantity__gt=0,
                        expiry_date__gte=date.today()
                    ).order_by('expiry_date', 'received_date')
                    to_deduct = diff_base
                    
                    for batch in batches:
                        if batch.remaining_quantity >= to_deduct:
                            batch.remaining_quantity -= to_deduct
                            batch.save()
                            break
                        else:
                            to_deduct -= batch.remaining_quantity
                            batch.remaining_quantity = 0
                            batch.save()
                    
                    inventory.quantity_in_stock -= diff_base
                    inventory.save()
                    
                    StockMovement.objects.create(
                        product=instance.product,
                        store=instance.order.store,
                        transaction_type='OUT',
                        quantity=-diff_base,
                        transaction_id=instance.order.id,
                        note='Sale (update)',
                        units_in_stock=inventory.quantity_in_stock,
                        user=getattr(instance.order, 'recorded_by', 'system')
                    )
                elif diff_base < 0:
                    batches = InventoryBatch.objects.filter(
                        product=instance.product,
                        store=instance.order.store
                    ).order_by('-expiry_date', '-received_date')
                    to_return = -diff_base
                    
                    for batch in batches:
                        batch.remaining_quantity += to_return
                        batch.save()
                        break
                    
                    inventory.quantity_in_stock -= diff_base
                    inventory.save()
                    
                    StockMovement.objects.create(
                        product=instance.product,
                        store=instance.order.store,
                        transaction_type='IN',
                        quantity=-diff_base,
                        transaction_id=instance.order.id,
                        note='Sale (update, return)',
                        units_in_stock=inventory.quantity_in_stock,
                        user=getattr(instance.order, 'recorded_by', 'system')
                    )

@receiver(pre_save, sender=SalesItem)
def store_old_quantity_sales(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_instance = SalesItem.objects.get(pk=instance.pk)
            instance._old_quantity = old_instance.quantity
        except SalesItem.DoesNotExist:
            instance._old_quantity = 0
    else:
        instance._old_quantity = 0

@receiver(post_delete, sender=SalesItem)
def update_inventory_on_sale_delete(sender, instance, **kwargs):
    # Stock for cancelled sales/items was already returned by
    # return_stock_to_inventory(); returning it again would double-count.
    if instance.is_cancelled or instance.order.is_cancelled:
        return

    returned_qty = instance.base_quantity  # BASE UNITS, not the UI quantity
    if not returned_qty and instance.quantity:
        # Legacy rows saved before base_quantity existed
        unit_price = ProductUnitPrice.objects.filter(product=instance.product, unit=instance.unit).first()
        returned_qty = int(instance.quantity * (unit_price.conversion_factor if unit_price else 1))
    if not returned_qty:
        return

    with transaction.atomic():
        inventory = Inventory.objects.select_for_update().filter(
            product=instance.product,
            store=instance.order.store
        ).first()

        if inventory:
            inventory.quantity_in_stock += returned_qty
            inventory.save()

            # Keep batches in step with inventory so transfers can still
            # draw on this stock (apply_inventory_changes uses batches).
            latest_batch = InventoryBatch.objects.filter(
                product=instance.product,
                store=instance.order.store
            ).exclude(unit_cost=0).order_by('-received_date').first()
            InventoryBatch.objects.create(
                product=instance.product,
                store=instance.order.store,
                quantity=returned_qty,
                remaining_quantity=returned_qty,
                unit_cost=latest_batch.unit_cost if latest_batch else 0,
                expiry_date=None,
                purchase_order_item=None
            )

            StockMovement.objects.create(
                product=instance.product,
                store=instance.order.store,
                transaction_type='IN',
                quantity=returned_qty,
                transaction_id=instance.order.id,
                note='Sale (delete)',
                units_in_stock=inventory.quantity_in_stock,
                user=getattr(instance.order, 'recorded_by', 'system')
            )