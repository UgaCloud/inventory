/*
 * On every signed-in page (basic/base.html): keep this browser ready to sell
 * offline, and send what was recorded offline once the connection is back.
 * Settings come from the script tag's data attributes.
 */
(function () {
    'use strict';
    const me = document.currentScript && document.currentScript.dataset;
    if (!me || !window.indexedDB || !window.OfflineStore) return;
    const store = window.OfflineStore;
    const user = {id: Number(me.userId), is_manager: me.manager === '1'};
    const canUse = me.offline === '1';
    const DATA_EVERY = 5 * 60 * 1000, SEND_EVERY = 60 * 1000;

    // The service worker opens the offline page when the network is gone
    // (browsers only allow it on https and on localhost)
    if (canUse && 'serviceWorker' in navigator && window.isSecureContext) {
        navigator.serviceWorker.register('/sw.js', {scope: '/'}).catch(() => {});
    }

    // ── A bar at the top while offline, and a count of what is waiting ──
    const bar = document.createElement('div');
    bar.className = 'offline-bar';
    bar.setAttribute('role', 'status');
    bar.hidden = true;
    document.body.prepend(bar);
    const style = document.createElement('style');
    style.textContent = '.offline-bar{position:sticky;top:0;z-index:1100;padding:.5rem 1rem;text-align:center;font-weight:600;font-size:.9rem}'
        + '.offline-bar.is-offline{background:#dc3545;color:#fff}.offline-bar.is-waiting{background:#fff3cd;color:#664d03}'
        + '.offline-bar a{color:inherit;text-decoration:underline;margin-left:.5rem}';
    document.head.appendChild(style);

    async function showState(note) {
        let count = 0;
        try { count = (await store.waiting()).length; } catch (e) { /* storage unavailable */ }
        if (!navigator.onLine) {
            bar.className = 'offline-bar is-offline';
            bar.innerHTML = 'No internet connection.' + (canUse ? ' <a href="/offline/">Keep selling offline</a>' : '');
            bar.hidden = false;
        } else if (count) {
            bar.className = 'offline-bar is-waiting';
            bar.innerHTML = '';
            bar.append(note || `${count} offline record${count === 1 ? '' : 's'} waiting to send.`);
            const link = document.createElement('a');
            link.href = '/offline/#waiting';
            link.textContent = 'See them';
            bar.append(link);
            bar.hidden = false;
        } else {
            bar.hidden = true;
        }
    }

    async function tick() {
        if (!navigator.onLine) return showState();
        try {
            if (canUse) {
                const data = await store.get('data');
                const age = data ? Date.now() - Date.parse(data.saved_at) : Infinity;
                if (age > DATA_EVERY || data.user.id !== user.id) await store.refreshData();
                if (me.sell === '1') await store.ensureDevice();
            }
            const result = await store.sendWaiting(user);
            let note = '';
            if (result.refused.length) note = `${result.refused.length} offline record(s) could not be sent.`;
            await showState(note);
        } catch (e) {
            await showState();
        }
    }

    // Logging out on purpose (not the idle timeout) removes the kept
    // customer and price data from this browser; anything waiting stays
    document.addEventListener('click', e => {
        const link = e.target.closest('a.logout');
        if (link) store.forget().catch(() => {});
    }, true);

    window.addEventListener('online', tick);
    window.addEventListener('offline', () => showState());
    tick();
    setInterval(tick, SEND_EVERY);
})();
