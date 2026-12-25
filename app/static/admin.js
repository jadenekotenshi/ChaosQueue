// Confirm dangerous actions (inline handlers are blocked by our CSP)
document.querySelectorAll('form[data-confirm]').forEach(f =>
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

// Same confirmation for links that open a song in a new tab (e.g. a song with a flashing-lights warning)
document.querySelectorAll('a[data-confirm]').forEach(a =>
  a.addEventListener('click', e => { if (!confirm(a.dataset.confirm)) e.preventDefault(); }));

// Keep the moderator page current: every few seconds ask the server whether tonight's queue has changed (a song was
// approved, moved, played, held... by anyone) and reload only then. Never reloads while you are typing or have
// typed something, and a hidden tab catches up when you come back. A plain reload: no animation.
(function () {
  const marker = document.querySelector('[data-live-queue]');
  if (!marker) return;
  let last = marker.dataset.liveQueue || null, busy = false;       // the state this page was drawn from
  function dirty() {
    if (document.querySelector('dialog[open]')) return true;          // never reload under an open confirmation
    if (Array.from(document.querySelectorAll('audio')).some(a => !a.paused)) return true;   // nor cut off a preview
    const a = document.activeElement;
    // The filter box comes back as it was after a reload, so it only holds one up while you are actually typing in it
    if (a && a.id === 'qfilter') { if (Date.now() - (a.dataset.typed || 0) < 3000) return true; }
    else if (a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT')) return true;
    if (Array.from(document.querySelectorAll('.editlink input')).some(el => el.value !== el.defaultValue)) return true;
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

// Moderator page layout: two columns by default, or the single-column list. Remembered in this browser.
(function () {
  const cols = document.getElementById('cols'), btn = document.getElementById('colstoggle');
  if (!cols || !btn) return;
  const KEY = 'cq-layout';
  function stored() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  function apply(mode) {
    cols.classList.toggle('two', mode !== 'single');
    cols.classList.toggle('one', mode === 'single');
    btn.textContent = mode === 'single' ? 'View: single column. Switch to two columns' : 'View: two columns. Switch to single column';
    // Folded sections default to folded in two columns and open in the single list, unless you have chosen yourself.
    document.querySelectorAll('details[data-remember]').forEach(d => {
      let chosen = null;
      try { chosen = localStorage.getItem('cq-open-' + d.dataset.remember); } catch (e) { /* ignore */ }
      if (chosen === null) d.open = (mode === 'single');
    });
  }
  apply(stored() === 'single' ? 'single' : 'two');
  btn.hidden = false;
  btn.addEventListener('click', () => {
    const next = cols.classList.contains('one') ? 'two' : 'single';
    try { localStorage.setItem(KEY, next); } catch (e) { /* ignore */ }
    apply(next);
  });
})();

// Shut down public access: a confirmation dialog first (Cancel has the focus). Turning it back on needs none.
(function () {
  const open = document.getElementById('pubshut'), dlg = document.getElementById('pubdialog'), cancel = document.getElementById('pubcancel');
  if (!open || !dlg) return;
  open.addEventListener('click', () => {
    if (typeof dlg.showModal === 'function') dlg.showModal();
    else if (confirm('Shut down public access? Nobody outside this network can use the site until you turn it back on.')) dlg.querySelector('form').submit();
  });
  cancel.addEventListener('click', () => dlg.close());
})();
