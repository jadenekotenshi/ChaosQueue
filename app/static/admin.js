// Confirm dangerous actions (inline handlers are blocked by our CSP)
document.querySelectorAll('form[data-confirm]').forEach(f =>
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

// Same confirmation for links that open a song in a new tab (e.g. a song with a flashing-lights warning)
document.querySelectorAll('a[data-confirm]').forEach(a =>
  a.addEventListener('click', e => { if (!confirm(a.dataset.confirm)) e.preventDefault(); }));
