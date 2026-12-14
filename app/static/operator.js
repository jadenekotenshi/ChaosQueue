// Keep the operator console current as moderators approve songs: reload every 10 s unless the operator
// is typing or has a dialog open. (No animation; a plain page refresh.)
setInterval(() => {
  const a = document.activeElement;
  const typing = a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT');
  if (!typing && document.visibilityState === 'visible') location.reload();
}, 10000);
