// Confirm dangerous actions (inline handlers are blocked by our CSP)
document.querySelectorAll('form[data-confirm]').forEach(f =>
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

// Same confirmation for links that open a song in a new tab (e.g. a song with a flashing-lights warning)
document.querySelectorAll('a[data-confirm]').forEach(a =>
  a.addEventListener('click', e => { if (!confirm(a.dataset.confirm)) e.preventDefault(); }));

// Sections that can be folded away (<details data-remember="name">) stay as you left them across reloads.
document.querySelectorAll('details[data-remember]').forEach(d => {
  const key = 'cq-open-' + d.dataset.remember;
  try { const v = localStorage.getItem(key); if (v !== null) d.open = (v === '1'); } catch (e) { /* storage blocked: keep the default */ }
  d.addEventListener('toggle', () => { try { localStorage.setItem(key, d.open ? '1' : '0'); } catch (e) { /* ignore */ } });
});

// Keep the moderator page current: every few seconds ask the server whether tonight's queue has changed (a song was
// approved, moved, played, held... by anyone) and reload only then. Never reloads while you are typing or have
// typed something, and a hidden tab catches up when you come back. A plain reload: no animation.
(function () {
  const marker = document.querySelector('[data-live-queue]');
  if (!marker) return;
  let last = marker.dataset.liveQueue || null, busy = false;       // the state this page was drawn from
  function dirty() {
    const a = document.activeElement;
    if (a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT')) return true;
    return Array.from(document.querySelectorAll('input[name=reason], input[name=position], textarea')).some(el => el.value.trim() !== '');
  }
  async function tick() {
    if (busy || document.visibilityState !== 'visible') return;
    busy = true;
    try {
      const r = await fetch('/admin/pulse', {credentials: 'same-origin', cache: 'no-store'});
      if (r.ok) {
        const v = (await r.json()).v;
        if (last === null) last = v;
        else if (v !== last && !dirty()) location.reload();      // if you are typing, try again next time
      }
    } catch (e) { /* offline or restarting: try again next time */ }
    busy = false;
  }
  setInterval(tick, 4000);
  document.addEventListener('visibilitychange', tick);
})();
