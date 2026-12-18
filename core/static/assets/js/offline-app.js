/*
 * The offline page (offline/app.html): sell, take customer payments, look up
 * prices and stock, and see what is waiting to be sent, all from what this
 * browser kept (offline-db.js). Receipts are printed here, without the server.
 */
(function () {
    'use strict';
    const S = window.OfflineStore;
    const $ = id => document.getElementById(id);
    const fmt = n => Math.round(Number(n) || 0).toLocaleString('en-US');
    const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    const when = iso => new Date(iso).toLocaleString([], {day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'});

    let data = null, device = null, pending = {stock: {}, balances: {}};
    let lines = [];                       // {product, unit, factor, level, quantity, price, name, unitName}
    const productsById = new Map(), customersById = new Map();

    // ── Start ────────────────────────────────────────────────────────────
    async function start() {
        if (!window.indexedDB) return showEmpty();
        data = await S.get('data');
        device = await S.get('device');
        if (!data) return showEmpty();
        data.products.forEach(p => productsById.set(p.id, p));
        data.customers.forEach(c => customersById.set(c.id, c));
        pending = await S.pendingEffects();

        $('biz-name').textContent = data.business.name || 'Sell offline';
        $('who').textContent = ` · ${data.user.name}` + (device ? ` · device ${device.code}` : '');
        $('data-age').textContent = `Prices and stock as of ${when(data.saved_at)}`;
        $('app').hidden = false;

        if (!data.can_sell) $('tab-sell').hidden = true;
        if (!data.can_take_customer_payments || !data.customers.length) $('tab-payment').hidden = true;

        fillStores(); fillMethods(); fillCustomers('customer', ''); fillCustomers('pay-customer', '');
        renderLines(); renderPrices(''); await renderWaiting();
        showTab(location.hash.slice(1) || (data.can_sell ? 'sell' : 'payment'));
        net();
    }

    function showEmpty() {
        $('no-data').hidden = false;
        $('no-https').hidden = window.isSecureContext;
    }

    // ── Tabs and connection ──────────────────────────────────────────────
    function showTab(name) {
        const tab = document.querySelector(`[data-tab="${name}"]`);
        if (!tab || tab.hidden) name = data.can_sell ? 'sell' : 'payment';
        document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
        document.querySelectorAll('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== name; });
        history.replaceState(null, '', '#' + name);
    }
    document.addEventListener('click', e => {
        const tab = e.target.closest('[data-tab]');
        if (tab) showTab(tab.dataset.tab);
    });

    // Online means the server answers, not just that the device has a network
    let reachable = null;
    async function ping() {
        if (!navigator.onLine) return false;
        const stop = new AbortController();
        const timer = setTimeout(() => stop.abort(), 5000);
        try {
            const r = await fetch('/sw.js', {method: 'HEAD', cache: 'no-store', credentials: 'omit', signal: stop.signal});
            return r.ok;
        } catch (e) {
            return false;
        } finally {
            clearTimeout(timer);
        }
    }
    async function net() {
        const was = reachable;
        reachable = await ping();
        $('net').textContent = reachable ? 'Online' : 'Offline';
        $('net').className = 'ol-net ' + (reachable ? 'is-online' : 'is-offline');
        $('back').hidden = !reachable;
        if (reachable && was !== true) sendNow(true);            // opened online, or the connection is back
    }
    window.addEventListener('online', net);
    window.addEventListener('offline', net);
    setInterval(net, 15000);

    function flash(text, kind = 'success') {
        const box = document.createElement('div');
        box.className = `alert alert-${kind}`;
        box.textContent = text;
        $('flash').prepend(box);
        setTimeout(() => box.remove(), 10000);
    }

    // ── Lists ────────────────────────────────────────────────────────────
    function fillStores() {
        $('store').innerHTML = data.stores.map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join('');
        $('store').hidden = data.stores.length < 2;
        $('store').addEventListener('change', () => { renderLines(); });
    }
    function fillMethods() {
        const options = data.payment_methods.map(m => `<option value="${m.id}">${esc(m.name)}</option>`).join('');
        $('method').innerHTML = options;
        $('pay-method').innerHTML = options;
    }
    const balanceOf = c => (c.balance || 0) + (pending.balances[c.id] || 0);
    function fillCustomers(selectId, query) {
        const q = query.trim().toLowerCase();
        const list = data.customers.filter(c => !q || c.name.toLowerCase().includes(q) || (c.phone || '').includes(q)).slice(0, 200);
        const select = $(selectId), current = select.value;
        select.innerHTML = (selectId === 'customer' ? '<option value="">Walk-in customer</option>' : '<option value="">Choose a customer</option>')
            + list.map(c => `<option value="${c.id}">${esc(c.name)}${c.phone ? ' · ' + esc(c.phone) : ''}</option>`).join('');
        if ([...select.options].some(o => o.value === current)) select.value = current;
        customerNote(selectId);
    }
    function customerNote(selectId) {
        const c = customersById.get(Number($(selectId).value));
        const note = $(selectId === 'customer' ? 'customer-note' : 'pay-customer-note');
        if (!c) { note.textContent = ''; return; }
        note.textContent = `Owes ${fmt(balanceOf(c))}` + (c.credit_limit != null ? ` · credit limit ${fmt(c.credit_limit)}` : '')
            + (pending.balances[c.id] ? ' (includes this device\'s waiting records)' : '');
    }
    $('customer-find').addEventListener('input', e => fillCustomers('customer', e.target.value));
    $('pay-customer-find').addEventListener('input', e => fillCustomers('pay-customer', e.target.value));
    $('customer').addEventListener('change', () => { customerNote('customer'); totals(); });
    $('pay-customer').addEventListener('change', () => customerNote('pay-customer'));

    // ── Stock as this device sees it ─────────────────────────────────────
    const storeId = () => Number($('store').value);
    function stockOf(product, store) {
        const kept = (product.stock || {})[String(store)] || 0;
        return kept - (pending.stock[`${product.id}:${store}`] || 0);
    }

    // ── Finding and adding products ──────────────────────────────────────
    function matches(query) {
        const q = query.trim().toLowerCase();
        if (!q) return [];
        return data.products.filter(p => p.name.toLowerCase().includes(q) || (p.sku || '').toLowerCase() === q
                                         || (p.barcode || '') === q).slice(0, 12);
    }
    $('find').addEventListener('input', e => {
        $('matches').innerHTML = matches(e.target.value).map(p => {
            const base = p.units[0];
            return `<button type="button" class="list-group-item list-group-item-action" data-add="${p.id}">
                <strong>${esc(p.name)}</strong> <span class="ol-muted">· ${fmt(base.prices.RETAIL)} per ${esc(base.name)}
                · ${fmt(stockOf(p, storeId()))} in stock</span></button>`;
        }).join('');
    });
    $('find').addEventListener('keydown', e => {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        const found = matches(e.target.value);
        if (found.length === 1 || (found.length && (found[0].barcode === e.target.value.trim() || found[0].sku === e.target.value.trim()))) addLine(found[0]);
    });
    $('matches').addEventListener('click', e => {
        const b = e.target.closest('[data-add]');
        if (b) addLine(productsById.get(Number(b.dataset.add)));
    });

    function priceFor(product, unitId, level) {
        const unit = product.units.find(u => u.id === unitId);
        return unit ? (unit.prices[level] != null ? unit.prices[level] : unit.prices.RETAIL) : 0;
    }
    function addLine(product) {
        const unit = product.units[0];
        const same = lines.find(l => l.product === product.id && l.unit === unit.id && l.level === 'RETAIL');
        if (same) same.quantity += 1;
        else lines.push({product: product.id, name: product.name, unit: unit.id, unitName: unit.name, factor: unit.factor,
                         level: 'RETAIL', quantity: 1, price: priceFor(product, unit.id, 'RETAIL')});
        $('find').value = ''; $('matches').innerHTML = '';
        renderLines();
        $('find').focus();
    }

    function renderLines() {
        const body = $('lines');
        if (!lines.length) {
            body.innerHTML = '<tr class="ol-none"><td colspan="6">Find a product above to add it.</td></tr>';
            return totals();
        }
        const needed = {};
        lines.forEach(l => { needed[l.product] = (needed[l.product] || 0) + l.quantity * l.factor; });
        body.innerHTML = lines.map((l, i) => {
            const p = productsById.get(l.product);
            const unit = p.units.find(u => u.id === l.unit);
            const hasWholesale = unit && unit.prices.WHOLESALE != null;
            const short = needed[l.product] > stockOf(p, storeId());
            return `<tr data-line="${i}">
                <td><strong>${esc(l.name)}</strong>${short ? `<div class="text-danger small">Only ${fmt(stockOf(p, storeId()))} in stock (base units) as far as this device knows. You can still sell; a manager will check it.</div>` : ''}</td>
                <td><select class="form-select form-select-sm" data-f="unit" aria-label="Unit">${p.units.map(u => `<option value="${u.id}"${u.id === l.unit ? ' selected' : ''}>${esc(u.name)}</option>`).join('')}</select>
                    ${hasWholesale ? `<select class="form-select form-select-sm mt-1" data-f="level" aria-label="Price level"><option value="RETAIL"${l.level === 'RETAIL' ? ' selected' : ''}>Retail</option><option value="WHOLESALE"${l.level === 'WHOLESALE' ? ' selected' : ''}>Wholesale</option></select>` : ''}</td>
                <td><input type="number" min="1" step="1" class="form-control form-control-sm ol-qty" data-f="quantity" value="${l.quantity}" aria-label="Quantity" inputmode="numeric"></td>
                <td><input type="number" min="0" step="1" class="form-control form-control-sm ol-price" data-f="price" value="${l.price}" aria-label="Price" inputmode="numeric"></td>
                <td class="text-end">${fmt(l.quantity * l.price)}</td>
                <td><button type="button" class="btn btn-sm btn-outline-danger" data-remove="${i}" aria-label="Remove ${esc(l.name)}">&times;</button></td>
            </tr>`;
        }).join('');
        totals();
    }
    $('lines').addEventListener('change', e => {
        const row = e.target.closest('[data-line]');
        if (!row) return;
        const l = lines[Number(row.dataset.line)], p = productsById.get(l.product), f = e.target.dataset.f;
        if (f === 'unit' || f === 'level') {
            if (f === 'unit') {
                const unit = p.units.find(u => u.id === Number(e.target.value));
                Object.assign(l, {unit: unit.id, unitName: unit.name, factor: unit.factor});
                if (unit.prices.WHOLESALE == null) l.level = 'RETAIL';
            } else l.level = e.target.value;
            l.price = priceFor(p, l.unit, l.level);
        } else if (f === 'quantity') l.quantity = Math.max(1, parseInt(e.target.value, 10) || 1);
        else if (f === 'price') l.price = Math.max(0, parseInt(e.target.value, 10) || 0);
        renderLines();
    });
    $('lines').addEventListener('click', e => {
        const b = e.target.closest('[data-remove]');
        if (b) { lines.splice(Number(b.dataset.remove), 1); renderLines(); }
    });

    // ── Money ────────────────────────────────────────────────────────────
    const total = () => lines.reduce((t, l) => t + l.quantity * l.price, 0);
    let paidTouched = false, receivedTouched = false;
    function totals() {
        const t = total();
        $('total').textContent = `${data.business.currency} ${fmt(t)}`;
        if (!paidTouched) $('paid').value = t;
        const paid = Math.min(Number($('paid').value) || 0, t);
        if (!receivedTouched) $('received').value = paid;
        const received = Number($('received').value) || 0;
        $('change').textContent = fmt(Math.max(0, received - paid));
        $('balance').textContent = fmt(t - paid);
        const c = customersById.get(Number($('customer').value));
        const over = c && c.credit_limit != null && balanceOf(c) + (t - paid) > c.credit_limit;
        $('override-box').hidden = !(over && data.user.is_admin);
    }
    $('paid').addEventListener('input', () => { paidTouched = true; totals(); });
    $('received').addEventListener('input', () => { receivedTouched = true; totals(); });

    function saleProblem() {
        if (!lines.length) return 'Add at least one item.';
        const t = total(), paid = Math.min(Number($('paid').value) || 0, t);
        const c = customersById.get(Number($('customer').value));
        if (!c && paid < t) return `A walk-in customer must pay the full ${fmt(t)}. Only a named customer can leave a balance.`;
        if (paid > 0 && !$('method').value) return 'Choose how the customer paid.';
        if ((Number($('received').value) || 0) < paid) return 'Cash received is less than the amount paid.';
        if (c && c.credit_limit != null && balanceOf(c) + (t - paid) > c.credit_limit && !$('override').checked) {
            return `${c.name} would owe ${fmt(balanceOf(c) + t - paid)}, over their credit limit of ${fmt(c.credit_limit)}.`
                + (data.user.is_admin ? ' Tick "Allow over the credit limit" to go ahead.' : ' Ask for more payment, or ask an admin.');
        }
        return null;
    }

    async function saveSale(print) {
        const problem = saleProblem();
        $('sell-error').textContent = problem || '';
        if (problem) return;
        if (!device) { $('sell-error').textContent = 'This device has no receipt code yet. Open the app once while online.'; return; }
        const store = data.stores.find(s => s.id === storeId());
        const t = total(), paid = Math.min(Number($('paid').value) || 0, t);
        const customer = customersById.get(Number($('customer').value)) || null;
        const record = await S.addSale({
            user_id: data.user.id, user_name: data.user.name, store: store.id, store_name: store.name,
            customer: customer ? customer.id : null, customer_name: customer ? customer.name : '',
            payment_method: paid ? Number($('method').value) : null,
            payment_method_name: paid ? $('method').selectedOptions[0].textContent : '',
            amount_paid: paid, amount_received: Math.max(Number($('received').value) || 0, paid), total: t,
            note: $('note').value.trim(),
            lines: lines.map(l => ({product: l.product, name: l.name, unit: l.unit, unit_name: l.unitName, factor: l.factor,
                                     price_level: l.level, quantity: l.quantity, price: l.price})),
        }, store.prefix);
        if (print) printReceipt(record);
        lines = []; paidTouched = receivedTouched = false;
        ['note', 'customer-find'].forEach(id => { $(id).value = ''; });
        $('customer').value = ''; $('override').checked = false;
        pending = await S.pendingEffects();
        fillCustomers('customer', '');
        renderLines(); renderPrices($('price-find').value); await renderWaiting();
        flash(`Sale ${record.receipt_no} saved on this device (${fmt(record.total)}). It is sent when the connection is back.`);
        if (reachable) sendNow(true);
    }
    $('sell-form').addEventListener('submit', e => { e.preventDefault(); saveSale(true); });
    $('save-only').addEventListener('click', () => saveSale(false));

    // ── Customer payment ─────────────────────────────────────────────────
    $('pay-form').addEventListener('submit', async e => {
        e.preventDefault();
        const c = customersById.get(Number($('pay-customer').value));
        const amount = parseInt($('pay-amount').value, 10) || 0;
        const problem = !c ? 'Choose the customer.' : amount < 1 ? 'Enter the amount received.' : !$('pay-method').value ? 'Choose how they paid.' : null;
        $('pay-error').textContent = problem || '';
        if (problem) return;
        await S.addPayment({
            user_id: data.user.id, user_name: data.user.name, customer: c.id, customer_name: c.name, amount,
            payment_method: Number($('pay-method').value), payment_method_name: $('pay-method').selectedOptions[0].textContent,
            store: data.stores.length ? data.stores[0].id : null,
            reference: $('pay-reference').value.trim(), note: $('pay-note').value.trim(),
        });
        ['pay-amount', 'pay-reference', 'pay-note', 'pay-customer-find'].forEach(id => { $(id).value = ''; });
        pending = await S.pendingEffects();
        fillCustomers('pay-customer', ''); fillCustomers('customer', '');
        await renderWaiting();
        flash(`Payment of ${fmt(amount)} from ${c.name} saved on this device. It is sent when the connection is back.`);
        if (reachable) sendNow(true);
    });

    // ── Prices and stock ─────────────────────────────────────────────────
    function renderPrices(query) {
        const q = query.trim().toLowerCase();
        const list = data.products.filter(p => !q || p.name.toLowerCase().includes(q) || (p.sku || '').toLowerCase().includes(q)).slice(0, 150);
        $('price-rows').innerHTML = list.map(p => `<tr>
            <td>${esc(p.name)}${p.sku ? `<div class="ol-muted small">${esc(p.sku)}</div>` : ''}</td>
            <td>${p.units.map(u => `${esc(u.name)}: ${fmt(u.prices.RETAIL)}${u.prices.WHOLESALE != null ? ` <span class="ol-muted">(wholesale ${fmt(u.prices.WHOLESALE)})</span>` : ''}`).join('<br>')}</td>
            <td class="text-end">${data.stores.map(s => `${data.stores.length > 1 ? esc(s.name) + ': ' : ''}${fmt(stockOf(p, s.id))} ${esc(p.units[0].name)}`).join('<br>')}</td>
        </tr>`).join('') || '<tr><td colspan="3" class="ol-muted">No products match.</td></tr>';
    }
    $('price-find').addEventListener('input', e => renderPrices(e.target.value));

    // ── Waiting to send ──────────────────────────────────────────────────
    function describe(r) {
        return r.kind === 'sale' ? `Sale ${esc(r.receipt_no)}${r.customer_name ? ' · ' + esc(r.customer_name) : ''}`
                                 : `Payment from ${esc(r.customer_name)}`;
    }
    async function renderWaiting() {
        const rows = await S.waiting();
        $('waiting-count').textContent = rows.length || '';
        $('waiting-rows').innerHTML = rows.map(r => `<tr>
            <td>${when(r.recorded_at)}</td><td>${describe(r)}</td><td>${esc(r.user_name)}</td>
            <td class="text-end">${fmt(r.kind === 'sale' ? r.total : r.amount)}</td>
            <td>${r.status === 'refused' ? `<span class="text-danger">Not sent: ${esc(r.message)}</span>` : '<span class="badge bg-warning text-dark">Waiting</span>'}</td>
            <td class="text-end text-nowrap">${r.kind === 'sale' ? `<button type="button" class="btn btn-sm btn-outline-secondary" data-print="${r.id}">Print</button>` : ''}
                ${r.status === 'refused' ? ` <button type="button" class="btn btn-sm btn-outline-danger" data-drop="${r.id}">Remove</button>` : ''}</td>
        </tr>`).join('') || '<tr><td colspan="6" class="ol-muted">Nothing waiting.</td></tr>';
        const sent = await S.sentList();
        $('sent-rows').innerHTML = sent.slice(0, 15).map(r => `<tr><td>${when(r.sent_at)}</td><td>${describe(r)}</td>
            <td class="text-end">${fmt(r.kind === 'sale' ? r.total : r.amount)}</td>
            <td>${(r.issues || []).length ? '<span class="text-warning">Sent; a manager will check it</span>' : 'Sent'}</td></tr>`).join('')
            || '<tr><td class="ol-muted">Nothing sent yet.</td></tr>';
    }
    $('waiting-rows').addEventListener('click', async e => {
        const p = e.target.closest('[data-print]'), d = e.target.closest('[data-drop]');
        if (p) printReceipt((await S.waiting()).find(r => r.id === p.dataset.print), true);
        if (d && confirm('Remove this record from the device? It will NOT reach the books. Write it down first if it happened.')) {
            await S.dropWaiting(d.dataset.drop);
            pending = await S.pendingEffects();
            await renderWaiting(); renderLines();
        }
    });

    async function sendNow(quiet) {
        if (!reachable && !(await ping())) { if (!quiet) $('send-note').textContent = 'No connection yet. They are sent by themselves once it is back.'; return; }
        $('send-note').textContent = 'Sending...';
        try {
            const r = await S.sendWaiting({id: data.user.id, is_manager: false});
            const parts = [];
            if (r.sent.length) parts.push(`${r.sent.length} sent`);
            if (r.refused.length) parts.push(`${r.refused.length} could not be sent (see why below)`);
            if (r.signedOut) parts.push('sign in to send the rest');
            else if (r.waiting) parts.push(`${r.waiting} still waiting` + (r.error ? ` (${r.error})` : ''));
            const text = parts.join(', ');
            $('send-note').innerHTML = esc(text ? text[0].toUpperCase() + text.slice(1) + '.' : 'Nothing to send.') + (r.signedOut ? ' <a href="/accounts/login/?next=/offline/">Sign in</a>' : '');
            // Sent: fetch fresh stock and balances (they now include what was sent)
            if (r.sent.length) await reload();
        } catch (e) {
            $('send-note').textContent = 'Could not reach the server. Try again shortly.';
        }
        pending = await S.pendingEffects();
        await renderWaiting();
    }

    async function reload() {
        try { await S.refreshData(); } catch (e) { return; }      // signed out or offline: keep what we have
        data = await S.get('data');
        productsById.clear(); customersById.clear();
        data.products.forEach(p => productsById.set(p.id, p));
        data.customers.forEach(c => customersById.set(c.id, c));
        pending = await S.pendingEffects();
        $('data-age').textContent = `Prices and stock as of ${when(data.saved_at)}`;
        fillCustomers('customer', $('customer-find').value); fillCustomers('pay-customer', $('pay-customer-find').value);
        renderLines(); renderPrices($('price-find').value);
    }
    $('send-now').addEventListener('click', () => sendNow(false));

    // ── Receipt, printed here ────────────────────────────────────────────
    function printReceipt(r, copy) {
        const b = data.business, paper = b.receipt_paper || '80mm';
        const width = paper === '58mm' ? '58mm' : paper === 'a4' ? '182mm' : '80mm';
        const lineRows = r.lines.map(l => `<div class="line"><div class="name">${esc(l.name)}</div>
            <div class="calc"><span>${fmt(l.quantity)} ${esc(l.unit_name)} &times; ${fmt(l.price)}</span><span>${fmt(l.quantity * l.price)}</span></div></div>`).join('');
        const html = `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Receipt ${esc(r.receipt_no)}</title><style>
            @page { ${paper === 'a4' ? 'size: A4; margin: 14mm;' : `size: ${paper} auto; margin: 0;`} }
            body { margin: 0; font-family: Helvetica, Arial, sans-serif; color: #000; }
            .receipt { width: ${width}; padding: 4mm 5mm 6mm; font-size: ${paper === '58mm' ? '10.5px' : '12px'}; line-height: 1.35; box-sizing: border-box; }
            .center { text-align: center; } .muted { font-size: .9em; }
            .rule { border-top: 1px dashed #000; margin: 2.5mm 0; }
            .logo { max-width: 60%; max-height: 18mm; display: block; margin: 0 auto 1.5mm; }
            .biz { font-size: 1.35em; font-weight: 800; text-transform: uppercase; }
            .title { margin: 2.5mm 0; padding: 1.5mm; border: 1.5px solid #000; text-align: center; font-weight: 800; letter-spacing: .08em; }
            .banner { margin: 2mm 0; padding: 1.2mm; text-align: center; font-weight: 800; background: #000; color: #fff; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
            table { width: 100%; border-collapse: collapse; } td { padding: .3mm 0; vertical-align: top; } td:last-child { text-align: right; }
            .line { padding: 1mm 0; } .name { font-weight: 600; } .calc { display: flex; justify-content: space-between; }
            .grand td { font-size: 1.3em; font-weight: 800; } .footer { white-space: pre-line; }
        </style></head><body><div class="receipt">
            <div class="center">${b.logo ? `<img class="logo" src="${b.logo}" alt="">` : ''}
                ${b.name ? `<div class="biz">${esc(b.name)}</div>` : ''}${b.motto ? `<div><i>${esc(b.motto)}</i></div>` : ''}
                ${b.address ? `<div>${esc(b.address)}</div>` : ''}${b.phones.length ? `<div>Tel: ${b.phones.map(esc).join(' / ')}</div>` : ''}
                ${b.vat_rate && b.tin ? `<div>TIN: ${esc(b.tin)}</div>` : ''}</div>
            <div class="title">RECEIPT</div>
            <div class="banner">RECORDED OFFLINE</div>${copy ? '<div class="banner">COPY</div>' : ''}
            <table>
                <tr><td>Receipt no.</td><td><strong>${esc(r.receipt_no)}</strong></td></tr>
                <tr><td>Date</td><td>${new Date(r.recorded_at).toLocaleString([], {day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'})}</td></tr>
                <tr><td>Store</td><td>${esc(r.store_name)}</td></tr>
                <tr><td>Served by</td><td>${esc(r.user_name)}</td></tr>
                <tr><td>Customer</td><td>${esc(r.customer_name || 'Walk-in')}</td></tr>
            </table>
            <div class="rule"></div>${lineRows}<div class="rule"></div>
            <table>
                <tr class="grand"><td>TOTAL</td><td>${esc(b.currency)} ${fmt(r.total)}</td></tr>
                <tr><td>Paid${r.payment_method_name ? ` (${esc(r.payment_method_name)})` : ''}</td><td>${fmt(r.amount_paid)}</td></tr>
                ${r.amount_received && r.amount_received !== r.amount_paid ? `<tr><td>Cash received</td><td>${fmt(r.amount_received)}</td></tr>` : ''}
                ${r.amount_received > r.amount_paid ? `<tr><td>Change</td><td>${fmt(r.amount_received - r.amount_paid)}</td></tr>` : ''}
                ${r.total > r.amount_paid ? `<tr><td><strong>Balance on account</strong></td><td><strong>${fmt(r.total - r.amount_paid)}</strong></td></tr>` : ''}
            </table>
            ${b.receipt_footer ? `<div class="rule"></div><div class="center footer">${esc(b.receipt_footer)}</div>` : ''}
        </div></body></html>`;
        const frame = $('print-frame');
        frame.onload = () => { try { frame.contentWindow.focus(); frame.contentWindow.print(); } catch (e) { /* blocked */ } };
        frame.srcdoc = html;
    }

    start().catch(err => {
        $('no-data').hidden = false;
        $('no-data').querySelector('p').textContent = 'This browser could not open its offline storage: ' + err.message;
    });
})();
