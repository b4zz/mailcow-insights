// The button above an email that was opened in another language: from now on all emails come in that language.
(function () {
  "use strict";
  var b = document.getElementById("always"), bad = document.getElementById("error");
  if (!b) return;
  b.addEventListener("click", function () {
    b.disabled = true;
    bad.hidden = true;
    fetch(location.pathname, { method: "POST", credentials: "same-origin", body: JSON.stringify({ lang: b.getAttribute("data-lang") }),
      headers: { Accept: "application/json", "Content-Type": "application/json", "X-Insights-Csrf": "1" } }).then(function (r) {
      if (!r.ok) throw new Error();
      document.getElementById("offer").hidden = true;
      document.getElementById("done").hidden = false;
    }).catch(function () { b.disabled = false; bad.hidden = false; });
  });
})();
