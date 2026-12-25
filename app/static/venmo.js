// The Venmo button. PayPal's own script draws it and talks to Venmo; the order was already made by our server for the
// exact price, and our server checks with PayPal that it was really paid. Nothing this page says is believed.
(function () {
  const box = document.getElementById('venmo');
  if (!box) return;
  const $ = (id) => document.getElementById(id);
  function say(text) { $('venmo-msg').textContent = text; $('venmo-msg').hidden = !text; }
  function none() { $('venmo-wait').hidden = true; $('venmo-none').hidden = false; }
  const pp = window.paypal;
  if (!pp || !pp.Buttons || !pp.FUNDING) { none(); return; }        // blocked, or offline
  let leaving = false;
  const button = pp.Buttons({
    fundingSource: pp.FUNDING.VENMO,
    style: { height: 48 },
    createOrder: () => { say(''); return box.dataset.order; },
    onApprove: () => { leaving = true; location.assign(box.dataset.done); },
    onCancel: () => say('You closed Venmo before paying, so nothing was charged. You can try again.'),
    onError: () => { if (!leaving) say('Something went wrong with Venmo. Please try again, or pay with PayPal instead.'); },
  });
  if (!button.isEligible()) { none(); return; }
  button.render('#venmo-button').then(() => { $('venmo-wait').hidden = true; }, none);
})();
