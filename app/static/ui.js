// What the pages share: icons, the panel that opens at the side, and the short messages at the bottom.
(function () {
  "use strict";
  var PATHS = {
    tag: "M4 4h8l8.5 8.5-8 8L4 12zM8 8h.01",
    bad: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9 9l6 6M15 9l-6 6",
    home: "M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z",
    mail: "M3 6h18v13H3zM3 7l9 7 9-7",
    shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
    users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.5c2.2.8 3.5 2.7 3.5 5.5",
    globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
    key: "M8 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 12h9M18 12v4",
    server: "M4 4h16v7H4zM4 13h16v7H4zM8 7.5h.01M8 16.5h.01",
    gear: "M4 7h9M17 7h3M4 17h3M11 17h9M15 9.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 0 0 0 4.4zM9 19.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 0 0 0 4.4z",
    clean: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
    bell: "M6 17V11a6 6 0 0 1 12 0v6l1.5 2h-15zM10 21h4",
    search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM16 16l5 5",
    more: "M5 12h.01M12 12h.01M19 12h.01",
    check: "M5 12.5l4.5 4.5L19 7.5",
    alert: "M12 8v5M12 16.5h.01M12 3.5l9.5 16.5h-19z",
    eye: "M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
    x: "M6 6l12 12M18 6L6 18",
    lang: "M4 6h9M8.5 4v2M11 6c-.5 4-3.5 7-7 8M6 9c1 2.5 3.5 4.5 6 5M12.5 20l4-10 4 10M14 17h5",
    moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z",
    back: "M10 6l-6 6 6 6M4 12h16",
    full: "M4 5h16v5H4zM4 14h16v5H4zM8 16.5h.01"
  };
  var UI = window.UI = {}, noteTimer = null, closing = null;

  UI.icon = function (name) { return '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="' + PATHS[name] + '"/></svg>'; };
  UI.esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  // A state in words, with its mark: kind is good, warning or critical.
  UI.state = function (text, kind) {
    return '<span class="st ' + kind + '">' + UI.icon(kind === "good" ? "check" : kind === "critical" ? "bad" : "alert") + UI.esc(text) + "</span>";
  };

  // The panel at the side. html is its content below the title; closed() runs when it goes away. Returns the content's element.
  UI.side = function (title, html, closed) {
    var d = document.getElementById("side");
    if (closing) { closing(); closing = null; }
    d.innerHTML = '<div class="side-in"><header><h2 id="side-title">' + UI.esc(title) + '</h2><button type="button" class="x-btn" data-close aria-label="' +
      tr("Close") + '">' + UI.icon("x") + '</button></header><div class="side-body">' + html + "</div></div>";
    closing = closed || null;
    if (!d.open) d.showModal();
    d.scrollTop = 0;
    return d.querySelector(".side-body");
  };
  UI.closeSide = function () { var d = document.getElementById("side"); if (d.open) d.close(); };
  UI.sideOpen = function () { return document.getElementById("side").open; };

  // A short message at the bottom of the page.
  UI.note = function (text, bad) {
    var el = document.getElementById("note");
    el.textContent = text;
    el.className = "lang-note" + (bad ? " bad" : "");
    el.hidden = false;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(function () { el.hidden = true; }, 6000);
  };

  Array.prototype.forEach.call(document.querySelectorAll("dialog"), function (d) {
    // A click beside the panel closes it, as Escape does.
    d.addEventListener("click", function (e) { if (e.target === d || e.target.closest("[data-close]")) d.close(); });
    d.addEventListener("close", function () { if (d.id === "side" && closing) { closing(); closing = null; } });
  });
})();
