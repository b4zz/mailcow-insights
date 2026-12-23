// The quarantine manager opened from the button in a quarantine email: no mailcow sign-in, the signed token in
// the address is the key (like mailcow's own release/delete links). Only the quarantine is reachable this way.
I18n.ready(function () {
  "use strict";
  var base = location.pathname.replace(/\/+$/, "");
  function api(path) {
    return fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; });
    });
  }
  var head = '<header class="page-head"><h1>' + tr("Quarantine") + "</h1><p>" +
    tr("Messages the spam filter kept out of the inbox. Preview a message safely as plain text, release genuine mail, delete it, or learn it as spam so similar mail is caught next time.") +
    "</p></header>";
  window.InsightsQuarantine(document.getElementById("main"), {
    head: head, base: base, api: api, standalone: true,
    onData: function (d) {
      var who = document.getElementById("who");
      who.textContent = "";
      var b = document.createElement("b");
      b.textContent = d.login;
      who.appendChild(b);
      if (d.role !== "user") who.appendChild(document.createTextNode(" · " + (d.role === "admin" ? tr("Administrator") : tr("Domain admin"))));
    }
  });
});
