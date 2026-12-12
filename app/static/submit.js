const r = document.querySelectorAll('input[name=source_type]');
function sync(){ const f = document.querySelector('input[name=source_type]:checked').value==='file';
  document.getElementById('file-box').hidden=!f; document.getElementById('link-box').hidden=f; }
r.forEach(x=>x.addEventListener('change',sync)); sync();
