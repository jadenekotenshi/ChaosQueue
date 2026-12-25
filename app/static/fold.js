// Sections that can be folded away (<details data-remember="name">) stay as you left them across reloads
// (the public queue page refreshes itself every 30 s).
document.querySelectorAll('details[data-remember]').forEach(d => {
  const key = 'cq-open-' + d.dataset.remember;
  try { const v = localStorage.getItem(key); if (v !== null) d.open = (v === '1'); } catch (e) { /* storage blocked: keep the default */ }
  // Only your own click (or Enter) on the heading is remembered, not a section that the filter or the layout opened
  d.querySelector(':scope > summary').addEventListener('click', () => {
    if (d.dataset.filtered) return;
    try { localStorage.setItem(key, d.open ? '0' : '1'); } catch (e) { /* ignore */ }     // the click is about to flip it
  });
});
