/*
 * Selling offline: what this browser keeps (IndexedDB) and how it sends it.
 * Used by the offline page (offline-app.js) and by every signed-in page
 * (offline-sync.js), which keep the data fresh and send what is waiting.
 * Server side: app/services/offline.py, app/views/offline_views.py.
 *
 * Kept here:
 *   kv      data (products, prices, stock, customers ... as of a time),
 *           device ({code}), numbers ({receipt prefix: last number used})
 *   outbox  sales and customer payments waiting to be sent, oldest first
 *   sent    the last records sent (for the Waiting to send list)
 */
(function (global) {
    'use strict';
    const DB_NAME = 'inventory-offline', DB_VERSION = 1, SENT_KEPT = 50;
    const URLS = {
        data: '/offline/data/', device: '/offline/device/',
        sale: '/offline/send/sale/', payment: '/offline/send/payment/',
    };
    let dbPromise = null;

    function open() {
        if (!dbPromise) {
            dbPromise = new Promise((resolve, reject) => {
                const req = indexedDB.open(DB_NAME, DB_VERSION);
                req.onupgradeneeded = () => {
                    const db = req.result;
                    if (!db.objectStoreNames.contains('kv')) db.createObjectStore('kv');
                    if (!db.objectStoreNames.contains('outbox')) db.createObjectStore('outbox', {keyPath: 'id'});
                    if (!db.objectStoreNames.contains('sent')) db.createObjectStore('sent', {keyPath: 'id'});
                };
                req.onsuccess = () => resolve(req.result);
                req.onerror = () => reject(req.error);
            });
        }
        return dbPromise;
    }

    async function run(stores, mode, work) {
        const db = await open();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(stores, mode);
            let result;
            Promise.resolve(work(tx)).then(r => { result = r; }, reject);
            tx.oncomplete = () => resolve(result);
            tx.onerror = () => reject(tx.error);
            tx.onabort = () => reject(tx.error || new Error('Not saved'));
        });
    }
    const wrap = req => new Promise((resolve, reject) => {
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });

    const get = key => run(['kv'], 'readonly', tx => wrap(tx.objectStore('kv').get(key)));
    const put = (key, value) => run(['kv'], 'readwrite', tx => { tx.objectStore('kv').put(value, key); });
    const remove = key => run(['kv'], 'readwrite', tx => { tx.objectStore('kv').delete(key); });

    const waiting = () => run(['outbox'], 'readonly', tx => wrap(tx.objectStore('outbox').getAll()))
        .then(rows => rows.sort((a, b) => a.created_at.localeCompare(b.created_at)));
    const sentList = () => run(['sent'], 'readonly', tx => wrap(tx.objectStore('sent').getAll()))
        .then(rows => rows.sort((a, b) => b.sent_at.localeCompare(a.sent_at)));

    function newId() {
        if (global.crypto && crypto.randomUUID) return crypto.randomUUID();
        const b = crypto.getRandomValues(new Uint8Array(16));
        b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
        const h = [...b].map(x => x.toString(16).padStart(2, '0')).join('');
        return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
    }

    /*
     * Save a sale with the next receipt number of this device, in one
     * transaction: two tabs selling at once can't take the same number.
     */
    async function addSale(sale, prefix) {
        const device = await get('device');
        if (!device) throw new Error('This device has no offline code yet. Open the app once while online.');
        return run(['kv', 'outbox'], 'readwrite', async tx => {
            const kv = tx.objectStore('kv');
            const numbers = (await wrap(kv.get('numbers'))) || {};
            const next = (numbers[prefix] || 0) + 1;
            numbers[prefix] = next;
            kv.put(numbers, 'numbers');
            const record = Object.assign({}, sale, {
                id: newId(), kind: 'sale', status: 'waiting', created_at: new Date().toISOString(),
                device: device.code, receipt_no: `${prefix}-${device.code}-${String(next).padStart(4, '0')}`,
            });
            record.recorded_at = record.created_at;
            tx.objectStore('outbox').put(record);
            return record;
        });
    }

    async function addPayment(payment) {
        const record = Object.assign({}, payment, {
            id: newId(), kind: 'payment', status: 'waiting', created_at: new Date().toISOString(),
        });
        record.recorded_at = record.created_at;
        await run(['outbox'], 'readwrite', tx => { tx.objectStore('outbox').put(record); });
        return record;
    }

    const dropWaiting = id => run(['outbox'], 'readwrite', tx => { tx.objectStore('outbox').delete(id); });

    // ── Talking to the server ───────────────────────────────────────────
    function csrf() {
        const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return m ? decodeURIComponent(m[1]) : '';
    }

    class SignedOut extends Error {}

    async function call(url, body) {
        const options = {credentials: 'same-origin', cache: 'no-store',
                         headers: {'X-Requested-With': 'XMLHttpRequest', 'X-Background-Refresh': '1'}};
        if (body !== undefined) {
            options.method = 'POST';
            options.headers['Content-Type'] = 'application/json';
            options.headers['X-CSRFToken'] = csrf();
            options.body = JSON.stringify(body);
        }
        const r = await fetch(url, options);
        // Signed out: Django sends the login page
        if (r.redirected || !(r.headers.get('content-type') || '').includes('json')) {
            if (r.status === 403) throw new Error('Not allowed (403). Reload the page and try again.');
            throw new SignedOut('Sign in to send.');
        }
        const data = await r.json();
        return {status: r.status, data};
    }

    async function refreshData() {
        const {status, data} = await call(URLS.data);
        if (status !== 200) throw new Error(data.message || `Error ${status}`);
        data.saved_at = new Date().toISOString();
        await put('data', data);
        return data;
    }

    async function ensureDevice(force) {
        const device = await get('device');
        const day = new Date().toISOString().slice(0, 10);
        if (device && device.checked === day && !force) return device;
        const {status, data} = await call(URLS.device, {code: device ? device.code : null,
                                                        label: navigator.userAgent.slice(0, 90)});
        if (status !== 200) throw new Error(data.message || `Error ${status}`);
        // A fresh browser carries on after the numbers this device already used
        await run(['kv'], 'readwrite', async tx => {
            const kv = tx.objectStore('kv');
            const numbers = (await wrap(kv.get('numbers'))) || {};
            if (device && device.code !== data.code) for (const k of Object.keys(numbers)) delete numbers[k];
            for (const [prefix, n] of Object.entries(data.last_numbers || {})) numbers[prefix] = Math.max(numbers[prefix] || 0, n);
            kv.put(numbers, 'numbers');
            kv.put({code: data.code, checked: day}, 'device');
        });
        return {code: data.code};
    }

    /*
     * Send what is waiting, oldest first. Only the person who recorded a
     * record (or a manager) may send it: others' records wait for them.
     * Returns {sent, refused, waiting, signedOut}.
     */
    let sending = null;
    function sendWaiting(me) {
        if (!sending) sending = doSend(me).finally(() => { sending = null; });
        return sending;
    }
    async function doSend(me) {
        const result = {sent: [], refused: [], waiting: 0, signedOut: false};
        for (const record of await waiting()) {
            const mine = me && (record.user_id === me.id || me.is_manager);
            if (!mine) { result.waiting++; continue; }
            let reply;
            try {
                reply = await call(record.kind === 'sale' ? URLS.sale : URLS.payment, record);
            } catch (e) {
                if (e instanceof SignedOut) result.signedOut = true;
                result.waiting++;
                result.error = e.message;
                break;      // offline or signed out: try again later
            }
            if (reply.status === 200 && reply.data.ok) {
                await run(['outbox', 'sent'], 'readwrite', async tx => {
                    tx.objectStore('outbox').delete(record.id);
                    const sent = tx.objectStore('sent');
                    sent.put(Object.assign({}, record, {status: 'sent', sent_at: new Date().toISOString(),
                                                        issues: reply.data.issues || []}));
                    const all = await wrap(sent.getAll());
                    all.sort((a, b) => b.sent_at.localeCompare(a.sent_at)).slice(SENT_KEPT)
                        .forEach(old => sent.delete(old.id));
                });
                result.sent.push(Object.assign({}, record, {issues: reply.data.issues || []}));
            } else {
                // Kept on the device with the reason, so nothing is lost
                const message = (reply.data && reply.data.message) || `Error ${reply.status}`;
                await run(['outbox'], 'readwrite', tx => {
                    tx.objectStore('outbox').put(Object.assign({}, record, {status: 'refused', message}));
                });
                result.refused.push(Object.assign({}, record, {message}));
            }
        }
        return result;
    }

    // Stock and balances as the device sees them: the last data minus what is waiting
    async function pendingEffects() {
        const stock = {}, balances = {};
        for (const r of await waiting()) {
            if (r.kind === 'sale') {
                for (const line of r.lines) {
                    const key = `${line.product}:${r.store}`;
                    stock[key] = (stock[key] || 0) + line.quantity * line.factor;
                }
                if (r.customer) balances[r.customer] = (balances[r.customer] || 0) + (r.total - r.amount_paid);
            } else if (r.kind === 'payment') {
                balances[r.customer] = (balances[r.customer] || 0) - r.amount;
            }
        }
        return {stock, balances};
    }

    global.OfflineStore = {
        get, put, remove, waiting, sentList, addSale, addPayment, dropWaiting,
        refreshData, ensureDevice, sendWaiting, pendingEffects, SignedOut,
        forget: () => remove('data'),
    };
})(window);
