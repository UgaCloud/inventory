"""Chart of accounts, journal, manual entries, account ledgers and the trial balance."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from app.models.accounting import ACCOUNT_TYPES, JOURNAL_SOURCES, Account, JournalEntry, JournalLine
from app.services import accounting


def _date(request, name):
    value = request.GET.get(name) or ''
    try:
        return (date.fromisoformat(value) if value else None), value
    except ValueError:
        messages.error(request, f'"{value}" is not a date (use YYYY-MM-DD).')
        return None, ''


def source_link(entry):
    """(label, url or None) for the record an automatic entry came from."""
    sid = entry.source_id
    urls = {
        'sale': ('sales_detail', [sid]), 'sale_cancel': ('sales_detail', [sid]),
        'purchase': ('purchase_order_item_list', [sid]), 'stock_adjustment': ('stock_adjustment_detail', [sid]),
        'supplier_payment': ('supplier_payment_list', []), 'expense': ('expense_list', []),
        'bank': ('banktransaction_list', []), 'bank_opening': ('bankaccount_list', []),
        'sales_return': ('sales_return_list', []), 'payment': ('customer_payment_list', []),
    }
    if entry.source in urls:
        name, args = urls[entry.source]
        return entry.get_source_display(), reverse(name, args=args)
    return entry.get_source_display(), None


@login_required
def chart_of_accounts_view(request):
    accounting.ensure_chart()
    if request.method == 'POST':
        return _save_account(request)
    as_of, as_of_s = _date(request, 'as_of')
    totals = accounting.account_balances(as_of)
    groups = []
    for kind, label in ACCOUNT_TYPES:
        accounts = []
        for acc in Account.objects.filter(type=kind).order_by('code'):
            debit, credit = totals.get(acc.pk, (0, 0))
            acc.balance = accounting.signed_balance(acc, debit, credit)
            acc.has_lines = acc.pk in totals
            accounts.append(acc)
        heading = {'ASSET': 'Assets', 'LIABILITY': 'Liabilities', 'EQUITY': 'Equity', 'INCOME': 'Income',
                   'EXPENSE': 'Expenses'}[kind]
        groups.append(dict(type=kind, label=label, heading=heading, accounts=accounts,
                           total=sum((a.balance for a in accounts), Decimal(0))))
    return render(request, 'finance/accounting/chart_of_accounts.html', {
        'groups': groups, 'types': ACCOUNT_TYPES, 'as_of_s': as_of_s})


def _save_account(request):
    pk = request.POST.get('pk')
    acc = get_object_or_404(Account, pk=pk) if pk else Account()
    code = (request.POST.get('code') or '').strip()
    name = (request.POST.get('name') or '').strip()
    kind = request.POST.get('type')
    if not name or (not pk and (not code or kind not in dict(ACCOUNT_TYPES))):
        messages.error(request, 'Account not saved: enter a code, a name and a type.')
        return redirect('chart_of_accounts')
    if not pk:
        if Account.objects.filter(code=code).exists():
            messages.error(request, f'Account not saved: code {code} is already used.')
            return redirect('chart_of_accounts')
        acc.code, acc.type = code, kind
    acc.name = name
    acc.description = (request.POST.get('description') or '').strip()
    acc.is_active = request.POST.get('is_active') == 'on' if pk else True
    acc.save()
    messages.success(request, f'Account {acc} saved.')
    return redirect('chart_of_accounts')


@login_required
@require_POST
def delete_account_view(request, pk):
    acc = get_object_or_404(Account, pk=pk)
    if acc.is_linked or acc.lines.exists():
        messages.error(request, f"{acc} can't be deleted: it is used by the system or has entries. "
                                f"Mark it inactive instead.")
    else:
        acc.delete()
        messages.success(request, f'Account {acc.code} {acc.name} deleted.')
    return redirect('chart_of_accounts')


@login_required
def account_ledger_view(request, pk):
    acc = get_object_or_404(Account, pk=pk)
    start, start_s = _date(request, 'start')
    end, end_s = _date(request, 'end')
    ledger = accounting.account_ledger(acc, start, end)
    for row in ledger['rows']:
        row['source'] = source_link(row['line'].entry)
    return render(request, 'finance/accounting/account_ledger.html', {
        'account': acc, 'ledger': ledger, 'filters': {'start': start_s, 'end': end_s}})


@login_required
def journal_view(request):
    start, start_s = _date(request, 'start')
    end, end_s = _date(request, 'end')
    source = request.GET.get('source') or ''
    q = (request.GET.get('q') or '').strip()
    entries = (JournalEntry.objects.select_related('store')
               .prefetch_related(Prefetch('lines', queryset=JournalLine.objects.select_related(
                   'account', 'customer', 'supplier'))))
    if start:
        entries = entries.filter(date__gte=start)
    if end:
        entries = entries.filter(date__lte=end)
    if source:
        entries = entries.filter(source=source)
    if q:
        entries = entries.filter(Q(reference__icontains=q) | Q(description__icontains=q)).distinct()
    page = Paginator(entries.order_by('-date', '-id'), 50).get_page(request.GET.get('page'))
    for e in page:
        e.link = source_link(e)
        e.total = sum(l.debit for l in e.lines.all())
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'finance/accounting/journal.html', {
        'page': page, 'sources': JOURNAL_SOURCES, 'query': params.urlencode(),
        'filters': {'start': start_s, 'end': end_s, 'source': source, 'q': q}})


@login_required
def journal_entry_form_view(request, pk=None):
    entry = get_object_or_404(JournalEntry, pk=pk, source='manual') if pk else None
    accounts = Account.objects.filter(is_active=True).order_by('code')
    if request.method == 'POST':
        lines = []
        by_id = {str(a.pk): a for a in Account.objects.all()}
        try:
            for i in range(int(request.POST.get('line_count') or 0)):
                acc_id = request.POST.get(f'account_{i}') or ''
                debit = request.POST.get(f'debit_{i}') or '0'
                credit = request.POST.get(f'credit_{i}') or '0'
                if not acc_id:
                    if Decimal(debit) or Decimal(credit):
                        raise ValidationError(f'Line {i + 1}: choose an account.')
                    continue
                lines.append((by_id[acc_id], Decimal(debit), Decimal(credit), request.POST.get(f'memo_{i}', '')))
            day = date.fromisoformat(request.POST.get('date') or '')
            entry = accounting.save_manual_entry(
                lines, day, reference=request.POST.get('reference', '').strip(),
                description=request.POST.get('description', '').strip(), user=request.user.get_username(),
                entry=entry)
        except (ValidationError, InvalidOperation, ValueError, KeyError) as e:
            text = ' '.join(e.messages) if isinstance(e, ValidationError) else 'check the date and amounts.'
            messages.error(request, f'Entry not saved: {text}')
            return render(request, 'finance/accounting/journal_entry_form.html', {
                'entry': entry, 'accounts': accounts, 'posted': request.POST,
                'rows': _posted_rows(request.POST)})
        messages.success(request, f'Journal entry saved ({entry.reference or entry.date}).')
        return redirect(f"{reverse('journal')}?source=manual")

    rows = [dict(account=l.account_id, debit=l.debit or '', credit=l.credit or '', memo=l.memo)
            for l in entry.lines.all()] if entry else []
    rows += [dict(account='', debit='', credit='', memo='')] * max(4 - len(rows), 1)
    return render(request, 'finance/accounting/journal_entry_form.html', {
        'entry': entry, 'accounts': accounts, 'rows': rows, 'posted': {}})


def _posted_rows(post):
    return [dict(account=int(post.get(f'account_{i}') or 0) or '', debit=post.get(f'debit_{i}', ''),
                 credit=post.get(f'credit_{i}', ''), memo=post.get(f'memo_{i}', ''))
            for i in range(int(post.get('line_count') or 0))]


@login_required
@require_POST
def delete_journal_entry_view(request, pk):
    entry = get_object_or_404(JournalEntry, pk=pk)
    if not entry.is_manual:
        messages.error(request, 'Automatic entries change with the record they come from; edit that record instead.')
    else:
        entry.delete()
        messages.success(request, 'Journal entry deleted.')
    return redirect(f"{reverse('journal')}?source=manual")


@login_required
def trial_balance_view(request):
    as_of, as_of_s = _date(request, 'as_of')
    return render(request, 'finance/accounting/trial_balance.html',
                  dict(accounting.trial_balance(as_of), as_of_s=as_of_s))
