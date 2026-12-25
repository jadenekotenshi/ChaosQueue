// Manual review of a blocked video. Nothing plays by itself: jumping to a flagged moment always leaves it paused,
// and leaving the tab pauses it.
(function () {
  const v = document.getElementById('rv');
  if (!v) return;
  const speed = document.getElementById('rvspeed'), stop = document.getElementById('rvstop'), msg = document.getElementById('rvmsg');
  document.querySelectorAll('button.seek').forEach(b => b.addEventListener('click', () => {
    v.pause(); v.hidden = false; v.currentTime = Number(b.dataset.seek) || 0;
  }));
  speed.addEventListener('change', () => { v.playbackRate = v.defaultPlaybackRate = Number(speed.value) || 1; });
  stop.addEventListener('click', () => {
    v.pause(); v.hidden = !v.hidden;
    stop.textContent = v.hidden ? 'Show the video again' : 'STOP AND HIDE';
  });
  v.addEventListener('error', () => { msg.hidden = false; });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState !== 'visible') v.pause(); });
})();
