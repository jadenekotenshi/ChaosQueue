const q = new URLSearchParams(location.search);
const count = Math.max(0, Math.min(10, parseInt(q.get('count') ?? q.get('maxItems') ?? '5', 10) || 0));
// ?view=queue | now | alerts | all (default). Like Nero, each can be its own Browser Source.
const asked = q.get('view') || document.body.dataset.defaultView;      // /queueoverlay defaults to the queue view
const view = ['queue', 'now', 'alerts'].includes(asked) ? asked : 'all';
document.body.dataset.view = view;
if (q.get('label') === '0') document.body.classList.add('nolabel');
document.body.classList.add(q.get('pos') === 'right' ? 'right' : 'left');
const scale = parseFloat(q.get('scale') || '1');
const panel = document.getElementById('panel');
if (scale > 0 && scale !== 1) panel.style.transform = `scale(${scale})`;

const $ = id => document.getElementById(id);
let lastKey = '';
const popupOn = q.get('popup') !== '0' && (view === 'all' || view === 'alerts');   // popups only in the sources meant to show them
const seen = new Set();
const pending = [];
let showing = false;

function tag(item) {
  if (item.tier === 'free') return null;
  const t = document.createElement('span');
  t.className = 'tag ' + item.tier;
  t.textContent = item.tier === 'super' ? 'PRIORITY' : 'SKIP';
  return t;
}

function render(d) {
  const key = JSON.stringify([d.now, d.next.slice(0, count), d.paid_count, d.free_count, d.show]);
  if (key === lastKey) return;
  lastKey = key;
  const now = d.now;
  $('now-title').textContent = now ? now.title : (d.next.length ? 'Starting soon…' : 'Nothing queued');
  const meta = $('now-meta');
  meta.replaceChildren();
  if (now) {
    const t = tag(now); if (t) { meta.append(t, ' '); }
    meta.append([now.artist, now.by && 'requested by ' + now.by].filter(Boolean).join(' · '));
  } else meta.textContent = d.next.length ? 'Next: ' + d.next[0].title : 'Submit a song!';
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
    if (it.warning) { const wt = document.createElement('span'); wt.className = 'tag warn'; wt.textContent = '⚠'; li.append(wt); }
    const t = tag(it); if (t) li.append(t);
    li.append(by);
    ol.append(li);
  });
  $('up').hidden = count === 0;
  if (count && !d.next.length) {
    const li = document.createElement('li'); li.className = 'empty'; li.textContent = 'Nobody else in line';
    ol.append(li);
  }
  const w = $('warn');
  const wmsg = now && now.warning ? '⚠ FLASHING LIGHTS WARNING'
             : (d.next[0] && d.next[0].warning ? '⚠ FLASHING LIGHTS WARNING: NEXT SONG' : '');
  w.textContent = wmsg; w.hidden = !wmsg;
  const st = $('status');
  const msg = d.show.state === 'closed' ? 'QUEUE CLOSED'
            : d.show.state === 'ended' ? 'SHOW HAS ENDED'
            : d.show.total_full ? 'QUEUE FULL'
            : (d.show.free_full && !d.show.paid_only_manual) ? 'FREE QUEUE FULL: PAID ONLY'
            : d.show.paid_only ? 'PAID SUBMISSIONS ONLY' : '';
  st.textContent = msg; st.hidden = !msg;
  panel.hidden = false;
}

// ---- popup when someone buys a skip / priority skip (approved moments ago)
function enqueuePopups(list) {
  for (const p of list || []) {
    if (seen.has(p.id)) continue;
    seen.add(p.id);
    pending.push(p);
  }
  if (!showing) nextPopup();
}

function nextPopup() {
  const p = popupOn ? pending.shift() : (pending.length = 0, null);
  const el = $('popup');
  if (!p) { showing = false; return; }
  showing = true;
  const sup = p.tier === 'super';
  $('popup-img').src = sup ? '/static/img/priority_skip.png' : '/static/img/skip.png';
  $('popup-head').textContent = `${p.by} ${sup ? 'used a PRIORITY SKIP!' : 'skipped the line!'}`;
  $('popup-song').textContent = p.title + (p.artist ? ' — ' + p.artist : '');
  el.classList.add('show');
  setTimeout(() => { el.classList.remove('show'); setTimeout(nextPopup, 1200); }, 7000);
}

async function tick() {
  try {
    const r = await fetch('/overlay/data', { cache: 'no-store' });
    if (r.ok) { const d = await r.json(); render(d); enqueuePopups(d.popups); }
  } catch (e) { /* keep last state on network blips */ }
}
tick();
setInterval(tick, 3000);
