"""
Selling while the internet is down.

While online, every page a seller opens keeps a copy of what offline selling
needs in the browser (catalogue(): products, prices, stock, customers,
payment methods, receipt settings). With no connection the offline page
(/offline/, a service worker keeps it) sells from that copy and prints the
receipt itself. Each sale and customer payment waits on the device until the
connection is back, then is sent here once (sync_sale, sync_payment).

Rules chosen for offline (2026-12-18):

- Receipt numbers carry the device's code, e.g. MAI2026-T1-0004, so devices
  never clash with each other or with numbers given out online.
- The customer has already left with the goods, so a sale is never refused
  when it arrives. What does not fit is accepted and flagged for a manager
  (OfflineIssue): stock the records did not have (it is first added as a
  stock adjustment so stock, batches and the books stay consistent), a
  credit limit gone over, prices below the list, a sale reaching the books
  on a later day than it was made.
- With the cashier step on, an offline sale is paid at the counter on the
  seller's device: the cashier and seller can't reach each other.
- Everything reaches the books on the day it arrives, like any other sale,
  so closed days and the closing date are never changed behind anyone's
  back; offline_recorded_at keeps when the customer was really served.
- Sending twice (a dropped reply, a second tab) changes nothing: each sale
  and payment carries the device's own id for it (offline_id).
"""
import base64
import uuid
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from app.models.offline import OfflineDevice, OfflineIssue
from app.models.transactions import Sales, SalesItem

LOGO_LIMIT = 300 * 1024          # bytes; a bigger logo is left off offline receipts


class Refused(Exception):
    """Something the device sent that can't be recorded (bad data, not a business problem)."""


# ---- Who and where ----------------------------------------------------------

def can_sell(user):
    from app.utils.module_mapping import user_has_module_access
    return user.is_authenticated and user_has_module_access(user, 4)


def can_take_customer_payments(user):
    from app.utils.module_mapping import user_has_module_access
    return user.is_authenticated and user_has_module_access(user, 13)


def selling_stores():
    """The stores Record Sale offers (SalesForm): the default store, else every store."""
    from app.models.products import StoreLocation
    default = StoreLocation.objects.filter(is_default=True)
    return default if default.exists() else StoreLocation.objects.all()


def receipt_prefix(store):
    """The start of the store's receipt numbers this year, as Sales._next_receipt_no makes it."""
    code = getattr(store, 'code', None) or ''
    letters = code[:3].upper() if code else (store.name[:3].upper() if store.name else 'STR')
    return f'{letters}{timezone.localdate().year}'


# ---- What the device keeps --------------------------------------------------

def _logo_data_url(org):
    try:
        if not (org.receipt_show_logo and org.organization_logo):
            return ''
        org.organization_logo.open('rb')
        data = org.organization_logo.read(LOGO_LIMIT + 1)
        org.organization_logo.close()
    except (OSError, ValueError):
        return ''
    if len(data) > LOGO_LIMIT:
        return ''
    name = org.organization_logo.name.lower()
    kind = 'png' if name.endswith('.png') else 'svg+xml' if name.endswith('.svg') else \
        'webp' if name.endswith('.webp') else 'jpeg'
    return f'data:image/{kind};base64,' + base64.b64encode(data).decode()


def catalogue(user):
    """Everything the offline page needs, as plain data."""
    from app.models.customers import Customer
    from app.models.finance import PaymentMethod
    from app.models.organization import OrganizationSetting
    from app.models.products import Inventory, Product, ProductUnitPrice
    from app.services import sale_flow, vat
    from app.services.daily_cash import is_admin_user

    org = OrganizationSetting.load()
    stores = list(selling_stores().filter(is_active=True).order_by('-is_default', 'name'))
    store_ids = [s.pk for s in stores]

    stock = defaultdict(dict)
    for row in Inventory.objects.filter(store_id__in=store_ids).values('product_id', 'store_id', 'quantity_in_stock'):
        stock[row['product_id']][str(row['store_id'])] = row['quantity_in_stock']

    units = defaultdict(dict)       # product -> unit -> {name, factor, prices}
    for price in ProductUnitPrice.objects.select_related('unit').order_by('conversion_factor', 'price_level'):
        entry = units[price.product_id].setdefault(price.unit_id, {
            'id': price.unit_id, 'name': price.unit.name, 'factor': int(price.conversion_factor), 'prices': {}})
        entry['prices'][price.price_level] = int(price.price)

    products = [{
        'id': p.pk, 'name': p.name, 'sku': getattr(p, 'sku', '') or '', 'barcode': getattr(p, 'barcode', '') or '',
        'units': list(units[p.pk].values()), 'stock': stock.get(p.pk, {}),
    } for p in Product.objects.filter(is_active=True).order_by('name') if units.get(p.pk)]

    customers = []
    if can_sell(user) or can_take_customer_payments(user):
        customers = [{'id': c['pk'], 'name': c['name'], 'phone': c['phone'] or '',
                      'balance': int(c['balance'] or 0), 'credit_limit': c['credit_limit']}
                     for c in Customer.objects.filter(is_active=True).order_by('name')
                     .values('pk', 'name', 'phone', 'balance', 'credit_limit')]

    methods = list(PaymentMethod.objects.filter(is_active=True).order_by('-is_default', 'name').values('id', 'name'))

    name = org.organization_name if org.organization_name and org.organization_name != 'None' else ''
    return {
        'version': 1,
        'generated_at': timezone.now().isoformat(),
        'user': {'id': user.pk, 'name': user.get_full_name() or user.username,
                 'is_admin': is_admin_user(user)},
        'can_sell': can_sell(user),
        'can_take_customer_payments': can_take_customer_payments(user),
        'cashier_step': sale_flow.approval_on(),
        'stores': [{'id': s.pk, 'name': s.name, 'prefix': receipt_prefix(s)} for s in stores],
        'products': products,
        'customers': customers,
        'payment_methods': methods,
        'business': {
            'name': name, 'motto': org.organization_motto if org.organization_motto not in (None, '', 'None') else '',
            'address': org.address if org.address and org.address != 'None' else '',
            'phones': [p for p in (org.office_phone_number1, org.office_phone_number2) if p],
            'currency': org.currency, 'logo': _logo_data_url(org),
            'receipt_paper': org.receipt_paper, 'receipt_footer': org.receipt_footer or '',
            'vat_rate': str(vat.current_rate() or ''), 'tin': getattr(org, 'tin', '') or '',
        },
    }


# ---- Devices ----------------------------------------------------------------

def register_device(user, code=None, label=''):
    """This browser's device: the one it already has (code), or a new one."""
    device = OfflineDevice.objects.filter(code=code, is_active=True).first() if code else None
    if device is None:
        for _ in range(5):
            last = OfflineDevice.objects.filter(code__startswith='T').values_list('code', flat=True)
            n = max([int(c[1:]) for c in last if c[1:].isdigit()] or [0]) + 1
            try:
                with transaction.atomic():
                    device = OfflineDevice.objects.create(code=f'T{n}', label=label[:100], created_by=user)
                break
            except IntegrityError:
                continue
        else:
            raise Refused('Could not register this device. Try again.')
    device.last_seen_at = timezone.now()
    device.save(update_fields=['last_seen_at'])
    return device


def last_numbers(device):
    """The highest number this device has used, per receipt prefix (so a fresh browser carries on)."""
    numbers = {}
    for receipt in Sales.objects.filter(offline_device=device).values_list('receipt_no', flat=True):
        prefix, _, rest = receipt.rpartition(f'-{device.code}-')
        if prefix and rest.isdigit():
            numbers[prefix] = max(numbers.get(prefix, 0), int(rest))
    return numbers


# ---- Arriving sales and payments --------------------------------------------

def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise Refused('Missing or broken offline id.')


def _when(value):
    when = parse_datetime(str(value or ''))
    if when is None:
        raise Refused('Missing or broken time of sale.')
    if timezone.is_naive(when):
        when = timezone.make_aware(when)
    # A device clock in the future: keep the time it arrived instead
    return min(when, timezone.now())


def _int(value, what, minimum=0):
    try:
        number = int(Decimal(str(value)))
    except Exception:
        raise Refused(f'{what} is not a number.')
    if number < minimum:
        raise Refused(f'{what} cannot be below {minimum}.')
    return number


def may_send_for(user, recorder):
    """The person who recorded it, or a manager, may send what a device holds."""
    from app.services.restock import is_manager
    return user.pk == recorder.pk or is_manager(user)


def _issue(kind, store, message, sale=None, payment=None):
    return OfflineIssue.objects.create(kind=kind, store=store, message=message, sale=sale, payment=payment)


def _tell_managers(store, issues, sale_or_payment_url, title):
    if not issues:
        return
    from app.models.notifications import Notification
    from app.services.notifications import notify
    from app.services.restock import managers_of
    notify(managers_of(store), Notification.SALE, f'offline-issue-{issues[0].pk}', title,
           ' '.join(i.message for i in issues), reverse('offline_issues'), tell_actor=True)


def _late(recorded_at, what):
    day = timezone.localtime(recorded_at).date()
    if day != timezone.localdate():
        return (f'{what} was made offline on {day:%d %b %Y} and reached the books today, '
                f'{timezone.localdate():%d %b %Y}. If that day was already closed, check its cash.')
    return None


def _top_up_shortfall(store, product, needed, user, receipt_no):
    """Add the stock a sale needs beyond the records as an adjustment; returns the units added."""
    from app.models.products import Inventory
    from app.models.transactions import StockAdjustment
    on_hand = Inventory.objects.select_for_update().filter(product=product, store=store) \
        .values_list('quantity_in_stock', flat=True).first() or 0
    short = needed - on_hand
    if short <= 0:
        return 0
    adjustment = StockAdjustment.objects.create(
        store=store, created_by=user, product=product, quantity_change=short,
        reason=f'Offline sale {receipt_no}: sold {short} more than the stock records held')
    adjustment.apply(applied_by=user)
    return short


def sync_sale(user, data):
    """
    Record a sale made offline. Returns (sale, created). Raises Refused when
    the data can't be recorded at all.
    """
    from app.models.customers import Customer
    from app.models.finance import PaymentMethod
    from app.models.products import Product, ProductUnitPrice, UnitOfMeasure
    from app.views.salehelp import sync_sale_finance

    offline_id = _uuid(data.get('id'))
    existing = Sales.objects.filter(offline_id=offline_id).first()
    if existing:
        return existing, False

    recorder_id = _int(data.get('user_id'), 'Seller', 1)
    from django.contrib.auth.models import User
    recorder = User.objects.filter(pk=recorder_id).first()
    if recorder is None:
        raise Refused('The seller on this sale is no longer a user.')
    if not may_send_for(user, recorder):
        raise Refused(f'Only {recorder.get_full_name() or recorder.username} or a manager can send this sale.')
    if not can_sell(recorder):
        raise Refused(f'{recorder.get_full_name() or recorder.username} is no longer allowed to sell.')

    device = OfflineDevice.objects.filter(code=data.get('device')).first()
    if device is None:
        raise Refused('Unknown device. Open the app online on this device once, then send again.')
    receipt_no = str(data.get('receipt_no') or '')
    if f'-{device.code}-' not in receipt_no:
        raise Refused('The receipt number does not belong to this device.')

    store = selling_stores().filter(pk=data.get('store')).first()
    if store is None:
        from app.models.products import StoreLocation
        store = StoreLocation.objects.filter(pk=data.get('store')).first()
    if store is None:
        raise Refused('Unknown store.')
    customer = None
    if data.get('customer'):
        customer = Customer.objects.filter(pk=data['customer']).first()
        if customer is None:
            raise Refused('The customer on this sale no longer exists.')

    lines = data.get('lines') or []
    if not lines:
        raise Refused('A sale needs at least one item.')
    parsed, list_prices = [], {}
    for n, line in enumerate(lines, 1):
        product = Product.objects.filter(pk=line.get('product')).first()
        unit = UnitOfMeasure.objects.filter(pk=line.get('unit')).first()
        if product is None or unit is None:
            raise Refused(f'Item {n}: unknown product or unit.')
        level = line.get('price_level') if line.get('price_level') in ('RETAIL', 'WHOLESALE') else 'RETAIL'
        unit_price = ProductUnitPrice.objects.filter(product=product, unit=unit).first()
        if unit_price is None:
            raise Refused(f'{product.name}: no price set for {unit.name}.')
        quantity = _int(line.get('quantity'), f'{product.name} quantity', 1)
        price = _int(line.get('price'), f'{product.name} price')
        listed = ProductUnitPrice.objects.filter(product=product, unit=unit, price_level=level) \
            .values_list('price', flat=True).first()
        if listed is not None and price < listed:
            list_prices[product.name] = (unit.name, price, int(listed))
        parsed.append(dict(product=product, unit=unit, quantity=quantity, price=price, level=level,
                           base=quantity * int(unit_price.conversion_factor)))

    total = sum(p['quantity'] * p['price'] for p in parsed)
    paid = min(_int(data.get('amount_paid', 0), 'Amount paid'), total)
    received = max(_int(data.get('amount_received', paid), 'Cash received'), paid)
    method = None
    if paid:
        method = PaymentMethod.objects.filter(pk=data.get('payment_method')).first()
        if method is None:
            raise Refused('Choose how the customer paid.')
    if customer is None and paid < total:
        raise Refused('A walk-in customer must pay in full.')
    recorded_at = _when(data.get('recorded_at'))

    with transaction.atomic():
        # Another request may be sending the same sale right now
        if Sales.objects.select_for_update().filter(offline_id=offline_id).exists():
            return Sales.objects.get(offline_id=offline_id), False
        if Sales.objects.filter(receipt_no=receipt_no).exists():
            raise Refused(f'Receipt number {receipt_no} is already used. Ask an admin to check this device.')

        issues = []
        needed = defaultdict(int)
        for p in parsed:
            needed[p['product']] += p['base']
        shortfalls = []
        for product, base in needed.items():
            added = _top_up_shortfall(store, product, base, recorder, receipt_no)
            if added:
                shortfalls.append(f'{product.name} ({added} base units)')

        sale = Sales(receipt_no=receipt_no, store=store, customer=customer, recorded_by=recorder,
                     note=(data.get('note') or '')[:1000] or None, payment_method=method,
                     total_amount=total, amount_paid=paid, balance=total - paid,
                     amount_received=received, change=received - paid,
                     offline_id=offline_id, offline_device=device, offline_recorded_at=recorded_at)
        sale.save()
        for p in parsed:
            SalesItem.objects.create(order=sale, product=p['product'], unit=p['unit'], quantity=p['quantity'],
                                     sale_price=p['price'], price_level=p['level'])
        sale.apply_payment(paid, received)
        sync_sale_finance(sale)

        what = f'Sale {receipt_no}'
        if shortfalls:
            issues.append(_issue(OfflineIssue.STOCK_SHORT, store,
                                 f'{what} sold more than the stock records held at {store.name}: '
                                 f'{", ".join(shortfalls)}. The difference was added as a stock adjustment; '
                                 'count these products.', sale=sale))
        if customer and sale.balance and customer.credit_limit is not None:
            customer.refresh_from_db()
            if customer.balance and customer.balance > customer.credit_limit:
                issues.append(_issue(OfflineIssue.CREDIT_LIMIT, store,
                                     f'{what} left {customer.name} owing {int(customer.balance):,}, over their '
                                     f'credit limit of {customer.credit_limit:,}.', sale=sale))
        if list_prices:
            below = ', '.join(f'{name} at {price:,} per {unit} (list {listed:,})'
                              for name, (unit, price, listed) in list_prices.items())
            issues.append(_issue(OfflineIssue.PRICE, store, f'{what} sold below the price list: {below}.',
                                 sale=sale))
        late = _late(recorded_at, what)
        if late:
            issues.append(_issue(OfflineIssue.LATE, store, late, sale=sale))

    device.last_seen_at = timezone.now()
    device.save(update_fields=['last_seen_at'])
    _tell_managers(store, issues, reverse('sales_detail', args=[sale.pk]), f'Offline sale {receipt_no} needs a check')
    return sale, True


def sync_payment(user, data):
    """Record a customer payment received offline. Returns (payment, created)."""
    from app.models.customers import Customer, Payment
    from app.models.finance import PaymentMethod
    from app.models.products import StoreLocation
    from app.services.customer_transactions import allocate_bulk_payment_to_sales
    from django.contrib.auth.models import User

    offline_id = _uuid(data.get('id'))
    existing = Payment.objects.filter(offline_id=offline_id).first()
    if existing:
        return existing, False
    recorder = User.objects.filter(pk=_int(data.get('user_id'), 'Received by', 1)).first()
    if recorder is None:
        raise Refused('The person who received this payment is no longer a user.')
    if not may_send_for(user, recorder):
        raise Refused(f'Only {recorder.get_full_name() or recorder.username} or a manager can send this payment.')
    if not can_take_customer_payments(recorder):
        raise Refused(f'{recorder.get_full_name() or recorder.username} is no longer allowed to take payments.')
    customer = Customer.objects.filter(pk=data.get('customer')).first()
    if customer is None:
        raise Refused('The customer no longer exists.')
    amount = _int(data.get('amount'), 'Amount', 1)
    method = PaymentMethod.objects.filter(pk=data.get('payment_method')).first()
    if method is None:
        raise Refused('Choose how the customer paid.')
    store = StoreLocation.objects.filter(pk=data.get('store')).first()
    recorded_at = _when(data.get('recorded_at'))

    with transaction.atomic():
        if Payment.objects.select_for_update().filter(offline_id=offline_id).exists():
            return Payment.objects.get(offline_id=offline_id), False
        reference = (data.get('reference') or '').strip()[:100] or f'OFFLINE-{str(offline_id)[:8]}'
        note = (data.get('note') or '').strip()
        when = timezone.localtime(recorded_at)
        note = (note + ' ' if note else '') + f'(received offline {when:%d %b %Y %H:%M})'
        payment = allocate_bulk_payment_to_sales(customer=customer, payment_amount=amount, payment_method=method,
                                                 reference=reference, note=note, store=store)
        Payment.objects.filter(pk=payment.pk).update(offline_id=offline_id, offline_recorded_at=recorded_at)
        payment.offline_id, payment.offline_recorded_at = offline_id, recorded_at
        issues = []
        late = _late(recorded_at, f'Payment of {amount:,} from {customer.name}')
        if late and store:
            issues.append(_issue(OfflineIssue.LATE, store, late, payment=payment))
    if issues:
        _tell_managers(store, issues, reverse('customer_detail', args=[customer.pk]),
                       f'Offline payment from {customer.name} needs a check')
    return payment, True


def open_issues(stores):
    return (OfflineIssue.objects.filter(resolved_at__isnull=True, store__in=stores)
            .select_related('sale', 'payment__customer', 'store'))
