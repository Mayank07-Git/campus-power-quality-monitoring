// "Data delay: X min" (time since the newest reading), counted with the viewer's own clock every 5 s.
// The server only sends the time of the newest data (data-ts, ms), so the server's clock
// never affects this number.
(function () {
  function update() {
    document.querySelectorAll(".live-age[data-ts]").forEach(function (el) {
      var ts = Number(el.getAttribute("data-ts"));
      if (!ts) return;
      var min = (Date.now() - ts) / 60000;
      var behind = el.getAttribute("data-behind") || "";
      var txt = el.getAttribute("data-label") + ": " + min.toFixed(1) + " min" + (behind ? " " + behind : "");
      if (el.textContent !== txt) el.textContent = txt;   // unchanged text: no DOM change, no observer loop
    });
  }
  setInterval(update, 5000);
  new MutationObserver(update).observe(document.documentElement, {childList: true, subtree: true});
})();
