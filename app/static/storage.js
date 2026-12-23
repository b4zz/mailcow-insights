// Clean up (mailbox users), in four tabs: suggestions to make room, one place to browse all mail, regular cleanup and the
// log. Folders, categories and years are three ways to narrow the same mail; whatever is chosen shows in one list, as
// senders or as the largest messages. The overview comes from mailcow-insights-mailbox (every 30 minutes); questions and
// clean-up requests go to mailcow-insights-mactions. Everything but "Empty" moves mail to Trash. Nothing from a message
// is rendered as HTML.
(function () {
  "use strict";

  var CATS, CAT, KINDS, PURPOSE, DEFAULT_FOR, OTHER, YEAR_PARTS, AGES, AGE, MODES, RC_TEXT, WHY, STATUS;
  I18n.tables(function () {
    CATS = [
      { id: "primary", name: tr("Primary"), c: "k-s1", text: tr("Mail from people and everything that does not fit elsewhere.") },
      { id: "transactions", name: tr("Transactions"), c: "k-s3", text: tr("Orders, receipts, invoices, bookings and deliveries.") },
      { id: "updates", name: tr("Updates"), c: "k-s4", text: tr("Notifications, alerts, security notices, mailing lists and news newsletters.") },
      { id: "promotions", name: tr("Promotions"), c: "k-s2", text: tr("Offers and marketing from shops and services.") },
      { id: "social", name: tr("Social"), c: "k-s5", text: tr("Notifications from social networks.") }
    ];
    CAT = {};
    CATS.forEach(function (c) { CAT[c.id] = c; });
    KINDS = [
      { id: "inbox", name: tr("Inbox"), c: "k-s1" }, { id: "archive", name: tr("Archive"), c: "k-s3" }, { id: "other", name: tr("Other folders"), c: "k-s7" },
      { id: "sent", name: tr("Sent"), c: "k-s4" }, { id: "drafts", name: tr("Drafts"), c: "k-s5" },
      { id: "trash", name: tr("Trash"), c: "k-s8" }, { id: "junk", name: tr("Junk"), c: "k-s2" }
    ];
    // What a folder is for, shown under its name.
    PURPOSE = {
      inbox: tr("New mail arrives here."),
      sent: tr("Copies of the mail you send."),
      drafts: tr("Messages you started but have not sent."),
      trash: tr("Deleted mail. It counts against your quota until you empty it."),
      junk: tr("Mail the spam filter marked as spam. Moving mail in or out teaches the filter."),
      archive: tr("Mail you kept but moved out of the inbox.")
    };
    DEFAULT_FOR = { Sent: tr("sent mail"), Drafts: tr("drafts"), Trash: tr("deleted mail"), Junk: tr("junk mail"), Archive: tr("archived mail") };
    OTHER = { notes: tr("Notes from an iPhone, iPad or Mac that are kept in this mailbox."), outbox: tr("Mail an app is waiting to send."),
      udbakke: tr("Mail an app is waiting to send."), templates: tr("Message templates from Thunderbird.") };
    YEAR_PARTS = CATS.concat([{ id: "sent", name: tr("Sent and drafts"), c: "k-muted" }]);
    AGES = [{ d: 30, t: tr("1 month") }, { d: 90, t: tr("3 months") }, { d: 180, t: tr("6 months") }, { d: 365, t: tr("1 year") },
      { d: 730, t: tr("2 years") }, { d: 1095, t: tr("3 years") }, { d: 1825, t: tr("5 years") }];
    AGE = {};
    AGES.forEach(function (a) { AGE[a.d] = a.t; });
    MODES = [["off", tr("Off"), tr("You clean up yourself.")], ["ask", tr("Ask me first"), tr("An email shows what can go. You press the button.")],
      ["auto", tr("Automatic"), tr("It just happens. An email says what was done.")]];
    RC_TEXT = { promotions: "", social: "", updates: tr("Can include notices you may want to keep.") };
    WHY = { answered: tr("You starred or answered mail from them"), receipts: tr("Also sends you orders or receipts") };
    STATUS = { asks: ["warning", tr("Waits for you")], waiting: ["", tr("Waiting")], working: ["advice", tr("Working")], done: ["good", tr("Done")], failed: ["critical", tr("Failed")],
      interrupted: ["warning", tr("Interrupted")], cancelled: ["", tr("Cancelled")] };
  });
  // Mail apps known for their own folder names; only a hint.
  var MADE_BY = { "deleted messages": "Apple Mail", "sent messages": "Apple Mail", "deleted items": "Outlook", "sent items": "Outlook",
    "junk e-mail": "Outlook", "junk email": "Outlook", "slettet post": "Outlook", "sendt post": "Outlook", "uønsket mail": "Outlook", "kladder": "Outlook" };
  function purpose(f) {
    var top = f.name.split("/")[0], low = f.name.toLowerCase();
    if (f.name === "INBOX" || DEFAULT_FOR[f.name]) return PURPOSE[f.kind] || "";
    if (top === "Shared" && f.name !== top) return tr("Shared with you from another mailbox.");
    if (f.name === top) return OTHER[low] || "";
    return { trash: tr("A folder inside {top}, so it counts as deleted mail.", { top: top }), junk: tr("A folder inside {top}, so it counts as junk mail.", { top: top }),
      archive: tr("Part of your archive.") }[f.kind] || "";
  }

  var ROWS = 10, LOG_ROWS = 5;
  var OTHER_CATS = ["promotions", "social", "updates"];     // mail that is rarely missed

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  var bytes = I18n.bytes, num = I18n.num;
  function day(t) {
    return t ? new Date(t * 1000).toLocaleDateString(I18n.locale, { day: "numeric", month: "short", year: "numeric" }) : "–";
  }
  function ago(t, now) {
    var d = Math.floor((now - t) / 86400);
    if (d < 1) return tr("today");
    if (d < 2) return tr("yesterday");
    if (d < 60) return tr("{n} days ago", { n: d });
    if (d < 730) return tr("{n} months ago", { n: Math.round(d / 30) });
    return tr("{n} years ago", { n: Math.round(d / 365) });
  }
  function ago2(t, now) {       // finer than ago(), for the overview itself
    var m = Math.round((now - t) / 60);
    return m < 2 ? tr("just now") : m < 90 ? tr("{n} min ago", { n: m }) : m < 1440 ? tr("{n} h ago", { n: Math.round(m / 60) }) : ago(t, now);
  }
  function pct(a, b) { return b ? Math.round(100 * a / b) : 0; }
  // The age the quick ways suggest, remembered in this browser.
  function savedAge() {
    try { var v = Number(localStorage.getItem("insights-cleanup-age")); return AGE[v] ? v : 365; } catch (e) { return 365; }
  }
  function saveAge(v) { try { localStorage.setItem("insights-cleanup-age", v); } catch (e) { /* private window: not remembered */ } }
  function rarelyOpened(x) { return x.newsletter && x.messages >= 10 && x.unread / x.messages >= 0.8 && x.last90 > 0; }
  function safeLink(u) { return /^(https?:|mailto:)/i.test(u || "") ? u : ""; }

  var cur = null, gen = 0, wired = null;

  // ctx: head() (title and tabs), tab, link(page) and the usual ways to ask the server. The tabs share what was fetched and
  // chosen: with ctx.again another tab only shows another part of it.
  window.InsightsStorage = function (main, ctx) {
    if (ctx.again && cur && cur.gen === gen && cur.main === main) return cur.go(ctx);
    var mine = ++gen;
    if (wired !== main) {
      ["click", "change", "input", "toggle"].forEach(function (type) {
        main.addEventListener(type, function (e) { if (cur && cur.gen === gen && cur[type]) cur[type](e); }, type === "toggle");
      });
      wired = main;
    }
    window.addEventListener("hashchange", function stop() {
      if (gen === mine && location.hash.indexOf("view=clean") < 0) gen++;
      if (gen !== mine) window.removeEventListener("hashchange", stop);
    });
    var st = { data: null, busy: false, pending: null, result: {}, sel: {}, largeShown: ROWS, sendersShown: ROWS,
               split: "folder", fold: false, folds: {}, view: "senders", f: nothing(), all: false, sort: "messages", show: "all", find: "",
               rc: null, rcPick: false, rcFind: "", rcTab: "check", rcSort: "messages", rcRows: ROWS, rcLists: {}, rcCount: {}, rcTries: 0, got: {}, seen: null, error: "", travel: 0, age: savedAge(), old: null, logShown: LOG_ROWS, following: false };
    main.innerHTML = ctx.head() + '<div class="loading">' + tr("Loading your mailbox…") + "</div>";

    function load() {
      return ctx.api("/insights/api/storage").then(function (d) {
        if (gen !== mine) return;
        st.data = d;
        if (d.summary) { if (ctx.want) arrive(ctx.want); else lookUp(); }
        draw();
        if (ctx.want && d.summary) land(ctx.want);
        ctx.want = null;
        follow();
      }).catch(function (e) {
        if (gen === mine) main.innerHTML = ctx.head() + '<div class="error">' + esc(e.message) + "</div>";
      });
    }

    // ------------------------------------------------------------ pieces
    function stack(parts, total, label) {
      // One horizontal bar split into parts; widths and colours are set by paint() (inline styles are blocked).
      return '<div class="sbar" role="img" aria-label="' + esc(label) + '">' + parts.filter(function (p) { return p.v > 0; }).map(function (p) {
        return '<span class="' + p.c + '" data-w="' + (100 * p.v / (total || 1)).toFixed(2) + '" title="' + esc(p.name + ": " + bytes(p.v)) + '"></span>';
      }).join("") + "</div>";
    }
    function legend(parts) {
      return '<div class="legend">' + parts.filter(function (p) { return p.v > 0; }).map(function (p) {
        return '<span><i class="' + p.c + '"></i>' + esc(p.name) + " <b>" + bytes(p.v) + "</b></span>";
      }).join("") + "</div>";
    }
    function result(key) {
      var r = st.result[key];
      return r ? '<div class="qresult ' + (r.ok ? "good" : "bad") + '">' + esc(r.text) + "</div>" : "";
    }
    function confirmBox(key) {
      var p = st.pending;
      if (!p || p.key !== key || !p.words) return "";
      var words = p.words();
      return '<div class="qconfirm"><p>' + esc(words[1]) + '</p><button type="button" class="btn small ' + (p.danger ? "danger" : "primary") +
        '" data-go="1"' + (st.busy ? " disabled" : "") + ">" + esc(st.busy ? tr("Working…") : words[0]) +
        '</button><button type="button" class="btn small" data-cancel="1"' + (st.busy ? " disabled" : "") + ">" + tr("Cancel") + "</button></div>";
    }

    function quotaCard(d, s) {
      var used = d.used, q = d.quota, p = q ? Math.min(100, 100 * used / q) : null;
      var level = p == null ? "" : p >= 95 ? "critical" : p >= 80 ? "warning" : "";
      var byKind = {};
      s.folders.forEach(function (f) { byKind[f.kind] = (byKind[f.kind] || 0) + f.bytes; });
      var parts = KINDS.map(function (k) { return { name: k.name, c: k.c, v: byKind[k.id] || 0 }; });
      var total = parts.reduce(function (a, b) { return a + b.v; }, 0);
      return '<section class="card sized' + (ctx.tab === "tips" ? "" : " brief") + '"><div><span class="big">' + bytes(used) + "</span> " + (q ? tr("of {quota} · {used}% used", { quota: bytes(q), used: I18n.fix(p, 1) }) : tr("no quota set")) +
        (level ? ' <span class="status ' + level + '">' + (level === "critical" ? tr("Almost full") : tr("Getting full")) + "</span>" : "") +
        "<p>" + plural(d.messages, "message") + ". " + tr("Looked at {when}.", { when: ago2(s.generated, d.now) }) + ' <button type="button" class="linkish" data-rescan="1">' + tr("Refresh now") + "</button></p></div><div>" +
        (q ? '<div class="meter ' + level + '" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + Math.round(p) + '" aria-label="' + tr("Mailbox usage") + '"><span data-w="' + p.toFixed(1) + '">' + stack(parts, total, tr("Storage by folder type")) + "</span></div>" :
          stack(parts, total, tr("Storage by folder type"))) + legend(parts) + "</div>" + result("rescan") + "</section>";
    }

    function newest(s) { return (s.explore || {}).newest; }
    function winMove(c) { return { action: "trash_match", cat: c, days: st.age, only: "other" }; }
    function quickWins(s, now) {
      var rows = [];
      s.folders.forEach(function (f) {
        if ((f.kind === "trash" || f.kind === "junk") && f.messages) {
          var key = "empty:" + f.name, junk = f.kind === "junk";
          rows.push('<div class="win"><div class="win-text">' +
            tr("<b>Empty {name}</b> frees {size} ({messages}).", { name: esc(f.name), size: bytes(f.bytes), messages: plural(f.messages, "message") }) +
            (junk ? " " + tr("Have a quick look first: genuine mail that landed there should be moved back to the inbox, which also teaches the spam filter.") : "") +
            '</div><button type="button" class="btn small danger" data-empty="' + esc(f.name) + '"' +
            (queued({ action: "empty", folder: f.name }) ? " disabled>" +
              tr("In the queue") : ">" +
              tr("Empty {name}", { name: esc(f.name) })) +
            "</button>" + confirmBox(key) + result(key) + "</div>");
        }
      });
      var old = (s.olderThan || {})[st.age] || {}, some = OTHER_CATS.filter(function (c) { return old[c] && old[c].messages; });
      rows.push('<div class="win winage"><label>' + tr("Suggest mail older than") + ' <select data-winage="1">' +
        AGES.map(function (a) {
        return '<option value="' + a.d + '"' + (a.d === st.age ? " selected" : "") + ">" + a.t + "</option>";
      }).join("") +
        "</select></label>" +
        (some.length ? "" : '<span class="sub">' + tr("No promotions, social mail or updates are that old.") +
        "</span>") + "</div>");
      some.forEach(function (c) {
        var o = old[c], title = tr("{name} older than {age}", { name: CAT[c].name, age: AGE[st.age] });
        rows.push('<div class="win"><div class="win-text"><b>' + esc(title) + "</b>: " + plural(o.messages, "message") + ", " +
          bytes(o.bytes) + '.</div><div class="win-acts"><button type="button" class="btn small" data-reveal="' + c + '" aria-label="' +
          esc(tr("Show {name}", { name: title })) + '">' + tr("Show them") + "</button>" + (typeof newest(s) === "number" ? '<button type="button" class="btn small" data-winmove="' + c + '" aria-label="' +
          esc(tr("Move {name} to Trash", { name: title })) + '"' + (queued(winMove(c)) ? " disabled>" + tr("In the queue") : ">" + tr("Move to Trash")) + "</button>" : "") + "</div>" + confirmBox("win:" + c) + result("win:" + c) + "</div>");
      });
      // The answer to one that has nothing left to suggest.
      OTHER_CATS.forEach(function (c) { if (some.indexOf(c) < 0 && st.result["win:" + c]) rows.push('<div class="win">' + result("win:" + c) + "</div>"); });
      var big = (s.sizes || []).filter(function (b) { return b.label === "Over 10 MiB"; })[0];
      if (big && big.messages) {
        rows.push('<div class="win"><div class="win-text">' +
          tr("<b>{messages} over 10 MiB</b> take up {size}. Save the attachments you need, then delete the messages.", { messages: plural(big.messages, "message"), size: bytes(big.bytes) }) +
          '</div><button type="button" class="btn small" data-reveal="large">' + tr("Show them") + "</button></div>");
      }
      // The biggest folder nothing recent is in: usually an old archive.
      var still = s.folders.filter(function (f) {
        return canLook(f) && f.kind !== "inbox" && f.newest && now - f.newest > 2 * 365 * 86400 && f.bytes >= 50 * 1048576;
      })[0];
      if (still) {
        rows.push('<div class="win"><div class="win-text">' +
          tr("<b>{name}</b> holds {size} and its newest message is from {month}. See what is worth keeping.", { name: esc(still.name), size: bytes(still.bytes), month: esc(month(still.newest)) }) +
          '</div><button type="button" class="btn small" data-reveal="folder" data-name="' + esc(still.name) + '">' + tr("Look inside") +
          "</button></div>");
      }
      var rarely = s.senders.filter(rarelyOpened);
      if (rarely.length) {
        var n = rarely.reduce(function (a, x) { return a + x.messages; }, 0), b = rarely.reduce(function (a, x) { return a + x.bytes; }, 0);
        rows.push('<div class="win"><div class="win-text">' +
          (rarely.length === 1 ? tr("<b>1 newsletter you rarely open</b> still sends to you: {messages}, {size}.", { messages: plural(n, "message"), size: bytes(b) }) :
            tr("<b>{n} newsletters you rarely open</b> still send to you: {messages}, {size}.", { n: num(rarely.length), messages: plural(n, "message"), size: bytes(b) })) +
          " " + tr("Unsubscribe, then move what they sent to Trash.") +
          '</div><button type="button" class="btn small" data-reveal="rarely">' + tr("Show them") + "</button></div>");
      }
      s.folders.filter(function (f) { return f.mergeInto; }).forEach(function (f) {
        rows.push('<div class="win"><div class="win-text">' + (f.messages ? tr("<b>{name}</b> is an extra folder, usually made by a mail app. Its {messages} belong in {folder}.", { name: esc(f.name), messages: plural(f.messages, "message"), folder: esc(f.mergeInto) }) :
          tr("<b>{name}</b> is an empty extra folder, usually made by a mail app.", { name: esc(f.name) })) + '</div><button type="button" class="btn small" data-merge="' + esc(f.name) + '">' +
          (f.messages ? tr("Merge into {folder}", { folder: esc(f.mergeInto) }) : tr("Remove empty folder")) + "</button>" + confirmBox("merge:" + f.name) + "</div>");
      });
      if (st.result.merge) rows.push('<div class="win">' + result("merge") + "</div>");
      return '<div class="card"><h3>' + tr("Ways to make room") + '</h3><p class="note">' +
        tr("Moving to Trash frees no space until Trash is emptied. Emptying Trash or Junk deletes the messages for good.") +
        '</p><div class="body wins">' + rows.join("") + "</div></div>";
    }

    // ------------------------------------------------------------ explore: choose, then one list
    function nothing() { return { folder: null, cat: null, year: null, upto: true, days: null }; }
    function month(t) { return new Date(t * 1000).toLocaleDateString(I18n.locale, { month: "long", year: "numeric" }); }
    function canLook(f) { return f.messages > 0 && f.kind !== "trash" && f.kind !== "junk"; }
    function folderName(n) { return n === "INBOX" ? tr("Inbox") : n; }
    function narrowed() { return st.f.folder !== null || st.f.cat !== null || st.f.year !== null || st.f.days !== null; }
    function ageText() {
      var f = st.f;
      return f.year !== null ? (f.upto ? tr("{year} and earlier", { year: f.year }) : String(f.year)) : f.days !== null ? tr("Older than {age}", { age: AGE[f.days] }) : "";
    }
    // What the choices are, as the server wants them.
    function filter() {
      var f = st.f, r = {};
      if (f.folder !== null) r.folder = f.folder;
      if (f.cat !== null) r.cat = f.cat;
      if (f.year !== null) { r.year = f.year; r.upto = f.upto; } else if (f.days !== null) r.days = f.days;
      return r;
    }
    function matches() {
      var key = JSON.stringify(filter());
      return st.got[key] || (st.old && st.old.key === key ? st.old.data : undefined);
    }
    // Takes over a fresh overview. What is on screen stays until the new answer to the same choices is in.
    function renew(state) {
      st.old = { key: JSON.stringify(filter()), data: matches() };
      st.data = state;
      st.rcCount = {}; st.rcLists = {};
      st.got = {};
      if (st.f.folder !== null && !(state.summary || { folders: [] }).folders.some(function (f) { return f.name === st.f.folder && canLook(f); })) st.f.folder = null;
      if (state.summary) lookUp();
    }
    // Looks up the current choices. Until the answer is in, the split keeps showing the previous one.
    function lookUp() {
      var s = st.data.summary, key = JSON.stringify(filter());
      st.error = "";
      if (key === "{}" && s.explore) st.got[key] = Object.assign({ senders: s.senders, large: s.large }, s.explore);
      if (st.got[key]) { st.seen = st.got[key]; return; }
      ctx.post("/insights/api/storage/action", Object.assign({ action: "explore" }, filter())).then(function (r) {
        if (!r.details) throw new Error(r.error || r.message || tr("That did not work."));
        if (st.data.summary === s) st.got[key] = r.details;
      }).catch(function (e) {
        if (JSON.stringify(filter()) === key) st.error = e.message;
      }).then(function () {
        if (gen !== mine || JSON.stringify(filter()) !== key || st.data.summary !== s) return;
        if (st.got[key]) st.seen = st.got[key];
        draw();
        // Drawing the answer stops a scroll that is still on its way here: finish it.
        if (st.travel && Date.now() - st.travel < 3000 && ctx.tab === "browse") folded();
        st.travel = 0;
      });
    }
    // A selector for a control, to find it again after a redraw.
    function pathTo(el) {
      return ["data-split", "data-pickrow", "data-upto", "data-days", "data-clear", "data-view", "data-winage", "data-show", "data-sort", "data-all", "data-bulk", "data-trash-sel",
        "data-pick", "data-go", "data-cancel", "data-sender", "data-empty", "data-reveal", "data-winmove", "data-unfold", "data-jobsome", "data-jobcancel", "data-jobretry", "data-jobback", "data-jobgo", "data-joblook",
        "data-rcmode", "data-rccat", "data-rcage", "data-rcevery", "data-rctab", "data-rcsort", "data-rcall", "data-rcmore", "data-rckeep", "data-rcdrop", "data-rcpick", "data-rcsave", "data-rcnow", "data-rcshow"].filter(function (a) { return el.hasAttribute(a); })
        .map(function (a) { return "[" + a + "=" + JSON.stringify(el.getAttribute(a)) + "]"; }).join("");
    }
    function choose(change) {
      Object.assign(st.f, change);
      Array.prototype.forEach.call(main.querySelectorAll(".table-wrap[data-keep]"), function (el) { el.scrollTop = 0; });
      st.all = false; st.sel = {}; st.pending = null; st.sendersShown = ROWS; st.largeShown = ROWS;
      Object.keys(st.result).forEach(function (k) { if (!/^(empty:|win:|rescan|rc)/.test(k)) delete st.result[k]; });
      lookUp();
    }
    function reveal(to, name) {
      var cat = CAT[to] ? to : null;
      st.view = to === "large" ? "large" : "senders";
      st.split = cat ? "cat" : to === "folder" ? "year" : "folder";
      st.show = to === "rarely" ? "rarely" : "all"; st.sort = to === "rarely" ? "unread" : "messages"; st.find = "";
      st.travel = Date.now(); st.fold = true;
      choose(Object.assign(nothing(), { cat: cat, days: cat ? st.age : null, folder: to === "folder" ? name : null }));
    }
    // A link from an email: the same choices as the buttons above, already made. It never starts a clean-up.
    function arrive(want) {
      if (AGE[want.age]) st.age = Number(want.age);
      if (CAT[want.show] || want.show === "large" || want.show === "rarely") reveal(want.show);
      else if (want.show === "folder" && st.data.summary.folders.some(function (f) { return f.name === want.name && canLook(f); })) reveal("folder", want.name);
      else lookUp();
    }
    function land(want) {
      if (ctx.tab === "browse") return folded() || show("#storage-chosen", "h3");
      var b = Array.prototype.filter.call(main.querySelectorAll("[data-empty]"), function (x) { return x.getAttribute("data-empty") === want.name; })[0];
      if (b) { b.scrollIntoView({ block: "center" }); b.focus(); }
    }
    function has(parts, ids) {
      return ids.reduce(function (a, k) { var v = parts[k] || [0, 0]; return [a[0] + v[0], a[1] + v[1]]; }, [0, 0]);
    }
    function partList(parts) {
      return YEAR_PARTS.map(function (p) {
        var ids = p.id === "sent" ? Object.keys(parts).filter(function (k) { return !CAT[k]; }) : [p.id];
        return { name: p.name, c: p.c, v: has(parts, ids)[1] };
      });
    }
    function seg(label, attr, options, now) {
      return '<div class="seg" role="group" aria-label="' + esc(label) + '">' + options.map(function (o) {
        return '<button type="button" ' + attr + '="' + o[0] + '" aria-pressed="' + (String(now) === String(o[0])) + '">' + esc(o[1]) + "</button>";
      }).join("") + "</div>";
    }

    function splitRows(s, d) {
      var f = st.f, split = st.split, list, legendOf = {};
      if (split === "folder") {
        // Nothing else chosen: every folder, extra ones from mail apps first. Otherwise those with matching mail.
        var plain = f.cat === null && f.year === null && f.days === null;
        var all = s.folders.filter(function (x) { return x.mergeInto; }).concat(s.folders.filter(function (x) { return !x.mergeInto; }));
        list = all.map(function (x) {
          var m = d.folders[x.name], look = canLook(x);
          return { key: x.name, name: folderName(x.name), folder: x, can: look, on: f.folder === x.name,
            v: m || (plain && !look ? { messages: x.messages, bytes: x.bytes, parts: {} } : { messages: 0, bytes: 0, parts: {} }) };
        }).filter(function (x) {
          return x.on || x.v.messages || (plain && (x.folder.mergeInto || DEFAULT_FOR[x.folder.name] || x.folder.name === "INBOX"));
        });
        var extra = list.filter(function (x) { return x.folder.mergeInto; });
        list = extra.concat(list.filter(function (x) { return !x.folder.mergeInto; }).sort(function (a, b) { return b.v.bytes - a.v.bytes; }));
      } else if (split === "cat") {
        list = CATS.map(function (c) {
          return { key: c.id, name: c.name, can: true, on: f.cat === c.id, v: d.cats[c.id] || { messages: 0, bytes: 0, parts: {} }, text: c.text };
        }).filter(function (x) { return x.on || x.v.messages; });
      } else {
        list = Object.keys(d.years).map(Number).sort(function (a, b) { return b - a; }).map(function (y) {
          return { key: y, name: String(y), can: true, v: d.years[y], on: f.year !== null && (f.upto ? y <= f.year : y === f.year), edge: y === f.year };
        });
      }
      if (!list.length) return '<div class="empty">' + tr("No mail matches. Remove a choice to see more.") + "</div>";
      var max = Math.max.apply(null, list.map(function (x) { return x.v.bytes; })) || 1;
      var rows = list.map(function (x) {
        Object.keys(x.v.parts).forEach(function (k) { legendOf[k] = has({ a: legendOf[k] || [0, 0], b: x.v.parts[k] }, ["a", "b"]); });
        var fo = x.folder, text = "", under = "", tag = "";
        if (fo) {
          var maker = MADE_BY[fo.name.toLowerCase()];
          text = fo.mergeInto ? tr("Not a default folder.") + " " + (maker ? tr("Mail apps such as {app} create it for {kind}; the default here is {folder}.", { app: maker, kind: DEFAULT_FOR[fo.mergeInto], folder: fo.mergeInto }) :
            tr("Usually created by a mail app for {kind}; the default here is {folder}.", { kind: DEFAULT_FOR[fo.mergeInto], folder: fo.mergeInto })) : purpose(fo);
          tag = fo.mergeInto ? ' <span class="pill yes">' + tr("Extra folder") + "</span>" : fo.name === "INBOX" || DEFAULT_FOR[fo.name] ? ' <span class="pill">' +
            tr("Default") + "</span>" : "";
          if (fo.mergeInto) under = '<div class="xunder"><button type="button" class="btn xs" data-merge="' + esc(fo.name) + '">' +
            (fo.messages ? tr("Merge into {folder}", { folder: esc(fo.mergeInto) }) : tr("Remove empty folder")) + "</button>" + confirmBox("merge:" + fo.name) + "</div>";
        } else text = x.text || "";
        var unread = x.v.unread ? " · " + tr("{n} unread", { n: num(x.v.unread) }) : "";
        var bar = fo && !x.can ? stack([{ name: x.name, c: "k-muted", v: x.v.bytes }], x.v.bytes, bytes(x.v.bytes)) :
          stack(partList(x.v.parts), x.v.bytes, x.name + ": " + bytes(x.v.bytes));
        var inner = '<span class="xname"><span class="xhead"><b>' + esc(x.name) + "</b>" + tag + "</span>" + (text ? '<span class="sub">' + esc(text) + "</span>" : "") + "</span>" +
          '<span class="xbar"><span class="yfill" data-w="' + (100 * x.v.bytes / max).toFixed(2) + '">' + (x.v.bytes ? bar : "") + "</span></span>" +
          '<span class="xnum"><b>' + bytes(x.v.bytes) + "</b><small>" + plural(x.v.messages, "message") + unread + "</small></span>";
        return '<div class="xitem">' + (x.can ? '<button type="button" class="xrow" data-pickrow="' + esc(x.key) + '" aria-pressed="' + x.on + '">' + inner + "</button>" :
          '<div class="xrow">' + inner + "</div>") + under + "</div>";
      }).join("");
      var head = "";
      if (split === "folder") head = list.some(function (x) { return x.folder.mergeInto; }) ? tr("Extra folders from mail apps first, then the largest. Click a folder to look inside.") : tr("Largest first. Click a folder to look inside.");
      if (split === "cat") head = tr("Worked out from what each message carries. Sent mail and drafts are not sorted.");
      var ages = split !== "year" ? "" : '<div class="xages"><span>' + tr("Click a year to choose") + "</span>" +
        seg(tr("What clicking a year chooses"), "data-upto", [["1", tr("that year and earlier")], ["0", tr("only that year")]], f.upto ? "1" : "0") +
        "</div>";
      return (head ? '<p class="note">' + head + "</p>" : "") + ages + result("merge") +
        '<div class="xlist' + (split === "year" ? " xyears" : "") + '" data-keep="' + split + '">' + rows + "</div>" + legend(partList(legendOf));
    }

    function chosen(s, d) {
      var f = st.f, chips = [];
      if (f.folder !== null) chips.push(["folder", folderName(f.folder)]);
      if (f.cat !== null) chips.push(["cat", CAT[f.cat].name]);
      var any = chips.length || ageText();
      // The age is always at hand here; a year clicked above shows as a choice of its own.
      var ages = (f.year !== null ? '<option value="year" selected>' + esc(ageText()) + "</option>" : "") + '<option value="">' + tr("any age") +
        "</option>" +
        AGES.map(function (a) {
        return '<option value="' + a.d + '"' + (f.days === a.d ? " selected" : "") + ">" + tr("older than {age}", { age: a.t }) + "</option>";
      }).join("");
      var top = '<div class="chosen-top"><h3>' + tr("Showing") + "</h3>" +
        (chips.length ? chips.map(function (c) {
        return '<button type="button" class="chip" data-clear="' + c[0] + '" aria-label="' + esc(tr("Remove {name}", { name: c[1] })) + '">' + esc(c[1]) + '<span aria-hidden="true">×</span></button>';
      }).join("") : "<span>" + tr("All mail outside Trash and Junk") + "</span>") +
        '<label class="agepick' + (ageText() ? " on" : "") + '">' + tr("Age") + ' <select data-days="1" aria-label="' + tr("Age of the mail") +
        '">' + ages + "</select></label>" +
        (chips.length + (ageText() ? 1 : 0) > 1 ? '<button type="button" class="linkish" data-clear="all">' + tr("Clear all") + "</button>" : "") +
        "</div>";
      if (st.error) return top + '<div class="error">' + esc(st.error) + "</div>";
      if (!d) return top + '<p class="note">' + tr("Counting…") + "</p>";
      var t = d.total;
      if (!t.messages) return top + result("bulk") + '<p class="note">' +
        tr("No mail matches.") + (any ? " " + tr("Remove a choice to see more.") : "") + "</p>";
      var rest = has(t.parts, OTHER_CATS), prim = has(t.parts, ["primary"])[0], rec = has(t.parts, ["transactions"])[0];
      var own = t.messages - rest[0] - prim - rec, held = t.messages - rest[0], bits = [];
      if (prim) bits.push(tr("{n} in Primary, mostly from people", { n: num(prim) }));
      if (rec) bits.push(plural(rec, "receipt, order or booking", "receipts, orders or bookings"));
      if (own) bits.push(tr("{n} sent or drafts", { n: num(own) }));
      if (f.cat !== null) bits = [];        // all of one kind: the choice already says so
      else if (rest[0]) bits.push(tr("{n} promotions, social and updates ({size})", { n: num(rest[0]), size: bytes(rest[1]) }));
      var html = top + '<p class="chosen-sum"><b>' + plural(t.messages, "message") + ", " + bytes(t.bytes) + "</b>" +
        (t.first && t.last ? " " + (month(t.first) === month(t.last) ? tr("from {month}", { month: esc(month(t.first)) }) :
          tr("from {first} to {last}", { first: esc(month(t.first)), last: esc(month(t.last)) })) : "") +
        ", " + (t.unread ? tr("{n} unread", { n: num(t.unread) }) : tr("all read")) + ".</p>" +
        (bits.length ? '<p class="note">' + esc(bits.join(" · ")) + ".</p>" : "") +
        (t.big[0] && t.big[1] >= 0.4 * t.bytes && st.view !== "large" ? '<p class="note">' +
          (t.big[0] === 1 ? tr("1 message over 1 MiB holds {share}% of the space:", { share: pct(t.big[1], t.bytes) }) :
            tr("{n} messages over 1 MiB hold {share}% of the space:", { n: num(t.big[0]), share: pct(t.big[1], t.bytes) })) +
          ' <button type="button" class="linkish" data-view="large">' + tr("see the largest") + "</button>.</p>" : "");
      if (!any) return html + result("bulk") + '<p class="note">' +
        tr("Choose a folder, category or year, or an age here, to narrow this down and clean it up.") + "</p>";
      var inQueue = queued(Object.assign({ action: "trash_match", only: st.all ? "all" : "other" }, filter()));
      var n = st.all ? t.messages : rest[0], b = st.all ? t.bytes : rest[1];
      return html + '<div class="chosen-act"><button type="button" class="btn small" data-bulk="1"' + (n && !st.busy && !inQueue ? "" : " disabled") + ">" +
        (inQueue ? tr("In the queue") : n ? tr("Move {n} to Trash ({size})", { n: num(n), size: bytes(b) }) : tr("Move to Trash")) + "</button>" +
        (held ? '<label class="toggle"><input type="checkbox" data-all="1"' + (st.all ? " checked" : "") + "> " +
          tr(rest[0] ? tr("Include the other {n} ({kinds})") : tr("Include the {n} ({kinds})"), { n: num(held), kinds: esc([prim && tr("personal"), rec && tr("receipts"), own && tr("sent or drafts")].filter(Boolean).join(", ")) }) +
          "</label>" : "") + "</div>" +
        confirmBox("bulk") + result("bulk");
    }

    // ------------------------------------------------------------ the queue of clean-ups and its log
    function active(j) { return j.status === "waiting" || j.status === "working"; }
    function sameAs(r) {
      return JSON.stringify(["action", "folder", "cat", "year", "upto", "days", "key", "only", "job"].map(function (k) { return r[k] === undefined ? null : r[k]; }));
    }
    // A clean-up that failed and is tried again by itself later.
    function held(j) { return j.status === "waiting" && j.next > 0; }
    function clock(t) { return new Date(t * 1000).toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit" }); }
    function queued(req) {
      var key = sameAs(req);
      return (st.data.jobs || []).some(function (j) { return active(j) && sameAs(j.req) === key; });
    }
    function progress(j) { return j.total ? tr("{n} of {all}", { n: num(j.done), all: num(j.total) }) : tr("getting ready"); }
    function busyLine() {
      var list = (st.data.jobs || []).filter(active), on = list.filter(function (j) { return j.status === "working"; })[0];
      if (!list.length) return "";
      var wait = list.length - (on ? 1 : 0), late = list.filter(held);
      if (!on && late.length === list.length) {
        return '<div class="xbusy"><span class="status warning">' + tr("Trying again") + "</span><span>" +
          (late.length === 1 ? tr("{what} did not work yet.", { what: esc(late[0].what) }) : tr("{n} clean-ups did not work yet.", { n: num(late.length) })) + " " +
          tr("The next try is at {time}.", { time: clock(Math.min.apply(null, late.map(function (j) { return j.next; }))) }) +
          '</span> <button type="button" class="linkish" data-tolog="1">' + tr("See the log") + "</button></div>";
      }
      return '<div class="xbusy"><span class="status advice">' + (on ? tr("Cleaning up") : tr("Waiting")) + "</span><span>" +
        (on ? esc(on.what) + " (" + progress(on) + ")" + (wait ? ", " + plural(wait, "clean-up after it", "clean-ups after it") : "") : plural(wait, "clean-up to do", "clean-ups to do")) +
        ". " + tr("The numbers follow when it is done.") +
        '</span> <button type="button" class="linkish" data-tolog="1">' + tr("See the log") + "</button></div>";
    }
    // ------------------------------------------------------------ regular cleanup: off, ask first, or automatic
    function rcDraft() {
      var c = st.data.cleanup;
      if (!st.rc) st.rc = { mode: c.mode, every: c.every, cats: Object.assign({}, c.cats), ages: Object.assign({}, c.ages), skip: c.skip.slice() };
      return st.rc;
    }
    function rcKey(r) { return JSON.stringify([r.mode, r.every, OTHER_CATS.map(function (c) { return r.cats[c] || 0; }), r.skip]); }
    function rcPost(store, key, req, then) {
      if (store[key] !== undefined) return store[key];
      store[key] = null;
      ctx.post("/insights/api/storage/action", req).then(function (x) { if (!x.details) throw new Error(x.error || x.message); store[key] = x.details; })
        .catch(function (e) { store[key] = then(e); }).then(function () { if (gen === mine) draw(); });
      return null;
    }
    // Counted by the server for the senders kept so far; while they are being chosen, from the list of senders.
    function rcCounted() {
      var r = rcDraft(), saved = st.data.cleanup.skip;
      var got = r.mode === "off" ? null : rcPost(st.rcCount, "n", { action: "count", skip: saved }, function () { return {}; });
      if (!got || JSON.stringify(r.skip) === JSON.stringify(saved)) return got;
      var list = rcList();
      if (!Array.isArray(list)) return null;
      var out = Object.assign({}, got);
      Object.keys(r.cats).forEach(function (k) {
        out[k] = {};
        out[k][r.cats[k]] = list.reduce(function (sum, x) { var v = x.cats[k]; return v && !rcKept(x) ? [sum[0] + v[0], sum[1] + v[1]] : sum; }, [0, 0]);
      });
      return out;
    }
    function rcList() {
      var r = rcDraft();
      if (!Object.keys(r.cats).length) return [];
      return rcPost(st.rcLists, JSON.stringify(OTHER_CATS.map(function (c) { return r.cats[c] || 0; })), { action: "senders", cats: r.cats }, function (e) { return { error: e.message }; });
    }
    function rcKept(x) { return st.rc.skip.indexOf(x.key) >= 0; }
    function domainOf(key) { return key.slice(key.indexOf(":") + 1); }
    function senderName(key) {
      var list = rcPickList(), x = list && list.filter(function (y) { return y.key === key; })[0];
      return (x && x.name) || domainOf(key);
    }
    function rcPickList() { var l = st.rcLists[JSON.stringify(OTHER_CATS.map(function (c) { return rcDraft().cats[c] || 0; }))]; return Array.isArray(l) ? l : null; }
    function dateOf(t) { return new Date(t * 1000).toLocaleDateString(I18n.locale, { weekday: "long", day: "numeric", month: "long" }); }
    function regular() {
      var c = st.data.cleanup;
      if (!c || !c.allowed) return "";
      var r = rcDraft(), changed = rcKey(r) !== rcKey(c), on = OTHER_CATS.filter(function (k) { return r.cats[k]; }), auto = r.mode === "auto";
      var h = '<section class="section" id="storage-regular"><div class="card"><h2 class="visually-hidden">' + tr("Regular cleanup") + '</h2><p class="note">' +
        tr("Old promotions, social mail and updates can go to Trash every week or month. Mail from people, receipts and sent mail are never included.") +
        "</p>";
      if (c.review) {
        h += '<div class="rc-ask"><span>' +
          tr("<b>{messages} ({size}) can go.</b> Nothing moves until you say so.", { messages: plural(c.review.messages, "old message"), size: bytes(c.review.bytes) }) +
          '</span><a class="btn small primary" href="' + esc(c.review.url) + '">' + tr("Review") + "</a></div>";
      }
      h += '<div class="rc-modes" role="radiogroup" aria-label="' + tr("Regular cleanup") + '">' +
        MODES.map(function (m) {
        return '<label class="rc-mode' + (r.mode === m[0] ? " on" : "") + '"><input type="radio" name="rcmode" data-rcmode="' + m[0] + '"' + (r.mode === m[0] ? " checked" : "") + "><span><b>" +
          m[1] + (c.mode === m[0] && m[0] !== "off" ? ' <span class="pill pass">' + tr("On") + "</span>" : "") + "</b><small>" + m[2] + "</small></span></label>";
      }).join("") +
        "</div>";
      if (r.mode === "off") {
        return h + (changed ? '<div class="chosen-act"><button type="button" class="btn small primary" data-rcsave="1"' +
          (st.busy ? " disabled" : "") + ">" + tr("Turn it off") + "</button></div>" : "") + result("rc") + "</div></section>";
      }
      var counts = rcCounted(), sum = [0, 0], month = 0;
      h += '<div class="rc-rows">' +
        OTHER_CATS.map(function (k) {
        var days = r.cats[k] || r.ages[k], n = counts && counts[k] && counts[k][days];
        if (r.cats[k]) { if (n) { sum[0] += n[0]; sum[1] += n[1]; } month += c.monthly[k] || 0; }
        return '<div class="rc-row"><label class="toggle"><input type="checkbox" data-rccat="' + k + '"' + (r.cats[k] ? " checked" : "") + "><b>" +
          CAT[k].name + '</b></label><label class="agepick">' + tr("older than") + ' <select data-rcage="' + k + '" aria-label="' +
          tr("{name} older than", { name: CAT[k].name }) + '">' +
          c.options[k].map(function (d) {
            return '<option value="' + d + '"' + (d === days ? " selected" : "") + ">" + AGE[d] + "</option>";
          }).join("") +
          '</select></label><span class="rc-n">' +
          (n ? plural(n[0], "message") + ", " + bytes(n[1]) + (n[0] ? ' <button type="button" class="linkish" data-rcshow="' +
            k + '" aria-label="' + tr("Show {name}", { name: I18n.low(CAT[k].name) }) + '">' + tr("Show them") + "</button>" : "") :
            counts ? "" : tr("Counting…")) +
          (RC_TEXT[k] ? '<small>' + RC_TEXT[k] + "</small>" : "") + "</span></div>";
      }).join("") +
        '<div class="rc-row">' + tr("<b>How often</b>") + '<label class="agepick"><select data-rcevery="1" aria-label="' + tr("How often") +
        '"><option value="weekly"' + (r.every === "weekly" ? " selected" : "") + ">" + tr("every week") + '</option><option value="monthly"' +
        (r.every === "monthly" ? " selected" : "") + ">" + tr("every month") + '</option></select></label><span class="rc-n">' +
        tr("Next time {date}", { date: esc(dateOf(c.nexts[r.every])) }) + '</span></div><div class="rc-row">' + tr("<b>Always kept</b>") +
        '<div class="rc-keep"><span>' + tr("Starred mail and mail you answered") + "</span>" +
        r.skip.slice(0, 6).map(function (k) {
          return '<button type="button" class="chip" data-rcdrop="' + esc(k) + '" aria-label="' + esc(tr("Stop keeping {name}", { name: senderName(k) })) + '">' + esc(senderName(k)) + '<span aria-hidden="true">×</span></button>';
        }).join("") +
        (r.skip.length > 6 ? "<span>" + tr("and {senders}", { senders: plural(r.skip.length - 6, "other sender") }) + "</span>" : "") +
        '<button type="button" class="btn small" data-rcpick="1" aria-expanded="' + st.rcPick + '">' +
        (st.rcPick ? tr("Close the list") : tr("Go through the senders")) + "</button>" + (st.rcPick ? rcSenders(r) : "") +
        '</div></div><div class="rc-row"><b>' + (auto ? tr("Email after each cleanup") : tr("Email with what can go")) +
        '</b><span class="rc-lock"><span class="pill">' + tr("Always on") + '</span></span><span class="rc-n">' +
        tr("To {email}", { email: esc(c.email) }) + "</span></div></div>";
      var ready = counts && Object.keys(counts).length;
      h += '<p class="note">' + (!on.length ? tr("Choose at least one kind of mail.") : (ready ? tr(c.mode === r.mode && !changed ? tr("Now: {messages} ({size})") : tr("The first time: {messages} ({size})"), { messages: plural(sum[0], "message"), size: bytes(sum[1]) }) +
        (month ? ", " + tr("then about {n} a month", { n: num(month) }) : "") + ". " : "") + (auto ? tr("Everything goes to Trash and can be put back from the cleanup log until you empty Trash.") :
        tr("Nothing moves until you approve it, from the email or here."))) + "</p>";
      h += '<div class="chosen-act">' + (changed ? '<button type="button" class="btn small primary" data-rcsave="1"' +
        (st.busy || !on.length ? " disabled" : "") + ">" +
        (c.mode === r.mode ? tr("Save changes") : auto ? tr("Turn on automatic cleanup") : tr("Start asking me")) +
        '</button><button type="button" class="btn small" data-rcundo="1">' + tr("Cancel") + "</button>" :
        '<button type="button" class="btn small" data-rcnow="1"' + (st.busy || c.soon || !sum[0] ? " disabled" : "") + ">" + (c.soon ? tr("Starting…") : auto ? tr("Clean up now") : tr("Email me now")) + "</button>") + "</div>" +
        confirmBox("rcnow") + result("rc") + result("rcnow");
      return h + "</div></section>";
    }
    // Everyone whose mail would go, one row per company. What is most likely to be missed comes first, so that a long list
    // does not have to be read from top to bottom.
    function rcCountOf(x) { return Object.keys(x.cats).reduce(function (a, k) { return a + x.cats[k][0]; }, 0); }
    function rcShown(list) {
      var want = st.rcFind.trim().toLowerCase(), tab = st.rcTab;
      var rows = list.filter(function (x) {
        if (want) return (x.name + " " + domainOf(x.key) + " " + x.subject).toLowerCase().indexOf(want) >= 0;
        return tab === "all" || (tab === "check" ? x.why && x.key : tab === "kept" ? rcKept(x) : x.cats[tab]);
      });
      var by = { messages: function (a, b) { var n = CAT[tab] && !want ? function (x) { return x.cats[tab][0]; } : rcCountOf; return n(b) - n(a); },
        last: function (a, b) { return b.last - a.last; }, name: function (a, b) { return (a.name || domainOf(a.key)).localeCompare(b.name || domainOf(b.key)); } }[st.rcSort];
      return rows.sort(function (a, b) { return (tab === "check" && !want ? (a.why === "answered" ? 0 : 1) - (b.why === "answered" ? 0 : 1) : 0) || by(a, b); });
    }
    function rcSenders(r) {
      var list = rcList();
      if (!list) return '<div class="rc-pick"><p class="note">' + tr("Looking up who is included…") + "</p></div>";
      if (list.error) return '<div class="rc-pick"><div class="error">' + esc(list.error) + "</div></div>";
      // Kept senders without mail that could go now are still listed under Kept.
      list = list.concat(r.skip.filter(function (k) { return !list.some(function (x) { return x.key === k; }); }).map(function (k) {
        return { key: k, name: "", subject: "", last: 0, addresses: 1, cats: {}, why: "" };
      }));
      var count = function (f) { return list.filter(f).length; };
      var tabs = [["check", tr("Worth a check"), count(function (x) { return x.why && x.key; })], ["all", tr("Everyone"), list.length]].concat(OTHER_CATS.filter(function (c) { return r.cats[c]; }).map(function (c) {
        return [c, CAT[c].name, count(function (x) { return x.cats[c]; })];
      })).concat([["kept", tr("Kept"), count(rcKept)]]);
      if (!tabs.some(function (t) { return t[0] === st.rcTab; })) st.rcTab = "check";
      var want = st.rcFind.trim(), rows = rcShown(list), open = rows.filter(function (x) { return x.key && !rcKept(x); }), tab = want ? "" : st.rcTab;
      var text = want ? tr("From every category.") : { check: tr("Most likely to be missed: you starred or answered something from them, or they also send you orders or receipts."), all: tr("Everyone whose mail would go."),
        kept: tr("Their mail is never included.") }[tab] || tr("{name} older than {age}", { name: CAT[tab].name, age: AGE[r.cats[tab]] }) + ".";
      return '<div class="rc-pick"><p class="note">' +
        tr("Keeping a sender covers all its addresses, in every category. Mail you starred or answered stays anyway; their other mail goes unless you keep them.") +
        '</p><div class="rc-tabs" role="group" aria-label="' + tr("Which senders") + '">' +
        tabs.map(function (t) {
          return '<button type="button" class="rc-tab" data-rctab="' + t[0] + '" aria-pressed="' + (tab === t[0]) + '">' + t[1] + " <small>" + num(t[2]) + "</small></button>";
        }).join("") +
        '</div><div class="filters"><input type="search" class="cfind" data-rcfind="1" placeholder="' + tr("Find a sender") + '" aria-label="' +
        tr("Find a sender in every category") + '" value="' + esc(st.rcFind) + '"><label>' + tr("Sort by") + ' <select data-rcsort="1">' +
        [["messages", tr("most mail")], ["last", tr("newest mail")], ["name", tr("name")]].map(function (o) {
          return '<option value="' + o[0] + '"' + (st.rcSort === o[0] ? " selected" : "") + ">" + o[1] + "</option>"; }).join("") +
        "</select></label>" +
        (open.length > 1 && tab === "check" && r.skip.length + open.length <= 500 ? '<button type="button" class="btn small" data-rcall="1">' +
          tr("Keep all {n}", { n: num(open.length) }) + "</button>" : "") +
        '</div><p class="note">' + text + "</p><ul>" +
        rows.slice(0, st.rcRows).map(function (x) {
          var kept = rcKept(x), name = x.key ? x.name || domainOf(x.key) : tr("No sender address"), dom = x.key && x.name ? domainOf(x.key) : "";
          var cats = OTHER_CATS.filter(function (c) { return x.cats[c]; }).map(function (c) { return num(x.cats[c][0]) + " " + I18n.low(CAT[c].name); }).join(", ");
          return '<li class="' + (kept ? "kept" : "") + '"><span class="rc-who"><b>' + esc(name) + "</b>" + (dom && dom !== name ? " <small>" + esc(dom) + (x.addresses > 1 ? ", " + tr("{n} addresses", { n: num(x.addresses) }) : "") + "</small>" : "") +
            '<span class="sub">' + (cats ? cats + " · " + tr("newest {date}", { date: day(x.last) }) + (x.subject ? ": " + esc(x.subject) : "") : tr("No mail that could go now")) + "</span>" +
            (x.why ? '<span class="rc-why">' + WHY[x.why] + "</span>" : "") + "</span>" +
            (x.key ? '<button type="button" class="btn small' + (kept ? " on" : "") + '" data-rckeep="' + esc(x.key) + '" aria-pressed="' + kept + '" aria-label="' + esc(tr(kept ? tr("Kept: {name}") : tr("Keep {name}"), { name: name })) + '">' + (kept ? "✓ " + tr("Kept") : tr("Keep")) + "</button>" : "") + "</li>";
        }).join("") +
        (rows.length ? "" : "<li>" + (want ? tr("No sender found.") : tab === "kept" ? tr("You keep nobody yet.") : tr("Nobody here.")) + "</li>") +
        "</ul>" +
        (rows.length > st.rcRows ? '<button type="button" class="more" data-rcmore="1">' +
          tr("Show {n} more of {all}", { n: num(Math.min(50, rows.length - st.rcRows)), all: num(rows.length) }) + "</button>" : "") +
        "</div>";
    }
    function rcSave() {
      var r = rcDraft(), was = st.data.cleanup.mode;
      st.pending = { key: "rc", url: "/insights/api/storage/cleanup", req: { mode: r.mode, every: r.every, cats: r.cats, skip: r.skip },
        done: r.mode === "off" ? tr("Regular cleanup is off.") : r.mode === was ? tr("Saved.") : r.mode === "auto" ? tr("Automatic cleanup is on. It starts {date}.", { date: dateOf(st.data.cleanup.nexts[r.every]) }) :
          tr("You get the first email on {date}.", { date: dateOf(st.data.cleanup.nexts[r.every]) }) };
      st.rcPick = false;
      run();
    }

    // How many messages of a clean-up are still in Trash. The overview knows, once it is newer than the clean-up.
    function canGoBack(j) {
      var s = st.data.summary || {};
      return j.status !== "done" ? 0 : s.generated > j.ended ? (s.back || {})[j.id] || 0 : j.back || 0;
    }
    function logRows() {
      var jobs = st.data.jobs || [];
      if (!jobs.length) return '<div class="empty">' + tr("No clean-ups yet. What you move to Trash or empty here shows up in this list.") + "</div>";
      // The latest few, and everything still to do; the rest is a click away.
      var shown = st.logShown;
      jobs.forEach(function (j, i) { if (active(j)) shown = Math.max(shown, i + 1); });
      return '<div class="table-wrap"><table class="jtable"><thead><tr><th>' + tr("When") + "</th><th>" + tr("Clean-up") + "</th><th>" +
        tr("Status") + "</th><th>" + tr("Result") + "</th></tr></thead><tbody>" +
        jobs.slice(0, shown).map(function (j, i) {
        var since = jobs.slice(0, i).some(function (k) { return k.sig && k.sig === j.sig; });     // done again since
        var x = STATUS[j.status] || ["", j.status];
        if (held(j)) x = ["warning", tr("Trying again")];
        var id = esc(j.id), back = canGoBack(j);
        var act = j.status === "asks" ? '<button type="button" class="btn xs" data-joblook="' + id + '">' + tr("Look") +
          '</button> <button type="button" class="btn xs" data-jobgo="' + id + '">' + tr("Go ahead") +
          '</button> <button type="button" class="btn xs" data-jobcancel="' + id + '">' + tr("Leave it") + "</button>" :
          back && !queued({ action: "restore", job: j.id }) ? '<button type="button" class="btn xs" data-jobback="' + id + '" aria-label="' +
            esc(tr("Put back: {what}", { what: j.what })) + '">' + tr("Put all back") + '</button> <button type="button" class="btn xs" data-jobsome="' + id + '" aria-label="' +
            esc(tr("Choose senders to put back: {what}", { what: j.what })) + '">' + tr("Choose senders") + "</button>" : (held(j) ? '<button type="button" class="btn xs" data-jobretry="' +
            esc(j.id) + '" aria-label="' + esc(tr("Try now: {what}", { what: j.what })) + '">' + tr("Try now") + "</button> " : "") + (j.status === "waiting" ? '<button type="button" class="btn xs" data-jobcancel="' +
            esc(j.id) + '" aria-label="' + esc(tr("Cancel: {what}", { what: j.what })) + '">' + tr("Cancel") + "</button>" :
          (j.status === "failed" || j.status === "interrupted") && !since ? '<button type="button" class="btn xs" data-jobretry="' + esc(j.id) +
            '" aria-label="' + esc(tr("Try again: {what}", { what: j.what })) + '">' + tr("Try again") + "</button>" : "");
        return "<tr><td>" + esc(new Date(j.at * 1000).toLocaleString(I18n.locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })) + "</td>" +
          '<td class="c-what">' + esc(j.what) + (j.req.by ? ' <span class="pill">' + (j.req.by === "auto" ? tr("Automatic") : tr("Regular")) + "</span>" : "") + '</td><td><span class="status ' + x[0] + '">' + x[1] + '</span></td><td class="c-what">' +
          esc(j.status === "working" ? progress(j) : held(j) ? tr("Next try at {time}, after {tries}.", { time: clock(j.next), tries: plural(j.tries, "failed try", "failed tries") }) +
            (j.before ? " " + tr("{messages} done so far.", { messages: plural(j.before, "message") }) : "") + " " + tr("Problem: {message}", { message: j.message }) : j.message || "") + (act ? ' <span class="jacts">' + act + "</span>" : "") + "</td></tr>";
      }).join("") +
        "</tbody></table></div>" +
        (jobs.length > shown ? '<button type="button" class="more" data-more="logShown">' +
        tr("Show {n} older", { n: num(jobs.length - shown) }) + "</button>" :
        shown > LOG_ROWS && st.logShown > LOG_ROWS ? '<button type="button" class="more" data-less="1">' + tr("Hide older") + "</button>" : "");
    }
    function cleanupLog() {
      return '<section class="section" id="storage-log"><div class="card"><h2 class="visually-hidden">' + tr("Cleanup log") + '</h2><p class="note">' +
        tr("Clean-ups run on the server, one at a time, so you can keep using this page or leave it. One that fails is tried again by itself a few times, up to an hour apart. The last 30 days are kept.") +
        "</p>" + result("log") + '<div class="body" id="storage-jobs">' + logRows() + "</div></div></section>";
    }
    // Whose mail a clean-up moved, in the panel at the side, to put some of it back.
    function chooseSenders(id) {
      var job = st.data.jobs.filter(function (j) { return j.id === id; })[0], on = {}, got = null, find = "", shown = 50, gone = false, busy = false;
      var body = UI.side(tr("Put back some senders"), "", function () { gone = true; });
      function rows() {
        var want = find.trim().toLowerCase();
        return got.rows.filter(function (x) { return !want || (x.name + " " + domainOf(x.key) + " " + x.subject).toLowerCase().indexOf(want) >= 0; });
      }
      function list() {
        var all = rows(), n = got.rows.reduce(function (a, x) { return a + (on[x.key] ? x.messages : 0); }, 0);
        body.querySelector(".pb-list").innerHTML = all.slice(0, shown).map(function (x) {
          var name = x.name || domainOf(x.key) || tr("No sender address"), dom = domainOf(x.key);
          return '<li><label><input type="checkbox" data-from="' + esc(x.key) + '"' + (on[x.key] ? " checked" : "") + (x.key && !busy ? "" : " disabled") + "><span><b>" + esc(name) + "</b>" + (dom && dom !== name ? " <small>" + esc(dom) + "</small>" : "") +
            '<small class="sub">' + esc(tr("newest {date}", { date: day(x.last) }) + (x.subject ? ": " + x.subject : "")) + "</small></span><span>" + num(x.messages) + "</span></label></li>";
        }).join("") || '<li class="empty">' + tr("No sender found.") + "</li>";
        body.querySelector(".pb-more").innerHTML = all.length > shown ? '<button type="button" class="more" data-pbmore>' + tr("Show {n} more", { n: num(Math.min(50, all.length - shown)) }) + "</button>" : "";
        var go = body.querySelector("[data-pbgo]");
        go.disabled = !n || busy;
        go.textContent = n ? tr("Put {messages} back", { messages: plural(n, "message") }) : tr("Put back");
      }
      function frame() {
        body.innerHTML = '<p class="note">' + esc(job.what) + ", " + esc(day(job.at)) + ". " + tr("Only what is still in Trash can be put back. It returns to where it was, and later clean-ups leave it alone.") + "</p>" +
          (got.left ? '<p class="note" role="status">' + tr("Still looking up the senders of {messages}…", { messages: plural(got.left, "message") }) + "</p>" : "") +
          '<input type="search" class="look" placeholder="' + tr("Find a sender") + '" aria-label="' + tr("Find a sender") + '" value="' + esc(find) + '"><ul class="pb-list"></ul><div class="pb-more"></div><div class="side-foot"><button type="button" class="btn small primary" data-pbgo></button><span class="qresult bad" role="status"></span></div>';
        list();
      }
      function fetchThem() {
        ctx.post("/insights/api/storage/action", { action: "moved", id: id }).then(function (r) {
          if (gone) return;
          if (!r.details) throw new Error(r.error || r.message || tr("That did not work."));
          var typing = body.querySelector(".look") === document.activeElement;
          got = r.details;
          frame();
          if (typing) { var f = body.querySelector(".look"); f.focus(); f.setSelectionRange(find.length, find.length); }
          if (got.left) fetchThem();
        }).catch(function (e) { if (!gone) body.innerHTML = '<div class="error">' + esc(e.message) + "</div>"; });
      }
      body.innerHTML = '<div class="loading">' + tr("Looking up whose mail it was…") + "</div>";
      body.oninput = function (e) { if (e.target.classList.contains("look")) { find = e.target.value; shown = 50; list(); } };
      body.onchange = function (e) {
        var k = e.target.getAttribute("data-from");
        if (k) { if (e.target.checked) on[k] = true; else delete on[k]; list(); refocusIn(k); }
      };
      function refocusIn(k) { Array.prototype.forEach.call(body.querySelectorAll("[data-from]"), function (x) { if (x.getAttribute("data-from") === k) x.focus({ preventScroll: true }); }); }
      body.onclick = function (e) {
        if (e.target.closest("[data-pbmore]")) { shown += 50; return list(); }
        if (!e.target.closest("[data-pbgo]") || busy) return;
        var keys = Object.keys(on), say = body.querySelector(".side-foot .qresult");
        if (keys.length > 500) { say.textContent = tr("Choose up to 500 senders."); return; }
        busy = true;
        list();
        ctx.post("/insights/api/storage/action", { action: "restore", id: id, from: keys }).then(function (r) {
          if (!r.ok) throw new Error(r.error || r.message);
          if (gen === mine) { st.data.jobs = r.jobs || st.data.jobs; st.result.log = { ok: true, text: r.message }; draw(); follow(); }
          if (!gone) UI.closeSide();
        }).catch(function (e) { busy = false; if (!gone) { list(); say.textContent = e.message; } });
      };
      fetchThem();
    }
    // Follows the queue while something is in it; a finished clean-up brings a fresh overview.
    function follow() {
      var soon = (st.data.cleanup || {}).soon && st.rcTries < 40;      // "now" was pressed; the notifier picks it up
      if (st.following || !(soon || (st.data.jobs || []).some(active))) return;
      st.following = true;
      setTimeout(function () {
        if (gen !== mine) return;
        if (soon && !st.data.jobs.some(active)) {
          st.rcTries++;
          return ctx.api("/insights/api/storage").then(function (d) {
            if (gen !== mine || st.busy || d.cleanup.soon) return;
            st.result.rcnow = { ok: true, text: d.jobs.some(active) ? tr("The clean-up has started. Follow it in the log.") : d.cleanup.review ? tr("The email is on its way, and you can review it here too.") : tr("There is nothing to move right now.") };
            renew(d); draw();
          }).catch(function () { /* tries again */ }).then(function () { st.following = false; if (gen === mine) follow(); });
        }
        var open = st.data.jobs.filter(active).map(function (j) { return j.id; });
        ctx.api("/insights/api/storage/jobs").then(function (r) {
          if (gen !== mine) return;
          var still = r.jobs.filter(active).map(function (j) { return j.id; });
          if (open.every(function (id) { return still.indexOf(id) >= 0; })) {
            st.data.jobs = r.jobs;
            var a = main.querySelector("#storage-jobs"), b = main.querySelector("#storage-busy"), path = pathTo(document.activeElement);
            if (b && ctx.tab !== "log") b.innerHTML = busyLine();
            if (a) { a.innerHTML = logRows(); labels(a); }
            if (path) refocus(path);
            return;
          }
          return ctx.api("/insights/api/storage").then(function (d) {
            if (gen !== mine || st.busy) return;
            // What became of it also shows where it was started.
            Object.keys(st.result).forEach(function (k) {
              var j = st.result[k].job && d.jobs.filter(function (x) { return x.id === st.result[k].job && !active(x); })[0];
              if (j && j.status === "cancelled") delete st.result[k];
              else if (j) st.result[k] = { ok: j.status === "done", text: j.message };
            });
            renew(d);
            draw();
          });
        }).catch(function () { /* tries again */ }).then(function () { st.following = false; if (gen === mine) follow(); });
      }, st.data.jobs.filter(active).every(function (j) { return held(j) && j.next * 1000 - Date.now() > 10000; }) && !soon ? 10000 : soon ? 3000 : 1500);
    }

    function explorer(s, now) {
      var d = matches(), seen = d || st.seen;
      var tabs = [["senders", tr("Senders")], ["large", tr("Largest messages")]];
      return '<section class="section" id="storage-explore"><div class="card flush excard browse' + (st.fold && narrowed() ? " fold" : "") + '"><div class="facets">' +
        seg(tr("Choose by"), "data-split", [["folder", tr("Folders")], ["cat", tr("Categories")], ["year", tr("Years")]], st.split) +
        '<button type="button" class="btn small unfold" data-unfold="1">' + { folder: tr("Choose another folder"), cat: tr("Choose another category"), year: tr("Choose another year") }[st.split] + "</button>" +
        '<div class="xsplit' + (d || st.error ? "" : " waiting") + '">' + (seen ? splitRows(s, seen) : '<div class="empty">' + tr("Counting…") + "</div>") +
        '</div></div><div class="found"><div class="chosen" id="storage-chosen" aria-live="polite">' + chosen(s, d) + '</div><div class="xhead">' +
        seg(tr("Show the list as"), "data-view", tabs, st.view) + "</div>" + result("moved") +
        (d ? st.view === "large" ? large(d, now) : senders(d, now) : st.error ? "" : '<div class="empty">' + tr("Looking through your mail…") +
          "</div>") +
        "</div></div></section>";
    }

    function large(d, now) {
      var items = d.large.slice(0, st.largeShown), one = st.f.folder !== null;
      var sel = d.large.filter(function (m) { return st.sel[m.folder + "\n" + m.uid]; }), moving = {};
      (st.data.jobs || []).filter(active).forEach(function (j) { (j.req.items || []).forEach(function (m) { moving[m.folder + "\n" + m.uid] = true; }); });
      if (!d.large.length) return result("large") + '<div class="empty">' + tr("No messages match.") + "</div>";
      return '<div class="xhead"><p class="note">' +
        tr("Usually big attachments. Save what you need from them in your mail app first, then tick the messages you can do without.") +
        '</p><button type="button" class="btn small" data-trash-sel="1"' + (sel.length && !st.busy ? "" : " disabled") + ">" +
        (sel.length ? tr("Move {n} to Trash ({size})", { n: num(sel.length), size: bytes(sel.reduce(function (a, m) { return a + m.size; }, 0)) }) : tr("Move selected to Trash")) +
        "</button></div>" + confirmBox("large") + result("large") +
        '<div class="table-wrap tall" data-keep="large"><table class="ltable"><thead><tr><th></th><th class="num">' + tr("Size") + "</th><th>" +
        tr("Message") + "</th><th>" + tr("Received") + "</th><th>" + tr("Category") +
        "</th></tr></thead><tbody>" +
        items.map(function (m) {
          var k = m.folder + "\n" + m.uid;
          return '<tr class="' + (st.sel[k] ? "on" : "") + '"><td class="c-check"><label class="qcheck"><input type="checkbox" data-pick="' + esc(k) + '"' +
            (st.sel[k] ? " checked" : "") + (moving[k] ? " disabled" : "") + ' aria-label="' + esc(tr("Select {subject}", { subject: (m.subject || tr("this message")) })) + '"></label></td><td class="num">' + bytes(m.size) + "</td>" +
            '<td class="c-msg"><span class="qsubj">' + esc(m.subject || tr("(no subject)")) + '</span><span class="qfrom">' + esc(m.name ? m.name + " <" + m.from + ">" : m.from) +
            "</span>" + (one ? "" : '<span class="qfrom">' + esc(tr("In {folder}", { folder: folderName(m.folder) })) + "</span>") + (moving[k] ? '<span class="sub">' + tr("On its way to Trash") + "</span>" : "") + "</td><td><span>" + esc(day(m.received)) + '<span class="sub">' + esc(m.received ? ago(m.received, now) : "") +
            '</span></span></td><td><span class="pill">' + esc(CAT[m.cat] ? CAT[m.cat].name : m.cat === "drafts" ? tr("Draft") : tr("Sent")) + "</span></td></tr>";
        }).join("") +
        "</tbody></table></div>" +
        (d.large.length > st.largeShown ? '<button type="button" class="more" data-more="largeShown">' +
          tr("Show {n} more", { n: Math.min(20, d.large.length - st.largeShown) }) + "</button>" :
          d.total.messages > d.large.length ? '<p class="note gap">' +
            tr("These are the {n} largest of {all}.", { n: num(d.large.length), all: num(d.total.messages) }) + "</p>" : "");
    }

    // The category menu of one sender: what the rules decided, or the user's own choice, which can be undone.
    function catPick(x) {
      var opts = CATS.map(function (c) {
        return '<option value="' + c.id + '"' + ((x.chosen || x.cat) === c.id ? " selected" : "") + ">" + esc(c.name) + "</option>";
      }).join("");
      if (x.chosen) opts += '<option value="">' + tr("Sort automatically") + "</option>";
      return '<select class="catpick" data-setcat="' + esc(x.key) + '" aria-label="' + tr("Category for {name}", { name: esc(x.name || x.from) }) +
        '"' + (st.busy || (st.data.jobs || []).some(active) ? ' disabled title="' + tr("Can be changed when the clean-ups are done") + '"' : "") +
        ">" + opts + "</select>" + (x.chosen ? '<span class="sub">' + tr("Your choice") + "</span>" : "");
    }

    function senders(d, now) {
      var find = st.find.trim().toLowerCase(), home = (st.data.summary.folders.filter(function (x) { return x.name === st.f.folder; })[0] || {}).kind;
      if (home === "sent" || home === "drafts") {
        return '<div class="empty">' + tr("Everything here is from you.") + ' <button type="button" class="linkish" data-view="large">' +
          tr("See the largest messages") + "</button></div>";
      }
      var list = d.senders.filter(function (x) {
        return (st.show === "all" || (st.show === "news" ? x.newsletter : rarelyOpened(x))) &&
          (!find || (x.name + " " + x.from + " " + x.key).toLowerCase().indexOf(find) >= 0);
      });
      var sorts = { messages: function (x) { return x.messages; }, bytes: function (x) { return x.bytes; },
        unread: function (x) { return x.unread / (x.messages || 1); }, last: function (x) { return x.last; } };
      list.sort(function (a, b) { return sorts[st.sort](b) - sorts[st.sort](a) || b.messages - a.messages; });
      // With an age filter every message is old, so "recent" is the stretch just before it (see recent_window).
      var span = d.recent && (st.f.days || st.f.year != null) ? d.recent : null;
      var month = function (t) { return I18n.date(t, { month: "short", year: "numeric" }); };
      var recentText = function (n) {
        return span ? tr("{n} between {from} and {to}", { n: num(n), from: month(span[0]), to: month(span[1] - 86400) }) : tr("{n} in 90 days", { n: num(n) });
      };
      var shown = list.slice(0, st.sendersShown), keys = {}, waits = {};
      var rows = shown.map(function (x) {
        var key = "sender:" + x.cat + ":" + x.key, http = safeLink(x.unsubscribe.http), mailto = safeLink(x.unsubscribe.mailto);
        var unread = pct(x.unread, x.messages), who = x.name || x.from;
        keys[key] = true;
        var unsub = http ? '<a class="btn xs" href="' + esc(http) + '" target="_blank" rel="noopener noreferrer nofollow" title="' +
          tr("Opens the sender's own unsubscribe page in a new tab") + '">' + tr("Unsubscribe") + "</a>" :
          mailto ? '<a class="btn xs" href="' + esc(mailto) + '" title="' + tr("Opens your mail app with an unsubscribe email to send") + '">' +
            tr("Unsubscribe by email") + "</a>" : "";
        return '<tr><td class="c-msg"><span class="qsubj">' + esc(who) + '</span><span class="qfrom">' +
          esc(x.key.indexOf("list:") === 0 ? x.from + " · " + tr("list {name}", { name: x.key.slice(5) }) : x.from) +
          '</span><span class="qfrom">' + esc((x.last ? tr("Latest {when}", { when: ago(x.last, now) }) + ": " : "") + (x.subject || tr("(no subject)"))) + "</span>" + confirmBox(key) +
          result(key) + "</td><td>" + catPick(x) + '</td><td class="num"><span><b>' + num(x.messages) + "</b>, " + bytes(x.bytes) + '<span class="sub' + (unread >= 80 ? " warn-text" : "") + '">' +
          tr("{share} unread", { share: I18n.pct(unread) }) + '</span><span class="sub">' + recentText(x.last90) + '</span></span></td><td class="c-act"><div class="qacts">' + unsub +
          '<button type="button" class="btn xs danger"' +
          (waits[key] = queued(Object.assign({ action: "trash_match", only: "all" }, filter(), { key: x.key, cat: x.cat })), waits[key] ? " disabled" : "") +
          ' data-sender="' + esc(x.key) + '" data-scat="' + x.cat + '" aria-label="' +
          esc(tr("Move {messages} from {who} to Trash", { messages: plural(x.messages, "message"), who: who })) + '">' +
          (waits[key] ? tr("In the queue") : tr("Move {n} to Trash", { n: num(x.messages) })) + "</button></div></td></tr>";
      }).join("");
      var options = function (list, now) {
        return list.map(function (o) { return '<option value="' + o[0] + '"' + (now === o[0] ? " selected" : "") + ">" + o[1] + "</option>"; }).join("");
      };
      var counted = d.senders.reduce(function (a, x) { return a + x.messages; }, 0), partial = d.senderCount > d.senders.length;
      var mail = has(d.total.parts, CATS.map(function (c) { return c.id; }))[0];
      // The answer to a sender's clean-up shows here once the sender is gone from the list.
      var gone = Object.keys(st.result).filter(function (k) { return k.indexOf("sender:") === 0 && !keys[k]; }).map(result).join("");
      return gone + '<div class="filters"><input type="search" class="cfind" data-find="1" placeholder="' + tr("Find a sender") + '" aria-label="' +
        tr("Find a sender") + '" value="' + esc(st.find) + '"><label>' + tr("Show") + ' <select data-show="1">' +
        options([["all", tr("all senders")], ["news", tr("newsletters and lists")], ["rarely", tr("newsletters you rarely open")]], st.show) +
        "</select></label><label>" + tr("Sort by") + ' <select data-sort="1">' +
        options([["messages", tr("most mail")], ["bytes", tr("largest")], ["unread", tr("least read")], ["last", tr("latest")]], st.sort) +
        '</select></label><span class="spacer"></span><span class="sub">' +
        (partial && list.length === d.senders.length ? tr("{n} biggest of {all}", { n: num(list.length), all: num(d.senderCount) }) : plural(list.length, "sender")) +
        "</span></div>" +
        (rows ? '<div class="table-wrap tall" data-keep="senders"><table class="stable"><thead><tr><th>' + tr("Sender") + "</th><th>" +
          tr("Category") + '</th><th class="num">' + tr("Messages") + "</th><th></th></tr></thead><tbody>" + rows + "</tbody></table></div>"
          : '<div class="empty">' + tr("No senders match.") + "</div>") +
        (list.length > st.sendersShown ? '<button type="button" class="more" data-more="sendersShown">' +
          tr("Show {n} more", { n: Math.min(20, list.length - st.sendersShown) }) + "</button>" : "") +
        (partial ? '<p class="note gap">' +
          tr("These are the {n} biggest of {all} senders, with {share}% of the mail. The others sent you less.", { n: num(d.senders.length), all: num(d.senderCount), share: pct(counted, mail) }) +
          "</p>" : "");
    }

    function guide() {
      return fold("news", tr("Get fewer newsletters"), "<div class=\"guide\"><ul><li>" +
        tr("<b>Unsubscribe</b> from senders you signed up with yourself; reputable senders stop within a few days. The list of senders under Browse links straight to their unsubscribe page.") +
        "</li><li>" +
        tr("<b>Do not unsubscribe from spam</b> or senders you do not recognise: it only confirms your address is read. Move those to Junk instead, which teaches the {filter}.", { filter: '<a href="#view=spam&amp;tab=teach">' + tr("spam filter") + "</a>" }) + "</li><li>" +
        tr("Want to keep a newsletter but not in your inbox? Make a rule in your mail app, or a filter in SOGo webmail (Preferences → Mail → Filters), that moves it to a folder of its own.") +
        "</li><li>" +
        tr("Apple Mail, Gmail and Outlook can also sort mail into categories for you on your devices; that does not change what is stored here.") +
        '</li></ul></div>') +
        fold("space", tr("Free up space"), "<div class=\"guide\"><ul><li>" +
        tr("Everything counts against your quota: Trash, Junk, Sent and archives too. Moving mail between folders frees nothing.") + "</li><li>" +
        tr("Empty <b>Trash</b> and <b>Junk</b> now and then, or set your mail app to empty them automatically.") + "</li><li>" +
        tr("Large messages are almost always attachments. Save the files you need, then delete the message.") + "</li><li>" +
        tr("Old mail you want to keep but rarely need can be exported to your computer (in Thunderbird or Outlook, for example) and then removed here.") +
        '</li></ul></div>') +
        fold("about", tr("How Clean up works"), "<div class=\"guide\"><ul><li>" +
        tr("The overview is refreshed every 30 minutes and after each clean-up.") +
        "</li><li>" +
        tr("Move to Trash can be undone: press Put all back or Choose senders in the log, or move the messages back in any mail app. Promotions, social mail and updates you starred or answered are left alone. Emptying Trash or Junk cannot be undone.") +
        "</li><li>" +
        tr("Categories are worked out from what each message carries: unsubscribe links, mailing-list and automatic-mail markers, known senders and words like order or invoice, and what kind of business the sender is. They never move your mail. If a sender is in the wrong one, pick the right one: all its mail counts there, now and in future.") +
        "</li></ul></div>");
    }

    function draw() {
      var d = st.data, s = d.summary, now = d.now;
      if (!s) {
        main.innerHTML = ctx.head() + '<div class="card"><h3>' + tr("Your mailbox has not been looked at yet") + '</h3><p class="note">' +
          tr("The overview is built in the background, the first time within 30 minutes of Insights being installed or updated. Large mailboxes take a few minutes.") +
          '</p><button type="button" class="btn small primary" data-rescan="1">' + tr("Build it now") + "</button>" + result("rescan") + "</div>";
        return;
      }
      // The search field is redrawn while someone types in it: give it back its focus and cursor.
      // Other controls keep the focus too, and scrolled lists their position, as a finished clean-up redraws the page.
      var lists = function () { return Array.prototype.slice.call(main.querySelectorAll("[data-keep]")); };
      var tops = {}, path = pathTo(document.activeElement);
      lists().forEach(function (el) { tops[el.getAttribute("data-keep")] = el.scrollTop; });
      var typing = document.activeElement && /data-(rc)?find/.test(document.activeElement.outerHTML.split(">")[0]) ? document.activeElement.selectionStart : null;
      var field = typing != null && document.activeElement.hasAttribute("data-rcfind") ? "[data-rcfind]" : "[data-find]";
      var busy = '<div id="storage-busy">' + (ctx.tab === "log" ? "" : busyLine()) + "</div>";
      main.innerHTML = ctx.head(quotaCard(d, s)) + busy + (ctx.tab === "browse" ? explorer(s, now) : ctx.tab === "auto" ? regular() : ctx.tab === "log" ? cleanupLog() :
        quickWins(s, now) + '<div class="card flush folds">' + fold("size", tr("Mailbox size over time"), '<div id="size-history"></div>') + guide() + "</div>");
      paint();
      lists().forEach(function (el) { el.scrollTop = tops[el.getAttribute("data-keep")] || 0; });
      if (path) refocus(path);
      if (typing != null) {
        var f = main.querySelector(field);
        if (f) { f.focus({ preventScroll: true }); f.setSelectionRange(typing, typing); }
      }
    }

    function fold(id, title, html) { return '<details class="fold" data-fold="' + id + '"' + (st.folds[id] ? " open" : "") + "><summary>" + title + '</summary><div class="fold-in">' + html + "</div></details>"; }
    function paint() {
      Array.prototype.forEach.call(main.querySelectorAll("[data-w]"), function (el) {
        el.style.width = el.getAttribute("data-w") + "%";
        el.removeAttribute("data-w");
      });
      labels(main);
      if (ctx.after) ctx.after(main);
    }
    function refocus(path) { var el = main.querySelector(path); if (el) el.focus({ preventScroll: true }); }
    // Column names for the stacked table layout on phones.
    function labels(where) {
      Array.prototype.forEach.call(where.querySelectorAll("table"), function (t) {
        var names = Array.prototype.map.call(t.querySelectorAll("thead th"), function (th) { return th.textContent; });
        Array.prototype.forEach.call(t.querySelectorAll("tbody tr"), function (line) {
          Array.prototype.forEach.call(line.children, function (td, j) { if (names[j]) td.setAttribute("data-label", names[j]); });
        });
      });
    }

    // ------------------------------------------------------------ actions
    // `words` gives the button and the question; it is asked again when the language changes.
    function ask(key, words, danger, req) {
      st.pending = { key: key, words: words, danger: danger, req: req };
      delete st.result[key];
      draw();
    }
    // The choices in words, for a confirmation: "Promotions in Archive, older than 1 year".
    function described(cat, part) {
      var f = st.f, c = cat || f.cat, age = ageText();
      return tr("{kind} in {folder}", { kind: c ? CAT[c].name : part ? tr("promotions, social and updates") : tr("everything"), folder: f.folder !== null ? folderName(f.folder) : tr("all folders") }) +
        (age ? ", " + (f.year !== null ? tr("from {year}", { year: age }) : tr("older than {age}", { age: AGE[f.days] })) : "");
    }
    function run() {
      var p = st.pending;
      if (!p || st.busy) return;
      st.busy = true;
      draw();
      ctx.post(p.url || "/insights/api/storage/action", p.req).then(function (r) {
        if (p.url) { r = { ok: true, message: p.done, state: r }; st.rc = null; st.rcTries = 0; delete st.result.rcnow; setTimeout(follow, 0); }
        st.result[p.req.action === "merge" ? "merge" : p.key] = { ok: !!r.ok, text: r.ok ? r.message : (r.error || tr("That did not work.")), job: r.ok && r.jobs && p.key !== "log" ? r.jobs[0].id : "" };
        if (r.state) { renew(r.state); st.sel = {}; st.all = false; }
        if (r.jobs) {
          st.data.jobs = r.jobs;
          if (r.ok && p.req.action === "trash") st.sel = {};
          follow();
        }
      }).catch(function (e) {
        st.result[p.key] = { ok: false, text: e.message };
      }).then(function () {
        st.busy = false;
        st.pending = null;
        if (gen === mine) draw();
      });
    }

    // Another tab of the page, and what to do once it is there.
    function open(tab, then) {
      if (ctx.tab === tab) { draw(); return then && then(); }
      st.then = then;
      location.hash = ctx.link("clean&tab=" + tab);
    }
    // Scrolls to a part of the page and puts the keyboard there.
    function show(where, heading) {
      var el = main.querySelector(where), title = el && el.querySelector(heading);
      if (!title) return;
      title.setAttribute("tabindex", "-1");
      title.focus({ preventScroll: true });
      el.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    }

    // On a narrow screen the choices fold away once one is made, and the result comes to the top.
    function folded() {
      st.fold = true;
      draw();
      var b = main.querySelector("[data-unfold]");
      if (!b || !b.offsetParent) return false;
      main.querySelector(".browse").scrollIntoView();
      b.focus({ preventScroll: true });
      return true;
    }

    function redraw(focus) {
      draw();
      var el = main.querySelector(focus);
      if (el) el.focus({ preventScroll: true });
    }

    cur = {
      gen: gen, main: main,
      go: function (next) {
        ctx.tab = next.tab;
        ctx.head = next.head;
        ctx.want = next.want;
        st.pending = null;
        if (!st.data) return;
        if (ctx.want && st.data.summary) arrive(ctx.want);
        draw();
        if (ctx.want && st.data.summary) land(ctx.want);
        ctx.want = null;
        var then = st.then;
        st.then = null;
        if (then) then();
      },
      toggle: function (e) {
        var id = e.target.getAttribute && e.target.getAttribute("data-fold");
        if (!id || st.folds[id] === e.target.open) return;
        st.folds[id] = e.target.open;
        if (id === "size" && e.target.open && ctx.after) ctx.after(main);
      },
      input: function (e) {
        if (e.target.hasAttribute("data-rcfind") && !st.busy) { st.rcFind = e.target.value; st.rcRows = ROWS; return draw(); }
        if (!e.target.hasAttribute("data-find") || st.busy) return;
        st.find = e.target.value;
        st.sendersShown = ROWS;
        draw();
      },
      click: function (e) {
        var t = e.target.closest("button, a");
        if (!t || !main.contains(t)) return;
        var s = st.data && st.data.summary;
        if (t.hasAttribute("data-go")) return run();
        if (t.hasAttribute("data-cancel")) {
          var back = { bulk: "[data-bulk]", large: "[data-trash-sel]", rcnow: "[data-rcnow]" }[(st.pending || {}).key];
          st.pending = null;
          return back ? redraw(back) : draw();
        }
        if (st.busy) return;
        if (t.hasAttribute("data-rescan")) {
          st.pending = { key: "rescan", req: { action: "rescan" } };
          st.result.rescan = { ok: true, text: tr("Looking at your mailbox… this can take a few minutes the first time.") };
          draw();
          return run();
        }
        if (t.hasAttribute("data-empty")) {
          var name = t.getAttribute("data-empty"), f = s.folders.filter(function (x) { return x.name === name; })[0];
          var more = f.kind === "trash" && st.data.jobs.some(function (j) { return active(j) && j.req.action !== "empty"; });
          return ask("empty:" + name, function () {
            return [tr("Empty {name} for good", { name: name }), tr(more ? tr("This permanently deletes all {messages} in {name} ({size}), and what the clean-ups ahead of it in the queue move there.") :
              tr("This permanently deletes all {messages} in {name} ({size})."), { messages: plural(f.messages, "message"), name: name, size: bytes(f.bytes) }) + " " + tr("It cannot be undone.")];
          }, true, { action: "empty", folder: name, newest: Math.max(f.newest || 0, (s.explore || {}).newest || 0) });
        }
        if (t.hasAttribute("data-winmove")) {
          var wc = t.getAttribute("data-winmove"), wo = ((s.olderThan || {})[st.age] || {})[wc] || { messages: 0, bytes: 0 }, wage = st.age;
          return ask("win:" + wc, function () {
            return [tr("Move {messages} to Trash", { messages: plural(wo.messages, "message") }), tr("Moves {messages} ({size}) to Trash: {what}.", { messages: plural(wo.messages, "message"), size: bytes(wo.bytes), what: tr("{name} older than {age}", { name: CAT[wc].name, age: AGE[wage] }) }) +
              " " + tr("Those you starred or answered stay. You can put it back from the log until Trash is emptied.")];
          }, false, Object.assign(winMove(wc), { newest: newest(s) }));
        }
        if (t.hasAttribute("data-merge")) {
          var from = t.getAttribute("data-merge"), m = s.folders.filter(function (x) { return x.name === from; })[0];
          var subs = s.folders.some(function (x) { return x.name.indexOf(from + "/") === 0; });
          delete st.result.merge;
          return ask("merge:" + from, function () {
            return [m.messages ? tr("Merge into {folder}", { folder: m.mergeInto }) : tr("Remove it"),
              (!m.messages ? tr("Removes the empty folder. No mail is deleted.") : tr(subs ? tr("Moves {messages} ({size}) to {folder}. The folder itself stays, because it has subfolders.") :
                tr("Moves {messages} ({size}) to {folder} and removes the empty folder."), { messages: plural(m.messages, "message"), size: bytes(m.bytes), folder: m.mergeInto })) + " " +
              tr("If a mail app still uses it, the folder comes back: choose {folder} for {kind} in that app's account settings.", { folder: m.mergeInto, kind: DEFAULT_FOR[m.mergeInto] })];
          }, false, { action: "merge", folder: from });
        }
        if (t.hasAttribute("data-split")) { st.split = t.getAttribute("data-split"); st.fold = false; st.pending = null; return redraw(pathTo(t)); }
        if (t.hasAttribute("data-unfold")) { st.fold = false; return redraw('.seg [data-split="' + st.split + '"]'); }
        if (t.hasAttribute("data-view")) {
          st.view = t.getAttribute("data-view"); st.pending = null;
          return redraw('.seg [data-view="' + st.view + '"]');
        }
        if (t.hasAttribute("data-pickrow")) {
          var v = t.getAttribute("data-pickrow"), f0 = st.f;
          if (st.split === "year") choose({ year: f0.year === Number(v) ? null : Number(v), days: null });
          else if (st.split === "cat") choose({ cat: f0.cat === v ? null : v });
          else choose({ folder: f0.folder === v ? null : v });
          var picked = st.f[{ year: "year", cat: "cat" }[st.split] || "folder"] !== null;
          if (picked && folded()) return;
          st.fold = picked;
          return redraw(pathTo(t));
        }
        if (t.hasAttribute("data-upto")) { choose({ upto: t.getAttribute("data-upto") === "1" }); return redraw(pathTo(t)); }
        if (t.hasAttribute("data-rcsave")) return rcSave();
        if (t.hasAttribute("data-rcundo")) { st.rc = null; st.rcPick = false; return draw(); }
        if (t.hasAttribute("data-rcpick")) { st.rcPick = !st.rcPick; st.rcFind = ""; st.rcRows = ROWS; return redraw("[data-rcpick]"); }
        if (t.hasAttribute("data-rckeep")) {
          var who = t.getAttribute("data-rckeep"), at = rcDraft().skip.indexOf(who);
          if (at >= 0) st.rc.skip.splice(at, 1); else if (st.rc.skip.length < 500) st.rc.skip.push(who);
          return st.rcTab === "kept" && !st.rcFind ? redraw('[data-rctab="kept"]') : redraw(pathTo(t));
        }
        if (t.hasAttribute("data-rctab")) { st.rcTab = t.getAttribute("data-rctab"); st.rcFind = ""; st.rcRows = ROWS; return redraw(pathTo(t)); }
        if (t.hasAttribute("data-rcmore")) { st.rcRows += 50; return draw(); }
        if (t.hasAttribute("data-rcall")) {
          rcShown(rcList()).forEach(function (x) { if (x.key && !rcKept(x)) st.rc.skip.push(x.key); });
          return redraw('[data-rctab="check"]');
        }
        if (t.hasAttribute("data-rcdrop")) { st.rc.skip = rcDraft().skip.filter(function (k) { return k !== t.getAttribute("data-rcdrop"); }); return redraw("[data-rcpick]"); }
        if (t.hasAttribute("data-rcnow")) {
          delete st.result.rc;
          var c = st.data.cleanup, req = { now: true }, url = "/insights/api/storage/cleanup";
          if (c.mode === "ask") { st.pending = { key: "rcnow", url: url, req: req, done: tr("Counting what can go. The email comes within a minute.") }; return run(); }
          ask("rcnow", function () { return [tr("Clean up now"), tr("Moves what is listed above to Trash now instead of waiting for the next time. You can put it back from the cleanup log until Trash is emptied.")]; }, false, req);
          st.pending.url = url; st.pending.done = tr("It starts within a minute. Follow it in the log.");
          return;
        }
        if (t.hasAttribute("data-rcshow") || t.hasAttribute("data-joblook")) {
          var k = t.getAttribute("data-rcshow"), jb = k ? null : st.data.jobs.filter(function (j) { return j.id === t.getAttribute("data-joblook"); })[0];
          st.view = "senders"; st.split = "cat"; st.show = "all"; st.sort = "messages"; st.find = ""; st.travel = Date.now();
          choose(Object.assign(nothing(), k ? { cat: k, days: rcDraft().cats[k] || rcDraft().ages[k] } : { cat: jb.req.cat, days: jb.req.days }));
          return open("browse", function () { folded(); });
        }
        if (t.hasAttribute("data-jobback") || t.hasAttribute("data-jobgo")) {
          var putBack = t.getAttribute("data-jobback");
          st.pending = { key: "log", req: { action: putBack ? "restore" : "confirm", id: putBack || t.getAttribute("data-jobgo") } };
          return run();
        }
        if (t.hasAttribute("data-jobsome")) return chooseSenders(t.getAttribute("data-jobsome"));
        if (t.hasAttribute("data-tolog")) return open("log");
        if (t.hasAttribute("data-jobcancel") || t.hasAttribute("data-jobretry")) {
          var again = t.hasAttribute("data-jobretry");
          st.pending = { key: "log", req: { action: again ? "retry" : "cancel", id: t.getAttribute(again ? "data-jobretry" : "data-jobcancel") } };
          return run();
        }
        if (t.hasAttribute("data-clear")) {
          var what = t.getAttribute("data-clear");
          choose(what === "all" ? nothing() : what === "cat" ? { cat: null } : { folder: null });
          return redraw('.seg [data-split="' + st.split + '"]');
        }
        if (t.hasAttribute("data-less")) { st.logShown = LOG_ROWS; return draw(); }
        if (t.getAttribute("data-more") === "logShown") { st.logShown = st.data.jobs.length; return draw(); }
        if (t.hasAttribute("data-more")) { st[t.getAttribute("data-more")] += 20; return draw(); }
        var d = matches(), undo = function () { return " " + tr("You can move them back from Trash until it is emptied."); };
        if (t.hasAttribute("data-bulk") && d) {
          var parts = d.total.parts, rest = has(parts, OTHER_CATS), n = st.all ? d.total.messages : rest[0], b = st.all ? d.total.bytes : rest[1];
          var left = d.total.messages - n;
          return ask("bulk", function () {
            return [tr("Move {messages} to Trash", { messages: plural(n, "message") }),
              tr("Moves {messages} ({size}) to Trash: {what}.", { messages: plural(n, "message"), size: bytes(b), what: described(null, left > 0) }) +
              (st.all && d.total.messages > rest[0] ? " " + tr("That includes {n} that may be worth keeping.", { n: num(d.total.messages - rest[0]) }) : left ? " " + tr("The other {n} stay where they are.", { n: num(left) }) : "") + undo()];
          }, false, Object.assign({ action: "trash_match", only: st.all ? "all" : "other", newest: d.newest }, filter()));
        }
        if (t.hasAttribute("data-sender") && d) {
          var key = t.getAttribute("data-sender"), scat = t.getAttribute("data-scat");
          var x = d.senders.filter(function (y) { return y.key === key && y.cat === scat; })[0];
          return ask("sender:" + scat + ":" + key, function () {
            return [tr("Move {messages} to Trash", { messages: plural(x.messages, "message") }),
              tr("Moves {messages} ({size}) from {sender} to Trash: {what}.", { messages: plural(x.messages, "message"), size: bytes(x.bytes), sender: x.name || x.from, what: described(scat) }) +
              (ageText() ? "" : " " + (x.last ? tr("That is mail of any age, the newest from {date}.", { date: day(x.last) }) : tr("That is mail of any age."))) +
              (x.newsletter ? " " + tr("It does not unsubscribe you.") : "") + undo()];
          }, false, Object.assign({ action: "trash_match", only: "all", newest: d.newest }, filter(), { key: key, cat: scat }));
        }
        if (t.hasAttribute("data-trash-sel") && d) {
          var items = d.large.filter(function (m) { return st.sel[m.folder + "\n" + m.uid]; });
          return ask("large", function () {
            return [tr("Move {messages} to Trash", { messages: plural(items.length, "message") }),
              tr("Moves the {messages} ({size}) to Trash. Save any attachments you need first. The space is free once Trash is emptied.", { messages: plural(items.length, "selected message"), size: bytes(items.reduce(function (a, m) { return a + m.size; }, 0)) })];
          }, false, { action: "trash", items: items.map(function (m) { return { folder: m.folder, uid: m.uid }; }) });
        }
        if (t.hasAttribute("data-reveal")) {
          // A suggestion sets the choices and goes to the list.
          reveal(t.getAttribute("data-reveal"), t.getAttribute("data-name"));
          return open("browse", function () { folded(); });
        }
      },
      change: function (e) {
        var t = e.target;
        if (t.hasAttribute("data-pick")) { st.sel[t.getAttribute("data-pick")] = t.checked; return draw(); }
        if (t.hasAttribute("data-find") || t.hasAttribute("data-rcfind")) return;
        if (st.busy) return;
        if (/data-rc/.test(t.outerHTML.split(">")[0])) {
          var r = rcDraft(), rk = t.getAttribute("data-rccat") || t.getAttribute("data-rcage");
          if (t.hasAttribute("data-rcmode")) { r.mode = t.getAttribute("data-rcmode"); delete st.result.rc; }
          else if (t.hasAttribute("data-rcsort")) { st.rcSort = t.value; return redraw("[data-rcsort]"); }
          else if (t.hasAttribute("data-rcevery")) r.every = t.value;
          else if (t.hasAttribute("data-rccat")) { if (t.checked) r.cats[rk] = r.ages[rk]; else delete r.cats[rk]; }
          else { r.ages[rk] = Number(t.value); if (r.cats[rk]) r.cats[rk] = r.ages[rk]; }
          st.pending = null;
          return draw();
        }
        if (t.hasAttribute("data-winage")) { st.age = Number(t.value); saveAge(st.age); return draw(); }
        if (t.hasAttribute("data-days")) {
          if (t.value !== "year") choose({ year: null, days: t.value ? Number(t.value) : null });
          return draw();
        }
        if (t.hasAttribute("data-all")) { st.all = t.checked; st.pending = null; return redraw("[data-all]"); }
        if (t.hasAttribute("data-show")) { st.show = t.value; st.sendersShown = ROWS; return redraw("[data-show]"); }
        if (t.hasAttribute("data-sort")) { st.sort = t.value; return redraw("[data-sort]"); }
        if (t.hasAttribute("data-setcat") && !st.busy) {
          var k = t.getAttribute("data-setcat");
          // The answer shows above the table: the sender may be gone from this category.
          st.pending = { key: "moved", req: { action: "set_category", key: k, cat: t.value } };
          delete st.result.moved;
          return run();
        }
      }
    };

    // The same page in another language: fetched first, then shown all at once. Choices, ticks and open questions stay;
    // answers to earlier clicks go, as they are in the old language.
    cur.speak = function () {
      return ctx.api("/insights/api/storage").then(function (d) {
        return function () { st.result = {}; st.error = ""; if (d.summary) renew(d); else st.data = d; draw(); follow(); };
      });
    };
    load();
  };
  window.InsightsStorage.speak = function () { return cur.speak(); };
})();
