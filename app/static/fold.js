// Sections that can be folded away (<details data-remember="name">) stay as you left them across reloads
// (the public queue page refreshes itself every 30 s).
document.querySelectorAll('details[data-remember]').forEach(d => {
  const key = 'cq-open-' + d.dataset.remember;
  try { const v = localStorage.getItem(key); if (v !== null) d.open = (v === '1'); } catch (e) { /* storage blocked: keep the default */ }
  d.addEventListener('toggle', () => { try { localStorage.setItem(key, d.open ? '1' : '0'); } catch (e) { /* ignore */ } });
});
