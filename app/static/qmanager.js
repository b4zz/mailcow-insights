// Quarantine manager: the quarantine queue of everything in the viewer's scope, with the message beside the
// list (preview.js); release, delete and learn as spam, one at a time or several at once. Used under Spam (signed in) and by the
// no-sign-in link in quarantine emails (ctx.base = /insights/q/<token>). Release and delete go through mailcow's own
// quick actions; nothing from a message is rendered as HTML.
(function () {
  "use strict";
  var BATCH = { release: 10, delete: 10, learn: 5 };
  var VERB;
  I18n.tables(function () {
  VERB = {
    release: { label: tr("Release"), confirm: tr("Release to inbox"), busy: tr("Releasing"), done: tr("{n} released"),
      one: tr("Release “{subject}”?"), many: tr("Release {messages}?"),
      text: tr("Delivers the message to the inbox and removes it from quarantine."), all: tr("Delivers them to the inbox and removes them from quarantine.") },
    learn: { label: tr("Learn as spam"), confirm: tr("Learn as spam"), busy: tr("Learning"), done: tr("{n} learned as spam and deleted"),
      one: tr("Learn “{subject}” as spam?"), many: tr("Learn {messages} as spam?"),
      text: tr("Teaches the spam filter that this is spam, so similar mail scores higher, and records its fingerprint so copies are recognised. Then it is deleted from quarantine (a copy already in Junk stays there)."), all: tr("Teaches the spam filter that these are spam, so similar mail scores higher. Then they are deleted from quarantine (copies already in Junk stay there).") },
    delete: { label: tr("Delete"), confirm: tr("Delete"), busy: tr("Deleting"), done: tr("{n} deleted"),
      one: tr("Delete “{subject}”?"), many: tr("Delete {messages}?"),
      text: tr("Removes it from quarantine for good. A copy already delivered to Junk stays there."), all: tr("Removes them from quarantine for good. Copies already delivered to Junk stay there.") }
  };
  });

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function when(t) {
    var d = new Date(t * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return tr("Today {time}", { time: d.toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit" }) });
    return d.toLocaleString(I18n.locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  function amount(v) { return I18n.upTo(v, 2); }

  // The orders to choose from: what to compare, and which way.
  var DANGER_RANK = { Low: 0, Medium: 1, High: 2 }, ORDER;
  I18n.tables(function () {
    ORDER = {
      newest: [tr("Newest first"), function (it) { return it.created; }, -1],
      oldest: [tr("Oldest first"), function (it) { return it.created; }, 1],
      high: [tr("Highest score first"), function (it) { return it.score; }, -1],
      low: [tr("Lowest score first"), function (it) { return it.score; }, 1],
      danger: [tr("Most dangerous first"), function (it) { return DANGER_RANK[it.danger] || 0; }, -1],
      status: [tr("Held before junk copies"), function (it) { return it.held ? 1 : 0; }, -1],
      subject: [tr("By subject"), function (it) { return (it.subject || "").toLowerCase(); }, 1],
      to: [tr("By mailbox"), function (it) { return it.to; }, 1]
    };
  });
  // Below this width the list and the message take turns.
  var wide = window.matchMedia("(min-width: 1001px)");

  var cur = null, gen = 0, wired = null;

  window.InsightsQuarantine = function (main, ctx) {
    var mine = ++gen, base = ctx.base || "/insights", PAGE = ctx.pageSize || 100;
    if (wired !== main) {
      // Once per page: events go to the instance that owns the current view.
      ["input", "change", "click"].forEach(function (type) {
        main.addEventListener(type, function (e) { if (cur && cur.gen === gen && cur[type]) cur[type](e); });
      });
      wired = main;
    }
    // In the Insights app other tabs render into the same element; a stale instance must not draw over them.
    if (!ctx.standalone) {
      window.addEventListener("hashchange", function stop() {
        if (gen === mine && location.hash.indexOf("view=spam&tab=held") < 0) gen++;
        window.removeEventListener("hashchange", stop);
      });
    }
    var st = { items: [], shown: PAGE, sel: {}, q: "", status: ctx.show === "look" ? "look" : "", danger: "all", order: "newest", open: "", reading: false, busy: false, pending: null, errors: {} };
    main.innerHTML = (ctx.head || "") + '<div class="loading">' + tr("Loading the quarantine…") + "</div>";

    function visible() {
      var q = st.q.toLowerCase();
      var out = st.items.filter(function (it) {
        if (st.status === "held" && !it.held) return false;
        if (st.status === "junk" && it.held) return false;
        if (st.status === "look" && !it.look) return false;
        if (st.danger !== "all" && it.danger !== st.danger) return false;
        return !q || (it.subject + " " + it.from + " " + it.to).toLowerCase().indexOf(q) >= 0;
      });
      var key = ORDER[st.order][1], sign = ORDER[st.order][2];
      return out.slice().sort(function (a, b) {
        var x = key(a), y = key(b);
        var c = typeof x === "string" ? x.localeCompare(y) : x - y;
        return sign * c || b.created - a.created;
      });
    }
    function selected() { return st.items.filter(function (it) { return st.sel[it.qhash]; }); }

    function count(status) {
      return st.items.filter(function (it) { return status === "all" || (status === "look" ? !!it.look : status === "held" ? it.held : !it.held); }).length;
    }
    function row(it, personal) {
      var tone = { High: "fail", Medium: "yes", Low: "" }[it.danger], err = st.errors[it.qhash], on = it.qhash === st.open;
      return '<li class="qitem' + (on ? " on" : "") + '"><label class="qcheck"><input type="checkbox" data-sel="' + it.qhash + '"' + (st.sel[it.qhash] ? " checked" : "") +
        ' aria-label="' + esc(tr("Select {subject}", { subject: it.subject || tr("(no subject)") })) + '"></label><button type="button" class="qopen" data-open="' + it.qhash + '"' + (on ? ' aria-current="true"' : "") + "><b>" + esc(it.subject || tr("(no subject)")) +
        "</b><span>" + esc(it.from) + "</span>" + (personal ? "" : "<span>" + esc(tr("to {to}", { to: it.to })) + "</span>") +
        (it.look ? '<span class="qlook">' + tr("<b>Worth a look.</b> {look}.", { look: esc(it.look) }) + "</span>" : "") +
        '<span class="qline"><span>' + esc(when(it.created)) + '</span><span class="pill ' + tone + '" title="' + esc(it.dangerWhy) + '">' + esc({ High: tr("High danger"), Medium: tr("Medium danger"), Low: tr("Low danger") }[it.danger] || it.danger) + "</span>" +
        (it.held ? "" : '<span class="pill">' + tr("Junk copy") + "</span>") + "<span>" + tr("Score {score}", { score: amount(it.score) }) + "</span></span>" +
        (err ? '<span class="qrow-error">' + esc(err) + "</span>" : "") + "</button></li>";
    }

    function render(data, keep) {
      if (mine !== gen) return;
      if (!st.status) st.status = count("look") ? "look" : "all";
      var vis = visible(), sel = selected(), page = vis.slice(0, st.shown), box = main.querySelector(".qpreview");
      var anyHeld = sel.some(function (it) { return it.held; });
      var allOn = page.length && page.every(function (it) { return st.sel[it.qhash]; });
      if (!vis.some(function (it) { return it.qhash === st.open; })) { st.open = wide.matches && vis.length ? vis[0].qhash : ""; st.reading = false; }
      var boxes = Object.keys(st.items.reduce(function (m, it) { m[it.to] = 1; return m; }, {})).length;
      var chips = [["look", tr("Worth a look")], ["all", tr("All")], ["held", tr("Held")], ["junk", tr("Junk copies")]].map(function (o) {
        return '<button type="button" class="chip-btn" data-status="' + o[0] + '" aria-pressed="' + (st.status === o[0]) + '">' + o[1] + " <span>" + count(o[0]) + "</span></button>";
      }).join("");
      var html = (ctx.head || "") +
        (data.expires ? '<p class="qlinknote">' +
        tr("Opened from your email, so no sign-in is needed. The link works until {date}.", { date: esc(I18n.date(data.expires, { dateStyle: "long" })) }) +
        "</p>" : "") + '<div class="card flush qcard' + (st.reading ? " reading" : "") + '"><div class="chips"><div class="chip-row" role="group" aria-label="' + tr("Status") + '">' + chips +
        '</div><select class="qdanger-sel" aria-label="' + tr("Danger") + '">' +
        [["all", tr("Any danger")], ["High", tr("High danger")], ["Medium", tr("Medium danger")], ["Low", tr("Low danger")]].map(function (o) {
          return '<option value="' + o[0] + '"' + (st.danger === o[0] ? " selected" : "") + ">" + o[1] + "</option>";
        }).join("") + '</select><select class="qorder" aria-label="' + tr("Order") + '">' + Object.keys(ORDER).filter(function (k) { return k !== "to" || !data.personal; }).map(function (k) {
          return '<option value="' + k + '"' + (st.order === k ? " selected" : "") + ">" + ORDER[k][0] + "</option>";
        }).join("") + '</select><input type="search" class="look qsearch" placeholder="' +
        (data.personal ? tr("Search subject, sender") : tr("Search subject, sender or mailbox")) + '" value="' + esc(st.q) + '" aria-label="' + tr("Search") + '"></div>';
      var bar = '<div class="qbar' + (sel.length || st.pending || st.flash ? " active" : "") + '" role="status">' +
        (sel.length ? '<span class="qsel">' + tr("{sel} selected", { sel: sel.length }) + "</span>" +
          (anyHeld ? '<button type="button" class="btn small primary" data-bulk="release">' + tr("Release") + "</button>" : "") +
          '<button type="button" class="btn small danger" data-bulk="learn">' + tr("Learn as spam") +
          '</button><button type="button" class="btn small" data-bulk="delete">' + tr("Delete") +
          '</button><button type="button" class="linkbtn" data-clear="1">' + tr("Clear selection") + "</button>" : "") +
        (st.pending ? confirmBox() : "") + (st.flash ? '<div class="qresult ' + (st.failed ? "bad" : "good") + '">' + esc(st.flash) + "</div>" : "") + "</div>";
      if (!vis.length) {
        var other = st.items.length;
        html += bar + '<div class="empty"><b>' + (!other ? tr("Nothing is held") : st.status === "look" && !st.q && st.danger === "all" ? tr("Nothing here looks genuine") : tr("No messages match.")) + "</b><p>" +
          (!other ? tr("New messages show up here within a minute.") : st.status === "look" && !st.q && st.danger === "all" ? tr("The others are most likely spam. They go away by themselves after about 30 days.") : "") + "</p></div>";
      } else {
        html += '<div class="qpane"><div class="qlist">' + bar + '<div class="qall-row"><label class="qcheck"><input type="checkbox" class="qall"' + (allOn ? " checked" : "") + "><span>" + tr("Select all shown") + '</span></label><span class="qcount">' +
          (vis.length === st.items.length ? plural(vis.length, "message") : tr("{n} of {all}", { n: vis.length, all: st.items.length })) + (data.personal ? "" : ", " + plural(boxes, "mailbox", "mailboxes")) + "</span></div><ul>" +
          page.map(function (it) { return row(it, data.personal); }).join("") + "</ul>" + (vis.length > st.shown ? '<button type="button" class="more">' +
          tr("Show {shown} more", { shown: Math.min(PAGE, vis.length - st.shown) }) + "</button>" : "") +
          '</div><div class="qside"><button type="button" class="linkbtn qback" data-back>‹ ' + tr("Back to the list") + '</button><div class="qpreview"></div></div></div>';
      }
      html += '</div><p class="section-note qfoot">' +
        tr("Taken from {site}'s quarantine once a minute. Worth a look is mail from a sender you know, from a verified domain, or just over the limit: preview it before you release it. Danger is High for viruses, phishing and dangerous attachments, and Medium above the mailbox's held level. The score bar marks each mailbox's own Junk and held levels.", { site: esc(data.site) }) +
        "</p>";
      var q = main.querySelector(".qsearch"), caret = q && document.activeElement === q ? q.selectionStart : null, list = main.querySelector(".qlist"), at = list ? list.scrollTop : 0;
      main.innerHTML = html;
      list = main.querySelector(".qlist");
      if (list) list.scrollTop = at;
      if (caret != null) { q = main.querySelector(".qsearch"); q.focus(); q.setSelectionRange(caret, caret); }
      // The message beside the list stays as it is unless another one is open.
      var now = main.querySelector(".qpreview");
      if (now && box && box.hash === st.open && !keep) now.replaceWith(box);
      else if (now) preview(now);
    }
    function preview(el) {
      el.hash = st.open;
      if (!st.open) return;
      window.InsightsPreview(el, { base: base, qhash: st.open, title: "h2", done: function (text) {
        // Released, learned or deleted: on to the next one in the list.
        var vis = visible().map(function (it) { return it.qhash; }), i = vis.indexOf(el.hash), h = el.hash;
        st.items = st.items.filter(function (it) { return it.qhash !== h; });
        delete st.sel[h];
        if (st.open === h) { st.open = wide.matches ? vis[i + 1] || vis[i - 1] || "" : ""; st.reading = false; }
        st.flash = text; st.failed = 0;
        render(st.data);
        if (ctx.changed) ctx.changed();
      } });
    }

    function confirmBox() {
      var p = st.pending, v = VERB[p.action], n = p.items.length;
      var skip = p.action === "release" ? p.items.filter(function (it) { return !it.held; }).length : 0;
      return '<div class="qconfirm">' +
        "<p><b>" + esc(n === 1 ? tr(v.one, { subject: p.items[0].subject || tr("(no subject)") }) : tr(v.many, { messages: plural(n, "message") })) + "</b> " +
        esc(n === 1 ? v.text : v.all) + (skip ? " " +
          plural(skip, "junk copy is skipped: it was already delivered.", "junk copies are skipped: they were already delivered.") : "") + "</p>" +
        (p.progress ? '<div class="qresult">' + esc(p.progress) + "</div>" :
          '<button type="button" class="btn small ' + (p.action === "release" ? "primary" : "danger") + '" data-go="1">' + esc(v.confirm) +
            '</button><button type="button" class="btn small" data-cancel="1">' + tr("Cancel") + "</button>") + "</div>";
    }

    function ask(action, items) {
      st.flash = null;
      st.pending = { action: action, items: items };
      render(st.data);
      var go = main.querySelector("[data-go]");
      if (go) { go.scrollIntoView({ block: "nearest" }); go.focus(); }
    }

    function post(action, hashes) {
      return fetch(base + "/api/quarantine/action", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Insights-Csrf": "1" },
        body: JSON.stringify({ action: action, qhashes: hashes })
      }).then(function (r) {
        return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; });
      });
    }

    function run() {
      var p = st.pending, todo = p.items.filter(function (it) { return p.action !== "release" || it.held; });
      var hashes = todo.map(function (it) { return it.qhash; }), done = 0, failed = 0, size = BATCH[p.action];
      st.busy = true;
      function next() {
        if (!hashes.length) {
          st.busy = false; st.pending = null;
          st.failed = failed;
          st.flash = tr(VERB[p.action].done, { n: done }) + (failed ? ", " + tr("{n} failed (marked in the list)", { n: failed }) : "") + ".";
          render(st.data);
          if (ctx.changed) ctx.changed();
          return;
        }
        var chunk = hashes.splice(0, size);
        p.progress = tr("{busy}… {done} of {all}", { busy: VERB[p.action].busy, done: done + failed, all: todo.length });
        render(st.data);
        post(p.action, chunk).then(function (r) {
          Object.keys(r.results).forEach(function (h) {
            var res = r.results[h];
            if (res.ok || res.gone) {
              done += res.ok ? 1 : 0; failed += res.ok ? 0 : 1;
              st.items = st.items.filter(function (it) { return it.qhash !== h; });
              delete st.sel[h]; delete st.errors[h];
            } else { failed++; st.errors[h] = res.error; }
          });
        }).catch(function (e) {
          chunk.forEach(function (h) { st.errors[h] = e.message; }); failed += chunk.length;
        }).then(next);
      }
      next();
    }

    cur = { gen: mine };
    cur.input = function (e) {
      if (e.target.classList.contains("qsearch")) { st.q = e.target.value; st.shown = PAGE; render(st.data); }
    };
    cur.change = function (e) {
      var t = e.target;
      if (st.busy) return;
      if (t.classList.contains("qdanger-sel")) { st.danger = t.value; st.shown = PAGE; render(st.data); main.querySelector(".qdanger-sel").focus(); }
      else if (t.classList.contains("qorder")) { st.order = t.value; render(st.data); main.querySelector(".qorder").focus(); }
      else if (t.classList.contains("qall")) {
        visible().slice(0, st.shown).forEach(function (it) { if (t.checked) st.sel[it.qhash] = true; else delete st.sel[it.qhash]; });
        st.pending = null; st.flash = null; render(st.data);
      } else if (t.hasAttribute("data-sel")) {
        if (t.checked) st.sel[t.getAttribute("data-sel")] = true; else delete st.sel[t.getAttribute("data-sel")];
        st.pending = null; st.flash = null; render(st.data);
      }
    };
    cur.click = function (e) {
      var b = e.target.closest("button");
      if (!b || st.busy) return;
      if (b.hasAttribute("data-status")) { st.status = b.getAttribute("data-status"); st.shown = PAGE; st.flash = null; render(st.data); main.querySelector('[data-status="' + st.status + '"]').focus(); }
      else if (b.classList.contains("more")) { st.shown += PAGE; render(st.data); }
      else if (b.hasAttribute("data-clear")) { st.sel = {}; st.pending = null; render(st.data); }
      else if (b.hasAttribute("data-bulk")) ask(b.getAttribute("data-bulk"), selected());
      else if (b.hasAttribute("data-open")) {
        st.open = b.getAttribute("data-open"); st.reading = true; st.flash = null; render(st.data);
        var to = main.querySelector(wide.matches ? '[data-open="' + st.open + '"]' : "[data-back]");
        if (to) to.focus({ preventScroll: wide.matches });
        if (!wide.matches) main.querySelector(".qcard").scrollIntoView();
      }
      else if (b.hasAttribute("data-back")) {
        st.reading = false; render(st.data);
        var was = main.querySelector('[data-open="' + st.open + '"]');
        if (was) { was.scrollIntoView({ block: "center" }); was.focus({ preventScroll: true }); }
      }
      else if (b.hasAttribute("data-cancel")) { st.pending = null; render(st.data); }
      else if (b.hasAttribute("data-go")) run();
    };

    function get() { return ctx.api(base + "/api/quarantine" + (ctx.domain ? "?domain=" + encodeURIComponent(ctx.domain) : "")); }
    // The same page in another language: fetched first, then shown all at once. Choices and filters stay.
    cur.speak = function () {
      return get().then(function (data) {
        return function () { st.data = data; st.items = data.items; st.flash = null; st.errors = {}; render(data, true); };
      });
    };
    get().then(function (data) {
      st.data = data; st.items = data.items;
      if (ctx.onData) ctx.onData(data);
      render(data);
    }).catch(function (e) {
      if (mine !== gen) return;
      main.innerHTML = (ctx.head || "") + '<div class="error">' + esc(e.message) + "</div>";
    });
  };
  window.InsightsQuarantine.speak = function () { return cur.speak(); };
})();
