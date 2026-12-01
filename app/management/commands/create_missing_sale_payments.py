"""
Create the Payment record that is missing for paid customer sales.

    python manage.py create_missing_sale_payments --dry-run   # report only
    python manage.py create_missing_sale_payments             # apply

A customer sale with money paid at the sale should have a Payment
(reference = receipt number) plus a PAYMENT credit in the customer ledger.
Older sales often have only one of these, or neither. For each non-cancelled
customer sale with lines, amount_paid > 0 and no Payment:

  * The amount paid AT the sale is amount_paid minus later customer payments
    allocated to it (PaymentAllocation). If that is 0, the sale was paid by
    those later payments, which already exist: nothing is missing.
  * The ledger already has the payment credit (older wording "Payment for
    sale (Receipt: X)" or the current "Payment received (Ref: X)") for that
    amount: create the Payment and keep that ledger row as the payment's
    credit (renamed to the current wording so later edits and cancellation
    find it). The customer's balance does not change.
  * The ledger has neither the sale debit nor the payment credit: create
    both, with the Payment, exactly as recording the sale does today
    (sync_sale_finance). The customer's balance then includes what is still
    owed on the sale, if anything.

New Payment and ledger rows are dated on the sale date. Anything else (a
credit of a different amount, no payment method, a sale without lines) is
listed for review and left alone. Safe to run more than once.
"""
import datetime

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from app.models.customers import Customer, CustomerLedger, Payment, PaymentAllocation
from app.models.transactions import Sales
from app.signals.customers_signals import update_customer_balance
from app.views.salehelp import sync_sale_finance


class DryRun(Exception):
    pass


def sale_datetime(sale):
    return timezone.make_aware(datetime.datetime.combine(sale.sale_date, datetime.time(12, 0)))


class Command(BaseCommand):
    help = "Create missing Payment records for paid customer sales (see module docstring)."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Report changes without saving them.')

    def handle(self, *args, dry_run=False, **options):
        linked, created_full, covered, review = [], [], [], []
        balances_before = {}
        try:
            with transaction.atomic():
                sales = (Sales.objects.filter(customer__isnull=False, amount_paid__gt=0, is_cancelled=False)
                         .select_related('customer').order_by('id'))
                for sale in sales:
                    receipt = sale.receipt_no
                    if Payment.objects.filter(reference=receipt).exists():
                        continue
                    if not sale.items.exists():
                        review.append(f'{receipt}: no sale lines (total {sale.total_amount}, paid {sale.amount_paid})')
                        continue

                    later = PaymentAllocation.objects.filter(sale=sale).exclude(
                        payment__reference=receipt).aggregate(t=Sum('amount'))['t'] or 0
                    at_sale = int(sale.amount_paid) - int(later)
                    if at_sale <= 0:
                        covered.append(receipt)
                        continue
                    if not sale.payment_method_id:
                        review.append(f'{receipt}: no payment method on the sale')
                        continue

                    customer = sale.customer
                    balances_before.setdefault(customer.pk, customer.balance)
                    pay_desc = f'Payment received (Ref: {receipt})'
                    ledger = CustomerLedger.objects.filter(customer=customer, transaction_type='PAYMENT')
                    existing = ledger.filter(description__in=[f'Payment for sale (Receipt: {receipt})', pay_desc])

                    if existing.exists():
                        old = existing.order_by('id').first()
                        if existing.count() > 1 or int(old.credit) != at_sale:
                            review.append(f'{receipt}: ledger payment credit {old.credit} '
                                          f'(x{existing.count()}) vs {at_sale} paid at sale')
                            continue
                        last_id = CustomerLedger.objects.order_by('-id').values_list('id', flat=True).first() or 0
                        note = f'Payment for sale {receipt}'
                        payment = Payment.objects.create(customer=customer, amount=at_sale,
                                                         payment_method_id=sale.payment_method_id,
                                                         reference=receipt, note=note)
                        # The post_save signal added a second credit: the
                        # existing row already is this payment's credit
                        CustomerLedger.objects.filter(id__gt=last_id, customer=customer,
                                                      transaction_type='PAYMENT').delete()
                        CustomerLedger.objects.filter(pk=old.pk).update(description=pay_desc, note=note)
                        Payment.objects.filter(pk=payment.pk).update(payment_date=sale_datetime(sale))
                        linked.append((receipt, at_sale))
                    else:
                        has_debit = CustomerLedger.objects.filter(
                            customer=customer, transaction_type='SALE',
                            description=f'Sale (Receipt: {receipt})').exists()
                        if has_debit:
                            review.append(f'{receipt}: sale debit in ledger but no payment credit')
                            continue
                        last_id = CustomerLedger.objects.order_by('-id').values_list('id', flat=True).first() or 0
                        sync_sale_finance(sale)
                        when = sale_datetime(sale)
                        CustomerLedger.objects.filter(id__gt=last_id, customer=customer).update(date=when)
                        Payment.objects.filter(reference=receipt).update(payment_date=when)
                        created_full.append((receipt, at_sale, int(sale.balance)))

                    update_customer_balance(customer)

                if dry_run:
                    raise DryRun
                changed_balances = []
                for customer in Customer.objects.filter(pk__in=balances_before):
                    if customer.balance != balances_before[customer.pk]:
                        changed_balances.append((customer.name, balances_before[customer.pk], customer.balance))
        except DryRun:
            changed_balances = None

        would = 'Would create' if dry_run else 'Created'
        self.stdout.write(f"{would} {len(linked)} Payment(s) for sales whose ledger already had the payment "
                          f"(balances unchanged):")
        for receipt, amount in linked:
            self.stdout.write(f"  {receipt}: {amount}")
        self.stdout.write(f"{would} {len(created_full)} Payment(s) with their ledger sale debit and payment "
                          f"credit (receipt, paid at sale, still owed):")
        for receipt, amount, owed in created_full:
            self.stdout.write(f"  {receipt}: {amount}, owed {owed}")
        self.stdout.write(f"{len(covered)} sale(s) paid entirely by later payments, nothing missing: "
                          f"{', '.join(covered) or '-'}")
        if review:
            self.stdout.write(self.style.WARNING(f"{len(review)} sale(s) left for review:"))
            for line in review:
                self.stdout.write(f"  {line}")
        if changed_balances:
            self.stdout.write("Customer balances changed (name, before, after):")
            for row in changed_balances:
                self.stdout.write(f"  {row}")
        if dry_run:
            self.stdout.write(self.style.NOTICE("Dry run: nothing was saved."))
