// Keep the submitter's status page current: ask the server every few seconds (only while this tab is showing)
// whether anything changed (moderation, the queue, the show, a payment) and reload only then. A plain reload.
(function () {
  const card = document.querySelector('[data-pulse]');
  if (!card) return;
  const url = card.dataset.pulse;
  let last = card.dataset.mark, busy = false;
  async function tick() {
    if (busy || document.visibilityState !== 'visible') return;
    busy = true;
    try {
      const r = await fetch(url, { cache: 'no-store' });
      if (r.ok) {
        const j = await r.json();
        if (j.v && j.v !== last) { location.reload(); return; }
      }
    } catch (e) { /* offline or restarting: try again next time */ }
    finally { busy = false; }
  }
  setInterval(tick, 8000);
  document.addEventListener('visibilitychange', tick);
})();
