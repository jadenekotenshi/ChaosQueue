// Show submission times in the viewer's own timezone. The server writes UTC text inside <time class="stamp">;
// the UTC time stays in the tooltip. No animation. If anything is odd, the UTC text is simply left as it is.
document.querySelectorAll('time.stamp').forEach((t) => {
  const d = new Date(t.getAttribute('datetime'));
  if (isNaN(d)) return;
  t.textContent = d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
});
