"""
Readable labels and links for StockMovement rows (product Transaction History).

StockMovement.transaction_type is stored inconsistently by the code paths that
write it: sales and purchase orders both use 'IN' / 'OUT' (told apart by the
note), transfers use 'stock_transfer_*', and older rows use 'SALE', 'OUT-' and
so on. transaction_id points at the sale, purchase order, transfer or
adjustment, depending on that source. This module works out which, so the page
can show "Sale MAI2026-0009" with a link instead of "OUT 52".
"""
from django.urls import reverse

# source -> (label for stock in, label for stock out, badge colour)
_SOURCES = {
    'purchase': ('Purchase', 'Purchase reversed', 'primary'),
    'sale': ('Sale returned', 'Sale', 'success'),
    'sale_cancel': ('Sale cancelled', 'Sale', 'secondary'),
    'transfer': ('Transfer in', 'Transfer out', 'info'),
    'transfer_reversal': ('Transfer reversed', 'Transfer reversed', 'info'),
    'adjustment': ('Adjustment (+)', 'Adjustment (−)', 'warning'),
    'opening': ('Opening stock', 'Opening stock', 'dark'),
    'removed': ('Inventory removed', 'Inventory removed', 'danger'),
}


def _source(movement):
    kind = (movement.transaction_type or '').strip()
    note = (movement.note or '').strip().lower()
    upper = kind.upper()
    if kind == 'Initial Stock':
        return 'opening'
    if kind == 'Removed':
        return 'removed'
    if upper.startswith('STOCK_TRANSFER_REVERSAL'):
        return 'transfer_reversal'
    if upper.startswith('STOCK_TRANSFER'):
        return 'transfer'
    if upper == 'ADJUSTMENT':
        return 'adjustment'
    if upper == 'CANCELLATION':
        return 'sale_cancel'
    if upper == 'SALE':
        return 'sale'
    if upper in ('IN', 'OUT', 'OUT-'):
        return 'purchase' if note.startswith('purchase') else 'sale'
    return None


def describe_movements(movements):
    """
    Return the movements as a list, each with extra attributes for display:
    label, badge, reference (text) and reference_url (or None).
    """
    from app.models.transactions import PurchaseOrder, Sales, StockAdjustment, StockTransfer

    movements = list(movements)
    for m in movements:
        m.source = _source(m)

    def ids(*sources):
        return {m.transaction_id for m in movements if m.source in sources and m.transaction_id}

    receipts = dict(Sales.objects.filter(id__in=ids('sale', 'sale_cancel')).values_list('id', 'receipt_no'))
    adjustments = dict(StockAdjustment.objects.filter(id__in=ids('adjustment')).values_list('id', 'reference'))
    orders = set(PurchaseOrder.objects.filter(id__in=ids('purchase')).values_list('id', flat=True))
    transfers = set(StockTransfer.objects.filter(
        id__in=ids('transfer', 'transfer_reversal')).values_list('id', flat=True))

    for m in movements:
        tid = m.transaction_id
        if m.source in _SOURCES:
            in_label, out_label, m.badge = _SOURCES[m.source]
            m.label = in_label if m.quantity >= 0 else out_label
        else:
            m.label, m.badge = (m.transaction_type or 'Other'), 'secondary'

        m.reference, m.reference_url = '', None
        if not tid:
            continue
        if m.source in ('sale', 'sale_cancel'):
            if tid in receipts:
                m.reference = receipts[tid] or f'Sale #{tid}'
                m.reference_url = reverse('sales_detail', args=[tid])
            else:
                m.reference = f'Sale #{tid} (deleted)'
        elif m.source == 'purchase':
            m.reference = f'PO #{tid}'
            if tid in orders:
                m.reference_url = reverse('purchase_order_detail', args=[tid])
            else:
                m.reference += ' (deleted)'
        elif m.source in ('transfer', 'transfer_reversal'):
            m.reference = f'Transfer #{tid}'
            if tid in transfers:
                m.reference_url = reverse('stock_transfer_detail', args=[tid])
            else:
                m.reference += ' (deleted)'
        elif m.source == 'adjustment':
            if tid in adjustments:
                m.reference = adjustments[tid] or f'Adjustment #{tid}'
                m.reference_url = reverse('stock_adjustment_detail', args=[tid])
            else:
                m.reference = f'Adjustment #{tid} (deleted)'
        else:
            m.reference = f'#{tid}'
    return movements
