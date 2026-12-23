// A quarantined message as plain text, with its score against the mailbox's spam levels, and the actions mailcow offers:
// release, learn as spam and delete, delete. Used beside the list of held mail and on a message's own page.
// Nothing from the message is ever rendered as HTML.
(function () {
  "use strict";
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function add(parent) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) parent.appendChild(arguments[i]);
    return parent;
  }
  function kid(parent, child) { parent.appendChild(child); return child; }
  function fmtTime(t) { return I18n.date(t, { dateStyle: "medium", timeStyle: "short" }); }
  var fmtSize = I18n.bytes;
  function amount(v) { return I18n.upTo(v, 2); }

  // Heat bar: green below the Junk level, amber to the held level, red above; ticks at both levels.
  function heat(score, low, high) {
    var top = Math.max(20, high * 1.4, low + 6), pos = function (v) { return Math.max(0, Math.min(100, v / top * 100)) + "%"; };
    var wrap = el("div", "qheat");
    var bar = add(el("div", "qheat-bar"),
      el("span", "qheat-band ok"), el("span", "qheat-band junk"), el("span", "qheat-band held"));
    bar.children[0].style.width = pos(low);
    bar.children[1].style.left = pos(low); bar.children[1].style.width = (Math.min(high, top) - low) / top * 100 + "%";
    bar.children[2].style.left = pos(high); bar.children[2].style.right = "0";
    [low, high].forEach(function (v) { var t = kid(bar, el("i", "qheat-tick")); t.style.left = pos(v); });
    var mark = kid(bar, el("b", "qheat-mark"));
    mark.style.left = pos(Math.max(0, score));
    mark.title = tr("Score {score}", { score: amount(score) });
    var labels = el("div", "qheat-labels");
    var l1 = kid(labels, el("span", null, tr("Junk {score}", { score: amount(low) }))), l2 = kid(labels, el("span", null, tr("Held {score}", { score: amount(high) })));
    l1.style.left = pos(low); l2.style.left = pos(high);
    return add(wrap, bar, labels);
  }

  // Draws the message d into main. o: base (the address its actions go to), qhash, title ("h1" or "h2"),
  // back ({text, href}, optional), done(message) after it was released, learned or deleted.
  function render(main, d, o) {
    main.innerHTML = "";
    var p = d.preview || {};
    var low = d.levels[0], high = d.levels[1];
    var tone = { High: "critical", Medium: "warning", Low: "" }[d.danger];

    var head = el("div", "card qhead");
    var left = kid(head, el("div", "qhead-main"));
    add(left, el("div", "qkicker", d.held ? tr("Held in quarantine") : tr("Junk copy in quarantine")),
      el(o.title || "h1", "qsubject", d.subject || tr("(no subject)")));
    var meta = kid(left, el("dl", "qmeta"));
    [[tr("From"), d.from], [tr("To"), d.to], [tr("Received"), fmtTime(d.created)]].forEach(function (r) {
      add(meta, el("dt", null, r[0]), el("dd", null, r[1]));
    });
    var right = kid(head, el("div", "qscore"));
    add(right, add(el("div", "qdanger"), document.createTextNode(tr("Danger") + " "), el("span", "pill " + ({ critical: "fail", warning: "yes" }[tone] || ""), tr(d.danger))),
      el("div", "qscore-num", amount(d.score)), heat(d.score, low, high),
      el("div", "qscore-note", d.dangerWhy + ". " +
        tr("For {to}: below {junk} goes to the inbox, from {junk} to Junk, from {held} it is held.", { to: d.to, junk: amount(low), held: amount(high) })));

    var warn = d.danger === "High" ? add(el("div", "card qwarn"),
      el("b", null, tr("Be careful with this message.") + " "),
      document.createTextNode(tr("Do not open its links or attachments unless you are sure it is genuine."))) : null;

    // Same actions as the quarantine manager, through mailcow's own quick release / delete.
    var VERBS = {
      release: [tr("Release to inbox"), "btn primary", tr("Delivers the message to the inbox and removes it from quarantine."), tr("Releasing…")],
      learn: [tr("Learn as spam"), "btn danger", tr("Teaches the spam filter that this message is spam, so similar mail scores higher, and records its fingerprint so copies are recognised.") + " " +
        (d.held ? tr("Then it is deleted from quarantine.") : tr("Then it is deleted from quarantine; the copy in Junk stays.")), tr("Learning… this can take a few seconds.")],
      delete: [tr("Delete"), "btn", d.held ? tr("Removes the message from quarantine for good.") : tr("Removes the message from quarantine for good; the copy in Junk stays."), tr("Deleting…")]
    };
    var acts = el("div", "qactions"), confirm = el("div", "qconfirm"), chosen = null;
    confirm.hidden = true;
    var ctext = kid(confirm, el("p"));
    var yes = kid(confirm, el("button", "btn")); yes.type = "button";
    var no = kid(confirm, el("button", "btn", tr("Cancel"))); no.type = "button";
    var result = kid(confirm, el("div", "qresult"));
    function choose(action) {
      chosen = action;
      ctext.textContent = VERBS[action][2];
      yes.textContent = VERBS[action][0]; yes.className = VERBS[action][1];
      result.textContent = ""; confirm.hidden = false; yes.focus();
    }
    (d.held ? ["release", "learn", "delete"] : ["learn", "delete"]).forEach(function (action) {
      var b = kid(acts, el("button", VERBS[action][1], VERBS[action][0])); b.type = "button";
      b.addEventListener("click", function () { choose(action); });
    });
    if (o.back) kid(acts, el("a", "btn", o.back.text)).href = o.back.href;
    no.addEventListener("click", function () { confirm.hidden = true; });
    yes.addEventListener("click", function () {
      yes.disabled = no.disabled = true;
      result.className = "qresult"; result.textContent = VERBS[chosen][3];
      fetch(o.base + "/api/quarantine/action", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Insights-Csrf": "1" },
        body: JSON.stringify({ action: chosen, qhashes: [o.qhash] })
      }).then(function (r) { return r.json(); }).then(function (r) {
        var res = (r.results || {})[o.qhash] || { ok: false, error: r.error };
        if (!res.ok) throw new Error(res.error || tr("Something went wrong."));
        result.className = "qresult good"; result.textContent = res.message;
        Array.prototype.forEach.call(acts.querySelectorAll("button"), function (b) { b.remove(); });
        no.remove(); yes.remove(); ctext.remove();
        if (o.done) o.done(res.message);
      }).catch(function (e) {
        result.className = "qresult bad"; result.textContent = e.message;
        yes.disabled = no.disabled = false;
      });
    });
    add(main, head, warn, add(el("div", "card"), acts, confirm));

    var body = kid(main, el("div", "card"));
    add(body, el("h3", null, tr("Message")));
    if (!p.ok) {
      add(body, el("div", "error", p.error || tr("The message could not be read.")));
    } else {
      add(body, el("p", "note", (p.source === "html" ? tr("Shown as plain text, converted from HTML; link addresses are in [brackets].") : tr("Shown as plain text.")) + " " +
        tr("Nothing in it is loaded or run. {size} in all.", { size: fmtSize(p.size) })));
      var hd = kid(body, el("dl", "qmeta qheaders"));
      (p.headers || []).forEach(function (h) { add(hd, el("dt", null, h[0]), el("dd", null, h[1])); });
      add(body, el("pre", "qtext", p.text || tr("(no text)")));
      if (p.truncated) add(body, el("p", "note", tr("Only the first part of the text is shown.")));
      if ((p.attachments || []).length) {
        add(body, el("h3", "gap", tr("Attachments")));
        var ul = kid(body, el("ul", "qatt"));
        p.attachments.forEach(function (a) {
          add(ul, add(el("li"), el("span", null, a.name), el("small", null, a.type + " · " + fmtSize(a.size))));
        });
        add(body, el("p", "note", tr("Attachments cannot be opened here. Release the message if you need them.")));
      }
    }

    if ((d.symbols || []).length) {
      var why = kid(main, el("div", "card"));
      add(why, el("h3", null, tr("Why it was quarantined")),
        el("p", "note", tr("The spam filter's findings, strongest first. Positive points count towards spam.")));
      var list = kid(why, el("div", "qsyms"));
      d.symbols.forEach(function (s) {
        add(list, add(el("div", "qsym"), add(el("span"), el("b", null, s.label || s.name), s.label ? el("small", null, s.name) : null),
          el("span", "qsym-score " + (s.score > 0 ? "pos" : "neg"), (s.score > 0 ? "+" : "") + amount(s.score))));
      });
    }
  }

  window.InsightsPreview = function (main, o) {
    main.innerHTML = '<div class="loading">' + tr("Loading the message…") + "</div>";
    var asked = main.asked = {};        // a newer request for the same place wins
    return fetch(o.base + "/api/message/" + o.qhash, { credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.error || tr("Not found.")); return d; }); })
      .then(function (d) { if (main.asked === asked) render(main, d, o); })
      .catch(function (e) {
        if (main.asked !== asked) return;
        main.innerHTML = "";
        add(main, add(el("div", "card"), el("div", "error", e.message)));
      });
  };
})();
