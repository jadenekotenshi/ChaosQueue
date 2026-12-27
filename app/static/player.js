// ChaosShield controlled player. Fail closed: video is visible ONLY while the latest successful
// state response says mode === 'video'. Any error, timeout or unknown mode hides the video at once
// (audio keeps playing where possible).
const key = new URLSearchParams(location.search).get('key') || '';
const v = document.getElementById('v'), a = document.getElementById('a');
const sub = document.getElementById('bd-sub');
let curId = null, curMode = 'idle', curSrc = '', failedId = null;    // failedId: a video this browser couldn't play

function hideVideo() { v.classList.remove('on'); }

function stopAll() {
  hideVideo(); v.pause(); v.removeAttribute('src'); v.load();
  a.pause(); a.removeAttribute('src'); a.load(); curId = null; curMode = 'idle'; curSrc = '';
}

function apply(s) {
  const id = s.sub_id ?? null;
  if (s.mode === 'video' && failedId === id && s.audio_url) s = { ...s, mode: 'audio', media_url: s.audio_url };   // its sound still plays
  sub.textContent = s.title ? `${s.title}${s.by ? ' · ' + s.by : ''}` : '';
  if (s.mode === 'video') {
    if (curMode === 'audio') { a.pause(); }
    if (curId !== id || curMode !== 'video') {
      a.pause(); a.removeAttribute('src');
      v.src = s.media_url; curSrc = s.media_url; v.play().catch(() => {});
    }
    v.classList.add('on');            // visible only on a fresh authorized response
    curId = id; curMode = 'video';
  } else if (s.mode === 'audio') {
    const switching = curMode === 'video' && curId === id && s.media_url;
    hideVideo();                       // hide first, then switch the sound source
    if (switching) {                   // video was just revoked (e.g. Kill): keep the audio going
      const t = v.currentTime;
      v.pause(); v.removeAttribute('src'); v.load();
      a.src = s.media_url; a.currentTime = t; a.play().catch(() => {});
    } else if (curId !== id || curMode !== 'audio') {
      v.pause(); v.removeAttribute('src');
      a.src = s.media_url; a.play().catch(() => {});
    }
    curId = id; curMode = 'audio';
  } else {
    stopAll();
  }
}

async function tick() {
  const ctl = new AbortController();
  const to = setTimeout(() => ctl.abort(), 1500);
  try {
    const r = await fetch(`/shield/player/state?key=${encodeURIComponent(key)}`, { cache: 'no-store', signal: ctl.signal });
    if (!r.ok) throw new Error(r.status);
    apply(await r.json());
  } catch (e) {
    hideVideo();                       // cannot confirm authorization => video hidden
  } finally {
    clearTimeout(to);
    setTimeout(tick, 300);
  }
}
v.addEventListener('error', () => { hideVideo(); if (curMode === 'video' && v.getAttribute('src')) failedId = curId; });
hideVideo();
tick();
