const r = document.querySelectorAll('input[name=source_type]');
function sync(){ const f = document.querySelector('input[name=source_type]:checked').value==='file';
  document.getElementById('file-box').hidden=!f; document.getElementById('link-box').hidden=f; }
r.forEach(x=>x.addEventListener('change',sync)); sync();

// Give the submit button some feedback, and stop double-clicks from sending twice.
const form = document.querySelector('form[action="/submit"]');
const sending = document.getElementById('sending');
function ready(){ form.dataset.busy = ''; sending.hidden = true;
  const b = form.querySelector('button[type=submit]'); b.disabled = false; b.classList.remove('busy'); }
form.addEventListener('submit', e => {
  if (form.dataset.busy) { e.preventDefault(); return; }
  form.dataset.busy = '1'; sending.hidden = false;
  const b = form.querySelector('button[type=submit]');
  setTimeout(() => { b.disabled = true; b.classList.add('busy'); }, 0);   // after the browser has read the form
  // a stalled upload shouldn't leave the button locked forever
  setTimeout(ready, 15 * 60 * 1000);
});
window.addEventListener('pageshow', ready);                               // back button restores the page
// After a refusal the page reloads at the top: make sure the explanation is what people see.
const problem = document.getElementById('problem');
if (problem) { problem.scrollIntoView({block: 'center'}); problem.focus({preventScroll: true}); }
