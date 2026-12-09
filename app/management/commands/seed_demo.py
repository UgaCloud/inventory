"""
Fill an empty database with a sample business for the demo: products with
prices and stock, suppliers, customers, purchases, about six weeks of
sales, customer payments, expenses and bank deposits, so every page and
report has something to show.

    python manage.py seed_demo              # does nothing if there are sales
    python manage.py seed_demo --days 30

Records go through the same code as the app's own pages (sales, purchase
receiving, customer payments), each made "on" its day; the cash flows,
journal and daily cash summaries are then rebuilt from them.

Logins: with DEMO_PASSWORD set, three users can sign in with it:
demo (Admin), cashier (Sales) and storekeeper (Stores). Without it they are
created without a usable password. Later runs only bring their password up
to date with DEMO_PASSWORD.
Run load_defaults (or loaddata defaults) first.
"""
import os
import random
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from app.models.customers import Customer, Payment
from app.models.expense import Expense, ExpenseCategory
from app.models.finance import BankAccount, BankTransaction, PaymentMethod
from app.models.human_resource import Role
from app.models.organization import OrganizationSetting
from app.models.products import Category, Inventory, Product, ProductUnitPrice, StoreLocation, UnitOfMeasure
from app.models.suppliers import Supplier
from app.models.transactions import PurchaseOrder, PurchaseOrderItem, Sales, SalesItem

# name, category, base unit, (bulk unit, units per bulk), cost, retail, wholesale, supplier, sells/day
PRODUCTS = [
    ('Sugar 1kg', 'Groceries', 'Kilogram', ('Bag', 25), 4200, 5500, 5200, 0, 6),
    ('Rice 1kg', 'Groceries', 'Kilogram', ('Bag', 25), 3800, 5000, 4800, 0, 5),
    ('Maize Flour 2kg', 'Groceries', 'Pack', ('Bag', 10), 5200, 7000, 6600, 0, 4),
    ('Cooking Oil 1L', 'Groceries', 'Bottle', ('Carton', 12), 7500, 9500, 9000, 0, 3),
    ('Salt 1kg', 'Groceries', 'Pack', ('Bag', 20), 1200, 1500, 1450, 0, 2),
    ('Tea Leaves 250g', 'Groceries', 'Pack', ('Carton', 20), 2800, 3500, 3400, 0, 2),
    ('Bottled Water 500ml', 'Drinks', 'Bottle', ('Carton', 24), 600, 1000, 900, 1, 10),
    ('Soda 300ml', 'Drinks', 'Bottle', ('Carton', 24), 700, 1000, 950, 1, 8),
    ('Washing Soap Bar', 'Household', 'Piece', ('Box', 25), 3500, 4500, 4300, 0, 3),
    ('Toilet Paper 10-pack', 'Household', 'Pack', ('Carton', 6), 9000, 12000, 11000, 0, 2),
    ('Matches (10 boxes)', 'Household', 'Pack', ('Carton', 20), 1500, 2000, 1900, 0, 2),
    ('Torch Batteries (pair)', 'Household', 'Pack', ('Box', 24), 2500, 3500, 3200, 1, 1),
    ('Paraffin 1L', 'Household', 'Litre', None, 4500, 6000, 5700, 1, 2),
    ('Exercise Book 96pg', 'Stationery', 'Piece', ('Dozen', 12), 900, 1200, 1150, 2, 4),
    ('Blue Pen', 'Stationery', 'Piece', ('Box', 50), 300, 500, 450, 2, 5),
]
SUPPLIERS = [
    ('Kampala Wholesale Supplies', 'Net 30', '0700 000 101'),
    ('Lakeside Beverages', 'Net 14', '0700 000 102'),
    ('City Stationers', 'Cash on delivery', '0700 000 103'),
]
# name, company, credit limit
CUSTOMERS = [
    ('Nakato Mini Mart', 'Nakato Mini Mart', 2_000_000),
    ('Hillside Primary School', 'Hillside Primary School', 3_000_000),
    ('Mukasa Guest House', 'Mukasa Guest House', 1_500_000),
    ('Grace Achieng', '', 0),
    ('Peter Ssemanda', '', None),
]
USERS = [('demo', 'Admin', 'Demo', 'Admin'), ('cashier', 'Sales', 'Demo', 'Cashier'),
         ('storekeeper', 'Stores', 'Demo', 'Storekeeper')]


class Command(BaseCommand):
    help = 'Fill an empty database with a sample business (products, stock, sales, payments, expenses).'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=42, help='Days of history to create (default 42).')
        parser.add_argument('--seed', type=int, default=7, help='Random seed, for the same data every time.')

    def handle(self, *args, days=42, seed=7, **options):
        if Sales.objects.exists():
            self.set_passwords()
            self.stdout.write('There are sales already: the demo data was not added.')
            return
        self.store = StoreLocation.objects.filter(is_default=True).first()
        self.methods = {m.name: m for m in PaymentMethod.objects.all()}
        if not self.store or not {'Cash', 'Mobile Money'} <= set(self.methods):
            raise CommandError('Default data is missing: run "python manage.py load_defaults" first.')
        self.rng = random.Random(seed)
        self.tz = timezone.get_current_timezone()
        start = timezone.localdate() - timedelta(days=days)

        with transaction.atomic():
            self.setup()
            for n in range(days + 1):
                self.day(start + timedelta(days=n), n)
        self.stdout.write('Rebuilding cash flows, journal and daily cash...')
        quiet = StringIO()
        call_command('rebuild_cash_flows', '--apply', stdout=quiet)
        call_command('rebuild_journal', stdout=quiet)
        for n in range(days):
            call_command('generate_daily_cash_summaries', '--date', str(start + timedelta(days=n)), stdout=quiet)
        self.stdout.write(self.style.SUCCESS(
            f'Demo business added: {Product.objects.count()} products, {Sales.objects.count()} sales '
            f'over {days} days.' + ('' if os.environ.get('DEMO_PASSWORD') else
                                    ' DEMO_PASSWORD is not set, so the demo users cannot sign in.')))

    def set_passwords(self):
        """Give the demo logins the current DEMO_PASSWORD (it may have changed since they were made)."""
        password = os.environ.get('DEMO_PASSWORD')
        if not password:
            return
        for user in User.objects.filter(username__in=[u[0] for u in USERS]):
            if not user.check_password(password):
                user.set_password(password)
                user.save(update_fields=['password'])

    # ── one-off setup ──────────────────────────────────────────────────
    def setup(self):
        org = OrganizationSetting.load()
        org.organization_name = 'Demo General Store'
        org.organization_motto = 'Sample data for trying out the system'
        org.city = 'Kampala'
        org.save()

        password = os.environ.get('DEMO_PASSWORD')
        self.users = {}
        for username, role, first, last in USERS:
            user, created = User.objects.get_or_create(username=username,
                                                       defaults={'first_name': first, 'last_name': last})
            if password:
                user.set_password(password)
            elif created:
                user.set_unusable_password()
            user.save()
            role_obj = Role.objects.filter(name=role).first()
            if role_obj:
                role_obj.apply_to_user(user)
            self.users[role] = user
        self.cashier = self.users['Sales']

        units = {u.name: u for u in UnitOfMeasure.objects.all()}
        self.suppliers = [Supplier.objects.get_or_create(name=n, defaults={'payment_terms': t, 'phone': p})[0]
                          for n, t, p in SUPPLIERS]
        self.customers = []
        for name, company, limit in CUSTOMERS:
            c, _ = Customer.objects.get_or_create(name=name, defaults={'company': company, 'credit_limit': limit})
            self.customers.append(c)

        self.products = []
        for name, cat, base, bulk, cost, retail, wholesale, supplier, per_day in PRODUCTS:
            category, _ = Category.objects.get_or_create(name=cat)
            p, _ = Product.objects.get_or_create(name=name, defaults={'category': category})
            info = dict(product=p, base=units[base], bulk=None, per_bulk=1, cost=cost,
                        prices={'RETAIL': retail, 'WHOLESALE': wholesale}, supplier=self.suppliers[supplier],
                        per_day=per_day)
            for level, price in info['prices'].items():
                ProductUnitPrice.objects.get_or_create(product=p, unit=units[base], price_level=level,
                                                       defaults={'conversion_factor': 1, 'price': price})
            if bulk:
                info['bulk'], info['per_bulk'] = units[bulk[0]], bulk[1]
                for level, price in info['prices'].items():
                    off = Decimal('0.97') if level == 'RETAIL' else Decimal('1')
                    ProductUnitPrice.objects.get_or_create(
                        product=p, unit=units[bulk[0]], price_level=level,
                        defaults={'conversion_factor': bulk[1], 'price': round(price * bulk[1] * off, -2)})
            self.products.append(info)

        self.bank = BankAccount.objects.get_or_create(
            account_number='0100-000-0001',
            defaults={'name': 'Business Current Account', 'bank_name': 'Demo Bank',
                      'opening_balance': 20_000_000})[0]
        self.expense_cats = {c.name: c for c in ExpenseCategory.objects.all()}

    # ── a day of business ──────────────────────────────────────────────
    def at(self, day, hour, minute=0):
        return timezone.make_aware(datetime.combine(day, time(hour, minute)), self.tz)

    def day(self, day, n):
        rng = self.rng
        with mock.patch('django.utils.timezone.now', return_value=self.at(day, 8)):
            if n == 0:
                for supplier in self.suppliers:
                    self.purchase(day, supplier, weeks=3)
            elif n % 7 == 0:
                for supplier in self.suppliers:
                    self.purchase(day, supplier, weeks=2, only_low=True)
        if day.weekday() == 6 and n:            # Sunday: closed, bank the week's cash
            with mock.patch('django.utils.timezone.now', return_value=self.at(day, 10)):
                self.bank_deposit(day)
            return

        sales_today = rng.randint(8, 14) + (4 if day.weekday() == 5 else 0)
        for i in range(sales_today):
            with mock.patch('django.utils.timezone.now',
                            return_value=self.at(day, 9 + i * 9 // sales_today, rng.randint(0, 59))):
                self.sale(day)

        with mock.patch('django.utils.timezone.now', return_value=self.at(day, 18)):
            self.expenses(day, n)
            if day.weekday() == 4:              # Friday: account customers pay
                self.customer_payments(day)

    def sale(self, day):
        rng = self.rng
        customer = None
        if rng.random() < 0.3:
            customer = rng.choice(self.customers[:3] if rng.random() < 0.75 else self.customers[3:])
        business = customer is not None and customer.company
        level = 'WHOLESALE' if business else 'RETAIL'
        picks = rng.sample(self.products, rng.randint(1, 4 if business else 3))
        lines = []
        for info in picks:
            stock = self.stock(info['product'])
            if business and info['bulk'] and rng.random() < 0.7 and stock >= info['per_bulk']:
                unit, factor = info['bulk'], info['per_bulk']
                qty = min(rng.randint(1, 2), stock // factor)
                price = int(ProductUnitPrice.objects.get(product=info["product"], unit=unit, price_level=level).price)
            else:
                qty = rng.randint(1, max(1, info['per_day'] // 2 + (3 if business else 0)))
                unit, factor, price = info['base'], 1, info['prices'][level]
            if stock >= qty * factor:
                lines.append((info['product'], unit, qty, price))
        if not lines:
            return
        total = sum(qty * price for _, _, qty, price in lines)
        method = self.methods['Cash'] if rng.random() < 0.7 else self.methods['Mobile Money']
        paid = total
        if business and rng.random() < 0.6:
            room = self.credit_room(customer)
            paid = max(total - room, round(total * rng.choice([0, 0.3, 0.5]), -3), 0)
        if paid < total and customer is None:
            paid = total
        received = paid if method.name != 'Cash' or paid == 0 else -(-paid // 5000) * 5000
        sale = Sales(store=self.store, customer=customer, total_amount=total, amount_paid=paid,
                     balance=total - paid, amount_received=received, payment_method=method,
                     recorded_by=self.cashier)
        sale.save()
        for product, unit, qty, price in lines:
            SalesItem.objects.create(order=sale, product=product, unit=unit, quantity=qty,
                                     sale_price=price, price_level=level)
        sale.apply_payment(paid, received)
        Sales.objects.filter(pk=sale.pk).update(sale_date=day)
        if sale.amount_paid > 0 and customer:
            Payment.objects.create(customer=customer, amount=sale.amount_paid, payment_method=method,
                                   reference=sale.receipt_no, note=f'Payment for sale {sale.receipt_no}',
                                   payment_date=timezone.now())

    def purchase(self, day, supplier, weeks, only_low=False):
        items = []
        for info in self.products:
            if info['supplier'] != supplier:
                continue
            need = info['per_day'] * 12 * weeks
            if only_low and self.stock(info['product']) > need // 2:
                continue
            if info['bulk']:
                items.append((info, info['bulk'], -(-need // info['per_bulk']), info['cost'] * info['per_bulk']))
            else:
                items.append((info, info['base'], need, info['cost']))
        if not items:
            return
        order = PurchaseOrder.objects.create(
            supplier=supplier, store=self.store, status='RECEIVED', recorded_by=self.users['Stores'].username,
            payment_method=self.methods['Cash'], note='Restock' if only_low else 'Opening stock')
        for info, unit, qty, cost in items:
            PurchaseOrderItem.objects.create(order=order, product=info['product'], unit=unit,
                                             quantity=qty, unit_cost=cost)
        order.update_total_cost()
        paid = order.total_cost if supplier.payment_terms == 'Cash on delivery' else \
            round(order.total_cost * Decimal('0.6'), -3)
        self.withdraw(day, paid, f'Cash to pay {supplier.name}')
        PurchaseOrder.objects.filter(pk=order.pk).update(amount_paid=paid)
        order.refresh_from_db()
        order.apply_stock_status()
        PurchaseOrder.objects.filter(pk=order.pk).update(purchase_date=day)
        for info, *_ in items:
            Inventory.objects.filter(product=info['product'], store=self.store).update(
                reorder_level=info['per_day'] * 3)

    def expenses(self, day, n):
        rng, cash = self.rng, self.methods['Cash']
        spend = []
        if day.day == 1 or n == 0:
            self.withdraw(day, 600_000, 'Cash for the rent')
            spend.append(('Rent', 600_000, 'Shop rent for the month', cash))
        if rng.random() < 0.5:
            spend.append(('Transport', rng.choice([5000, 10000, 15000]), 'Boda boda deliveries', cash))
        if day.weekday() == 0:
            spend.append(('Electricity', 40_000, 'Yaka tokens', self.methods['Mobile Money']))
            spend.append(('Airtime and Internet', 20_000, 'Data bundle for the shop phone', self.methods['Mobile Money']))
        if day.weekday() == 5:
            spend.append(('Salaries and Wages', 100_000, 'Weekly wage, shop assistant', cash))
        if rng.random() < 0.15:
            spend.append(('Packaging', 25_000, 'Carrier bags', cash))
        for category, amount, note, method in spend:
            Expense.objects.create(store=self.store, category=self.expense_cats.get(category), amount=amount,
                                   date=day, description=note, user=self.users['Admin'].username,
                                   payment_method=method)

    def customer_payments(self, day):
        from app.services.customer_transactions import allocate_bulk_payment_to_sales
        for customer in self.customers[:3]:
            owed = self.owed(customer)
            if owed <= 0:
                continue
            amount = min(owed, int(round(owed * self.rng.choice([0.5, 0.7, 1]), -3))) or owed
            allocate_bulk_payment_to_sales(customer=customer, payment_amount=Decimal(amount),
                                           payment_method=self.methods['Mobile Money'], reference='',
                                           note='Account payment', store=self.store)

    def bank_deposit(self, day):
        from app.models.finance import CashFlow
        from django.db.models import Sum
        week = day - timedelta(days=6)
        sold = Sales.objects.filter(store=self.store, sale_date__range=(week, day),
                                    payment_method=self.methods['Cash']).aggregate(n=Sum('amount_paid'))['n'] or 0
        spent = Expense.objects.filter(store=self.store, date__range=(week, day),
                                       payment_method=self.methods['Cash']).aggregate(n=Sum('amount'))['n'] or 0
        amount = int(round(float(sold - spent) * 0.8, -4))
        if amount > 0:
            BankTransaction.objects.create(bank_account=self.bank, store=self.store, date=day, amount=amount,
                                           transaction_type='DEPOSIT', money_source='TILL',
                                           reference=f'DEP-{day:%Y%m%d}', user=self.users['Admin'].username,
                                           note="Week's cash banked")

    def withdraw(self, day, amount, note):
        """Take cash out of the bank into the till (to pay a supplier or the rent)."""
        if amount > 0:
            BankTransaction.objects.create(bank_account=self.bank, store=self.store, date=day, amount=amount,
                                           transaction_type='WITHDRAWAL', money_source='TILL',
                                           user=self.users['Admin'].username, note=note)

    # ── helpers ────────────────────────────────────────────────────────
    def stock(self, product):
        inv = Inventory.objects.filter(product=product, store=self.store).first()
        return inv.quantity_in_stock if inv else 0

    def owed(self, customer):
        from django.db.models import Sum
        return int(Sales.objects.filter(customer=customer, is_cancelled=False)
                   .aggregate(n=Sum('balance'))['n'] or 0)

    def credit_room(self, customer):
        if customer.credit_limit is None:
            return 10 ** 12
        return max(0, customer.credit_limit - self.owed(customer))
