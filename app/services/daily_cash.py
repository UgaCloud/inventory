"""
Daily cash summary ("close the day") for one store: CASH ONLY.

Cash in the till is worked out from the records that say how money was paid,
not from CashFlow (a SALE CashFlow holds the sale total even when nothing was
paid, and customers' later payments create no CashFlow at all):

  cash in   + sales paid in cash on the day (what was paid at the sale itself)
            + customers' later cash payments made on the day, credited to the
              store of the sale(s) they paid off
  cash out  - refunds of cash sales cancelled on the day
            - expenses paid in cash on the day

Purchase orders and bank transactions don't record how they were paid, so
they can't be counted as cash.

A later customer payment that isn't allocated to any sale can't be placed in a
store; it is reported as "unassigned" and left out.

opening  = closing of the store's latest earlier summary (0 if none)
expected = opening + cash in - cash out
closing  = counted cash when an admin counted it, else expected
"""
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone


def _is_cash(method):
    return bool(method) and (method.name or '').strip().lower() == 'cash'


def is_admin_user(user):
    """Superusers, or users holding a role marked as superuser (the Admin role)."""
    if not (user and user.is_authenticated):
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, 'profile', None)
    if profile is None:
        return False
    roles = list(profile.roles.all()) if hasattr(profile, 'roles') else []
    if getattr(profile, 'role', None):
        roles.append(profile.role)
    return any(r.is_superuser or r.name.strip().lower() == 'admin' for r in roles)


@dataclass
class DayCash:
    store: object
    day: object
    opening: Decimal = Decimal(0)
    cash_sales: Decimal = Decimal(0)
    customer_payments: Decimal = Decimal(0)
    refunds: Decimal = Decimal(0)
    expenses: Decimal = Decimal(0)
    unassigned_payments: list = field(default_factory=list)

    @property
    def cash_in(self):
        return self.cash_sales + self.customer_payments

    @property
    def cash_out(self):
        return self.refunds + self.expenses

    @property
    def expected(self):
        return self.opening + self.cash_in - self.cash_out


def _paid_at_sale(sale):
    """Amount paid when the sale was made (later payments are allocations)."""
    from app.models.customers import PaymentAllocation
    later = PaymentAllocation.objects.filter(sale=sale).exclude(
        payment__reference=sale.receipt_no).aggregate(t=Sum('amount'))['t'] or 0
    return max(Decimal(sale.amount_paid) - Decimal(later), Decimal(0))


def opening_balance(store, day):
    from app.models.finance import DailyCashSummary
    prev = DailyCashSummary.objects.filter(store=store, date__lt=day).order_by('-date').first()
    return Decimal(prev.closing_balance) if prev else Decimal(0)


def compute_day(store, day):
    """Cash movements for one store and day (does not save anything)."""
    from app.models.customers import Payment
    from app.models.expense import Expense
    from app.models.transactions import Sales

    result = DayCash(store=store, day=day, opening=opening_balance(store, day))

    # Sales paid in cash on the day (cancelled ones too: the cash came in that
    # day; the refund is counted on the day it was cancelled)
    for sale in Sales.objects.filter(store=store, sale_date=day).select_related('payment_method'):
        if _is_cash(sale.payment_method):
            result.cash_sales += _paid_at_sale(sale)

    # Refunds: cash sales cancelled on the day give back what was paid
    tz = timezone.get_current_timezone()
    for sale in Sales.objects.filter(store=store, is_cancelled=True,
                                     cancelled_at__isnull=False).select_related('payment_method'):
        if timezone.localtime(sale.cancelled_at, tz).date() == day and _is_cash(sale.payment_method):
            result.refunds += Decimal(sale.amount_paid)

    # Customers' later cash payments made on the day
    receipts = set(Sales.objects.values_list('receipt_no', flat=True))
    payments = (Payment.objects.filter(payment_method__name__iexact='cash')
                .exclude(reference__in=receipts).prefetch_related('allocations__sale'))
    for payment in payments:
        if timezone.localtime(payment.payment_date, tz).date() != day:
            continue
        allocations = list(payment.allocations.all())
        if not allocations:
            result.unassigned_payments.append(payment)
            continue
        here = sum((Decimal(a.amount) for a in allocations if a.sale.store_id == store.id), Decimal(0))
        # Any unallocated remainder goes with the store that got most of it
        main_store = max(allocations, key=lambda a: a.amount).sale.store_id
        remainder = Decimal(payment.amount) - sum((Decimal(a.amount) for a in allocations), Decimal(0))
        if main_store == store.id and remainder > 0:
            here += remainder
        result.customer_payments += here

    # Expenses paid in cash
    result.expenses = Decimal(
        Expense.objects.filter(store=store, date=day, payment_method__name__iexact='cash')
        .aggregate(t=Sum('amount'))['t'] or 0)
    return result


def _apply(summary, figures, counted=None):
    summary.opening_balance = figures.opening
    summary.cash_in = figures.cash_in
    summary.cash_out = figures.cash_out
    summary.calculated_balance = figures.expected
    if counted is not None:
        summary.cash_counted = True
        summary.closing_balance = counted
    elif not summary.cash_counted:
        summary.closing_balance = figures.expected


def roll_forward(store, after_day):
    """Recompute the opening (and expected) figures of later summaries."""
    from app.models.finance import DailyCashSummary
    for summary in DailyCashSummary.objects.filter(store=store, date__gt=after_day).order_by('date'):
        _apply(summary, compute_day(store, summary.date))
        summary.save()


@transaction.atomic
def close_day(store, day, user=None, counted=None, note=''):
    """
    Create or update the store's summary for `day`, then carry the new closing
    balance forward. `counted` is the cash counted in the till (None for the
    automatic nightly summary, which never overwrites a counted day).
    Returns (summary, figures).
    """
    from app.models.finance import DailyCashSummary

    figures = compute_day(store, day)
    summary = DailyCashSummary.objects.select_for_update().filter(store=store, date=day).first()
    if summary is None:
        summary = DailyCashSummary(store=store, date=day)
    _apply(summary, figures, counted=None if counted is None else Decimal(counted))
    if counted is not None or summary.pk is None:
        summary.closed_by = str(user) if user else 'system'
        summary.closed_at = timezone.now()
    if note or counted is not None:
        summary.note = note
    summary.save()
    roll_forward(store, day)
    return summary, figures
