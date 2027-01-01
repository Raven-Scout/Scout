/* Scout home page: opening an item on the sample list marks the messages it came from.
   Without this script the list still opens and closes, and the quota item's messages stay marked. */
(function () {
  var demo = document.getElementById('morning-demo'); if (!demo) return;
  var items = demo.querySelectorAll('details'), msgs = demo.querySelectorAll('.inbox li');
  function mark() {
    var open = demo.querySelector('details[open]');
    var key = open && open.getAttribute('data-item');
    Array.prototype.forEach.call(msgs, function (m) { m.classList.toggle('on', !!key && m.getAttribute('data-for') === key); });
  }
  Array.prototype.forEach.call(items, function (it) {
    it.addEventListener('toggle', function () {
      /* Browsers without exclusive <details name> need the others closed by hand. */
      if (it.open) Array.prototype.forEach.call(items, function (o) { if (o !== it) o.open = false; });
      mark();
    });
  });
})();
