"""Figures for the admin dashboard's trend badges and charts (all from real data)."""
import calendar
from datetime import date, timedelta

from django.db.models import Min, Sum
from django.db.models.functions import ExtractMonth, ExtractYear
from django.utils import timezone

from app.models.expense import Expense
from app.models.transactions import PurchaseOrder, Sales
from app.selectors.transaction_selectors import get_net_profit, get_total_revenue


def _shift_month(d, months):
    """Same day `months` months away, clamped to that month's length."""
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _pct_change(current, previous):
    """Percentage change, or None when there is nothing to compare against."""
    current, previous = float(current or 0), float(previous or 0)
    if previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 1)


def _purchases(start, end):
    return PurchaseOrder.objects.filter(purchase_date__range=(start, end)).aggregate(t=Sum('total_cost'))['t'] or 0


def _expenses(start, end):
    return Expense.objects.filter(date__range=(start, end)).aggregate(t=Sum('amount'))['t'] or 0


def get_month_to_date_changes(today=None):
    """
    % change of this month so far vs the same days of last month, for the
    sales / purchases / expenses / net profit cards. None = no comparison.
    """
    today = today or timezone.localdate()
    cur_start = today.replace(day=1)
    prev_start = _shift_month(cur_start, -1)
    prev_end = min(_shift_month(today, -1), cur_start - timedelta(days=1))
    cur, prev = (cur_start, today), (prev_start, prev_end)
    return {
        'sales': _pct_change(get_total_revenue(*cur), get_total_revenue(*prev)),
        'purchases': _pct_change(_purchases(*cur), _purchases(*prev)),
        'expenses': _pct_change(_expenses(*cur), _expenses(*prev)),
        'net_profit': _pct_change(get_net_profit(*cur), get_net_profit(*prev)),
        'period': f"{cur_start:%d %b}–{today:%d %b} vs {prev_start:%d %b}–{prev_end:%d %b}",
    }


def _monthly(qs, date_field, value_field):
    rows = (
        qs.annotate(y=ExtractYear(date_field), m=ExtractMonth(date_field))
        .values('y', 'm').annotate(t=Sum(value_field)).order_by()
    )
    return {(r['y'], r['m']): float(r['t'] or 0) for r in rows}


def get_sales_purchases_last_12_months(today=None):
    """Monthly sales and purchase totals for the last 12 months (incl. this one)."""
    today = today or timezone.localdate()
    first = _shift_month(today.replace(day=1), -11)
    months = [_shift_month(first, i) for i in range(12)]
    sales = _monthly(Sales.objects.filter(is_cancelled=False, sale_date__gte=first), 'sale_date', 'total_amount')
    purchases = _monthly(PurchaseOrder.objects.filter(purchase_date__gte=first), 'purchase_date', 'total_cost')
    data = {
        'labels': [m.strftime('%b %Y') for m in months],
        'sales': [sales.get((m.year, m.month), 0) for m in months],
        'purchases': [purchases.get((m.year, m.month), 0) for m in months],
    }
    data['total_sales'] = sum(data['sales'])
    data['total_purchases'] = sum(data['purchases'])
    return data


def get_revenue_expenses_for_year(year=None):
    """Monthly revenue (sales) and expenses for one calendar year."""
    year = year or timezone.localdate().year
    sales = _monthly(Sales.objects.filter(is_cancelled=False, sale_date__year=year), 'sale_date', 'total_amount')
    expenses = _monthly(Expense.objects.filter(date__year=year), 'date', 'amount')
    data = {
        'year': year,
        'labels': list(calendar.month_abbr)[1:],
        'revenue': [sales.get((year, m), 0) for m in range(1, 13)],
        'expenses': [expenses.get((year, m), 0) for m in range(1, 13)],
    }
    data['total_revenue'] = sum(data['revenue'])
    data['total_expenses'] = sum(data['expenses'])
    return data


def get_first_time_vs_returning_customers(days=30, today=None):
    """
    Customers who bought in the last `days` days: first-time = their first
    ever (non-cancelled) sale falls in that window; returning = bought before.
    Walk-in sales (no customer) are not counted.
    """
    today = today or timezone.localdate()
    start = today - timedelta(days=days - 1)
    buyers = set(
        Sales.objects.filter(is_cancelled=False, customer__isnull=False, sale_date__range=(start, today))
        .values_list('customer', flat=True)
    )
    first_sale = (
        Sales.objects.filter(is_cancelled=False, customer__in=buyers)
        .values('customer').annotate(first=Min('sale_date')).order_by()
    )
    first_time = sum(1 for r in first_sale if r['first'] >= start)
    return {'first_time': first_time, 'returning': len(buyers) - first_time, 'days': days}
