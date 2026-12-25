// Moderator page: one filter box over every list at once (paid, free, ChaosVault, moderation, sent back, held, refused).
// It only hides rows in this browser tab: nothing about the queue changes, and the typed text is never sent anywhere.
// Waits for DOMContentLoaded, so that admin.js (layout) and fold.js (remembered folds, deferred) have settled the sections first.
document.addEventListener('DOMContentLoaded', () => {
  const box = document.getElementById('qfilter'), cols = document.getElementById('cols');
  if (!box || !cols) return;
  const bar = document.getElementById('filterbar'), status = document.getElementById('qfilterstatus');
  const clear = document.getElementById('qfilterclear'), layout = document.getElementById('colstoggle');
  const KEY = 'cq-filter', FOCUS = 'cq-filter-focus';
  const load = k => { try { return sessionStorage.getItem(k) || ''; } catch (e) { return ''; } };
  const save = (k, v) => { try { if (v) sessionStorage.setItem(k, v); else sessionStorage.removeItem(k); } catch (e) { /* storage blocked */ } };
  // Capitals and accents don't matter: "beyonce" finds "Beyoncé"
  const plain = t => t.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  // "Now playing" is not part of the filter: what is on air always stays in view.
  const sections = Array.from(cols.querySelectorAll('.list')).filter(l => !l.closest('.o1')).map(list => {
    const rows = Array.from(list.children).filter(li => li.classList.contains('row'));
    rows.forEach((li, i) => {
      li._text = plain(li.dataset.filter || '');
      if (list.tagName !== 'OL') return;                              // the queues: say where a song really stands
      const pos = document.createElement('small');
      pos.className = 'qpos';
      pos.textContent = 'No. ' + (i + 1) + ' of ' + rows.length + ' in this queue';
      li.firstElementChild.prepend(pos);
    });
    const none = document.createElement('li');
    none.className = 'empty nomatch';
    none.textContent = 'No match here.';
    none.hidden = true;
    if (rows.length) list.append(none);
    return {rows, none, fold: list.closest('details[data-remember]')};
  });
  const total = sections.reduce((n, s) => n + s.rows.length, 0);

  function apply() {
    const words = plain(box.value).split(/\s+/).filter(Boolean), on = words.length > 0;
    let shown = 0;
    sections.forEach(s => {
      let hits = 0;
      s.rows.forEach(li => {
        const hit = words.every(w => li._text.includes(w));
        li.hidden = !hit;
        if (hit) hits++;
      });
      shown += hits;
      s.none.hidden = !on || hits > 0;
      if (!s.fold) return;
      // Unfold a folded section that has a match, and put it back as it was once the filter is cleared
      if (on && s.was === undefined) { s.was = s.fold.open; s.fold.dataset.filtered = '1'; }
      if (on) s.fold.open = s.was || hits > 0;
      else if (s.was !== undefined) { s.fold.open = s.was; delete s.was; delete s.fold.dataset.filtered; }
    });
    cols.classList.toggle('filtering', on);
    bar.classList.toggle('on', on);
    clear.hidden = !on;
    status.textContent = on ? 'Showing ' + shown + ' of ' + total + ' songs' : '';
  }
  function reset() { box.value = ''; save(KEY, ''); apply(); box.focus(); }

  box.addEventListener('input', () => { box.dataset.typed = Date.now(); save(KEY, box.value); apply(); });
  box.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); reset(); } });
  clear.addEventListener('click', reset);
  // Switching layout folds and unfolds sections itself: undo ours first, then start again from what it chose
  if (layout) {
    document.addEventListener('click', e => {
      if (e.target === layout) sections.forEach(s => { if (s.fold && s.was !== undefined) s.fold.open = s.was; });
    }, true);
    layout.addEventListener('click', () => {
      sections.forEach(s => { if (s.fold && s.was !== undefined) s.was = s.fold.open; });
      apply();
    });
  }

  // The filter survives this page's own refreshes and the reload after Approve, Move and so on, in this tab only
  window.addEventListener('pagehide', () => save(FOCUS, document.activeElement === box ? '1' : ''));
  box.value = load(KEY);
  apply();
  bar.hidden = false;
  if (load(FOCUS)) { box.focus({preventScroll: true}); box.setSelectionRange(box.value.length, box.value.length); }
  save(FOCUS, '');
});
