const q = new URLSearchParams(location.search);
const count = Math.max(0, Math.min(10, parseInt(q.get('count') ?? '5', 10) || 0));
document.body.classList.add(q.get('pos') === 'right' ? 'right' : 'left');
const scale = parseFloat(q.get('scale') || '1');
const panel = document.getElementById('panel');
if (scale > 0 && scale !== 1) panel.style.transform = `scale(${scale})`;

const $ = id => document.getElementById(id);
let lastKey = '';

function tag(item) {
  if (item.tier === 'free') return null;
  const t = document.createElement('span');
  t.className = 'tag ' + item.tier;
  t.textContent = item.tier === 'super' ? 'PRIORITY' : 'SKIP';
  return t;
}

function render(d) {
  const key = JSON.stringify([d.now, d.next.slice(0, count), d.paid_count, d.free_count]);
  if (key === lastKey) return;
  lastKey = key;
  const now = d.now;
  $('now-title').textContent = now ? now.title : 'Nothing queued';
  const meta = $('now-meta');
  meta.replaceChildren();
  if (now) {
    const t = tag(now); if (t) { meta.append(t, ' '); }
    meta.append([now.artist, now.by && 'requested by ' + now.by].filter(Boolean).join(' · '));
  } else meta.textContent = 'Submit a song!';
  $('now').classList.remove('fade'); void $('now').offsetWidth; $('now').classList.add('fade');
  $('counts').textContent = `(${d.paid_count} paid · ${d.free_count} free)`;
  const ol = $('next');
  ol.replaceChildren();
  d.next.slice(0, count).forEach((it, i) => {
    const li = document.createElement('li');
    const pos = document.createElement('span'); pos.className = 'pos'; pos.textContent = i + 1;
    const txt = document.createElement('span'); txt.className = 'txt';
    txt.textContent = it.title + (it.artist ? ' — ' + it.artist : '');
    const by = document.createElement('span'); by.className = 'by'; by.textContent = it.by;
    li.append(pos, txt);
    const t = tag(it); if (t) li.append(t);
    li.append(by);
    ol.append(li);
  });
  $('up').hidden = count === 0;
  if (count && !d.next.length) {
    const li = document.createElement('li'); li.className = 'empty'; li.textContent = 'Nobody else in line';
    ol.append(li);
  }
  panel.hidden = false;
}

async function tick() {
  try {
    const r = await fetch('/overlay/data', { cache: 'no-store' });
    if (r.ok) render(await r.json());
  } catch (e) { /* keep last state on network blips */ }
}
tick();
setInterval(tick, 3000);
