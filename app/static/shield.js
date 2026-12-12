// Emergency Kill Video from the operator page: Ctrl+Shift+K (no menu navigation needed).
// For a system-wide shortcut use the bearer-token endpoint, see docs/chaosshield/OPERATOR_GUIDE.md.
document.addEventListener('keydown', e => {
  if (e.ctrlKey && e.shiftKey && (e.key === 'K' || e.key === 'k')) {
    e.preventDefault();
    fetch('/admin/shield/kill', { method: 'POST', credentials: 'same-origin' })
      .finally(() => location.reload());
  }
});
