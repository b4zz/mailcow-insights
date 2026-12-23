// A quarantined message on a page of its own, for links in emails; see preview.js.
I18n.ready(function () {
  "use strict";
  var m = location.pathname.match(/^(.*)\/message\/([a-f0-9]{64})$/) || [];
  var base = m[1] || "/insights", linked = base !== "/insights";     // opened through an email link, without signing in
  var home = linked ? base + "/" : "/insights/#view=spam&tab=held";
  document.getElementById("backq").href = home;
  window.InsightsPreview(document.getElementById("main"), { base: base, qhash: m[2], back: { text: tr("Back to held mail"), href: home } });
});
