// Keep the operator console current as moderators approve songs: reload every 10 s unless the operator
// is typing, has a dialog or an "Edit link or file" form open, or is listening to a song in this tab (a reload would cut it off).
// (No animation; a plain page refresh.)
function listening() {
  return [...document.querySelectorAll('audio')].some(a => !a.paused || (a.currentTime > 0 && !a.ended));
}
setInterval(() => {
  const a = document.activeElement;
  const typing = a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT');
  const editing = document.querySelector('details.editlink[open]');
  if (!typing && !editing && !listening() && document.visibilityState === 'visible') location.reload();
}, 10000);

// Play / pause the song on air as audio in this tab. The server only ever offers audio (never video) and only
// for the song that is on air; if it refuses, say so instead of failing silently.
const playBtn = document.getElementById('playaudio'), audio = document.getElementById('localaudio');
if (playBtn && audio) {
  const cap = document.getElementById('playcap');
  const show = () => {
    const on = !audio.paused;
    playBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    playBtn.classList.toggle('on', on);
    if (cap) cap.textContent = on ? playBtn.dataset.pause : (audio.currentTime > 0 && !audio.ended ? 'Resume' : playBtn.dataset.play);
  };
  playBtn.addEventListener('click', () => {
    if (audio.paused) { audio.play().catch(() => { if (cap) cap.textContent = 'Could not play'; }); }
    else { audio.pause(); }
  });
  ['play', 'pause', 'ended', 'emptied'].forEach(ev => audio.addEventListener(ev, show));
  audio.addEventListener('error', () => { if (cap) cap.textContent = 'Could not play'; });
}
