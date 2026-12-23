// The page behind the button in a cleanup email: what can go, and the two buttons that answer it. No mailcow sign-in;
// the signed token in the address works for this one clean-up only. Opening the page changes nothing, because mail
// programs and virus scanners open links too.
I18n.ready(function () {
  "use strict";
  var main = document.getElementById("main"), path = location.pathname.replace(/\/+$/, "") + "/api", off = {}, busy = false, error = "", tries = 0;
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; });
  }
  var num = I18n.num, bytes = I18n.bytes;
  function many(v) { return plural(v, "message"); }
  function call(body) {
    return fetch(path, body ? { method: "POST", credentials: "same-origin", body: JSON.stringify(body),
      headers: { Accept: "application/json", "Content-Type": "application/json", "X-Insights-Csrf": "1" } } : { credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; }); });
  }
  var HEAD = '<svg class="logo" viewBox="0 0 32 32" width="44" height="44" aria-hidden="true"><rect class="tile" width="32" height="32" rx="7"/><rect x="7" y="17" width="4" height="8" rx="1.5"/><rect x="14" y="11" width="4" height="14" rx="1.5"/><rect x="21" y="7" width="4" height="18" rx="1.5" opacity=".85"/></svg>';
  var LOG = '<div class="signin-links"><a class="btn" href="/insights/#view=clean&amp;tab=log">' + tr("Open Insights") + "</a></div>";
  function page(title, text, rest) { main.innerHTML = HEAD + "<h1>" + title + "</h1>" + (text ? "<p>" + text + "</p>" : "") + (rest || ""); }

  function draw(d) {
    if (d.state === "expired") {
      return page(tr("This clean-up is closed"), tr("A newer email took its place, or regular cleanup was changed. Nothing was moved from here."), LOG);
    }
    if (d.state === "declined") return page(tr("Nothing was moved"), tr("You get a new email next time something can go."), LOG);
    if (d.state === "approved") {
      var open = d.jobs.some(function (j) { return j.status === "waiting" || j.status === "working"; }) || (!d.jobs.length && tries < 30);
      var failed = d.jobs.some(function (j) { return j.status === "asks" || j.status === "failed" || j.status === "interrupted"; });
      page(open ? tr("Moving to Trash…") : failed ? tr("Not everything was moved") : tr("Done"),
        open ? tr("You can close this page; it carries on.") : tr("Changed your mind? Sign in to Insights and press Put back in the cleanup log. Emptying Trash frees the space."),
        '<ul class="review-list">' + d.jobs.map(function (j) {
          return "<li><span><b>" + esc(j.what) + "</b><small>" + esc(j.status === "working" ? (j.total ? tr("{n} of {all}", { n: num(j.done), all: num(j.total) }) : tr("Getting ready")) :
            j.status === "waiting" ? (j.next ? tr("Tries again by itself soon") : tr("Waiting")) : j.message) + "</small></span></li>";
        }).join("") + "</ul>" + (open ? "" : LOG));
      if (open) { tries++; setTimeout(load, 2000); }
      return;
    }
    var on = d.cats.filter(function (c) { return !off[c.id]; });
    var n = on.reduce(function (a, c) { return a + c.messages; }, 0), b = on.reduce(function (a, c) { return a + c.bytes; }, 0);
    var now = d.quota ? Math.round(100 * d.used / d.quota) : 0, after = d.quota ? Math.round(100 * Math.max(0, d.used - b) / d.quota) : 0;
    page(tr("Move old mail to Trash?"), tr("From {login}, as listed in the email.", { login: esc(d.login) }),
      '<ul class="review-list">' +
        d.cats.map(function (c) {
        return '<li><label><input type="checkbox" value="' + esc(c.id) + '"' + (off[c.id] ? "" : " checked") + (busy ? " disabled" : "") + "><span><b>" + esc(c.name) + "</b><small>" +
          many(c.messages) + ", " + bytes(c.bytes) + "</small></span></label></li>";
      }).join("") +
        '</ul><p class="review-note">' +
        (d.kept ? tr("Starred mail, mail you answered, the senders you chose to keep and everything newer stays.") :
          tr("Starred mail, mail you answered and everything newer stays.")) + " " + tr("You can put it back until Trash is emptied.") +
        (d.quota && on.length && now !== after ? " " + tr("Your mailbox goes from {now}% to about {after}% full once Trash is emptied.", { now: now, after: after }) : "") +
        "</p>" + (error ? '<div class="qresult bad" role="alert">' + esc(error) + "</div>" : "") +
        '<div class="signin-links"><button type="button" class="btn primary" data-yes="1"' + (on.length && !busy ? "" : " disabled") + ">" +
        (busy ? tr("Working…") : on.length ? tr("Move {messages} to Trash", { messages: many(n) }) : tr("Choose something to move")) +
        '</button> <button type="button" class="btn" data-no="1"' + (busy ? " disabled" : "") + ">" + tr("Not this time") +
        '</button></div><p class="review-note"><a href="/insights/#view=clean&amp;tab=auto">' + tr("See the messages or change the cleanup") +
        "</a> " + tr("(needs signing in)") + "</p>");
  }
  var last = null;
  function show(d) { last = d; draw(d); }
  function load() {
    call().then(show).catch(function (e) {
      if (last) { setTimeout(load, 5000); return; }
      page(tr("This link does not work"), esc(e.message), LOG);
    });
  }
  main.addEventListener("change", function (e) {
    if (e.target.type !== "checkbox") return;
    var id = e.target.value;
    off[id] = !e.target.checked; draw(last);
    main.querySelector('input[value="' + id + '"]').focus();
  });
  main.addEventListener("click", function (e) {
    var t = e.target.closest("button");
    if (!t || busy) return;
    var cats = t.hasAttribute("data-yes") ? last.cats.filter(function (c) { return !off[c.id]; }).map(function (c) { return c.id; }) : [];
    busy = true; error = ""; draw(last);
    call({ cats: cats }).then(function (d) { error = d.error || ""; return d; }, function (x) { error = x.message; return last; })
      .then(function (d) { busy = false; show(d); });
  });
  load();
});
