// Sender types: what kind of business each sending domain is, how that was decided, how its mail is sorted, and an
// administrator's corrections. Everything shown comes from /insights/api/senders; the list itself is kept by
// sender_types.py on the host, once a night, with the mail facts (last mail, sorting, what a choice would move).
(function () {
  "use strict";
  var ROWS = 30, gen = 0, DAY = 86400, QUIET = 180, REVIEW = 30;
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  var num = I18n.num;
  function day(t) { return I18n.date(t, { day: "numeric", month: "short", year: "numeric" }); }
  var SOURCES, LABELS, CATS, TABS, AGES, ERRORS;
  I18n.tables(function () {
    SOURCES = { website: tr("the website"), wikidata: tr("Wikidata"), wikipedia: tr("Wikipedia"), lists: tr("the built-in list"), domain: tr("the domain name"), earlier: tr("an earlier answer") };
    LABELS = { website: tr("Website"), wikidata: tr("Wikidata"), wikipedia: tr("Wikipedia"), lists: tr("Built-in list"), domain: tr("The domain name"), earlier: tr("Earlier answer") };
    CATS = { primary: [tr("Primary"), "k-s1"], transactions: [tr("Transactions"), "k-s3"], updates: [tr("Updates"), "k-s4"],
             promotions: [tr("Promotions"), "k-s2"], social: [tr("Social"), "k-s5"] };
    TABS = [["review", tr("To review")], ["active", tr("All active")], ["chosen", tr("Set by administrators")], ["quiet", tr("Quiet")]];
    AGES = [[0, tr("Last mail: any time")], [7, tr("Last mail within 7 days")], [30, tr("Last mail within 30 days")], [90, tr("Last mail within 90 days")]];
    // What went wrong when the website was read, in plain words; the technical detail is shown with it.
    ERRORS = [
      [/name or service not known|nodename nor servname|no address associated|getaddrinfo/i, tr("There is no website at this address")],
      [/robots\.txt/i, tr("The website asks robots not to read it")],
      [/HTTP 4(01|03|06|51)\b/, tr("The website refused the lookup")],
      [/HTTP 429\b/, tr("The website asked to be visited less often")],
      [/HTTP 4(04|10)\b/, tr("The website has no front page")],
      [/HTTP 5\d\d\b/, tr("The website had a fault")],
      [/certificate/i, tr("The website's certificate is not valid")],
      [/timed? ?out|timeout/i, tr("The website did not answer in time")],
      [/connection attempts failed|connection refused|unreachable|reset by peer/i, tr("Nothing answered at this address")],
      [/not the real page/i, tr("Only a parking or hosting page")]
    ];
  });
  function plain(error) {
    var hit = ERRORS.filter(function (e) { return e[0].test(error); })[0];
    return hit ? hit[1] : tr("The website could not be read");
  }

  window.InsightsSenders = function (main, ctx) {
    var mine = ++gen, st = { data: null, tab: "review", type: "", age: 0, find: "", shown: ROWS, open: "", stay: {}, note: {}, busy: "" };
    main.innerHTML = ctx.head + '<div class="loading">' + tr("Loading…") + "</div>";

    function get() { return ctx.api("/insights/api/senders"); }
    // The same page in another language: fetched first, then shown all at once. Choices and filters stay.
    main.speakSenders = function () {
      return get().then(function (d) { return function (head) { ctx.head = head; st.data = d; st.note = {}; frame(); }; });
    };
    function load() {
      return get().then(function (d) {
        if (gen !== mine || location.hash.indexOf("view=types") < 0) return;
        st.data = d;
        frame();
      });
    }

    // ------------------------------------------------------------ what a row is
    function name(t) { return st.data.types[t] || t; }
    function low(t) { return I18n.low(name(t)); }
    function kind(x) { return x.chosen || (x.status === "sure" ? x.type : ""); }
    function state(x) { return x.chosen ? "chosen" : x.status === "sure" ? "sure" : x.status === "unsure" ? "unsure" : "unknown"; }
    function quiet(x) { return !x.last || x.last < st.data.now - QUIET * DAY; }
    function toReview(x) { return !x.chosen && (x.status === "unsure" || x.status === "unknown") && x.last >= st.data.now - REVIEW * DAY; }
    function inTab(x, tab) {
      return tab === "review" ? toReview(x) : tab === "chosen" ? !!x.chosen : tab === "quiet" ? quiet(x) && !x.chosen : !quiet(x);
    }
    function since(t) {
      if (!t) return "–";
      var d = Math.floor((new Date(st.data.now * 1000).setHours(0, 0, 0, 0) - new Date(t * 1000).setHours(0, 0, 0, 0)) / (DAY * 1000));
      if (d <= 0) return tr("Today");
      if (d === 1) return tr("Yesterday");
      if (d < 60) return tr("{n} days ago", { n: num(d) });
      return I18n.date(t, { month: "short", year: "numeric" });
    }
    function joined(list) {
      return list.length < 2 ? list.join("") : tr("{first} and {last}", { first: list.slice(0, -1).join(", "), last: list[list.length - 1] });
    }

    // The type and, under it, how it was decided.
    function typeCell(x) {
      var s = state(x), p = x.points || [], title, how;
      if (s === "chosen") {
        title = name(x.chosen);
        how = x.at ? tr("Set by {who} on {date}", { who: esc(x.by || tr("an administrator")), date: esc(day(x.at)) }) : tr("Set by {who}", { who: esc(x.by || tr("an administrator")) });
        if (x.type && x.type !== x.chosen && x.status !== "unknown") how += " · " + tr("the lookup says {type}", { type: esc(low(x.type)) });
      } else if (s === "sure") {
        title = name(x.type);
        how = tr("Recognised from {sources}", { sources: esc(joined((x.from || []).map(function (f) { return SOURCES[f] || f; }))) });
      } else if (s === "unsure") {
        title = p.length > 1 ? tr("{a} or {b}?", { a: name(p[0][0]), b: low(p[1][0]) }) : tr("Maybe {type}?", { type: low(x.type || (p[0] || [""])[0]) });
        var said = x.says || {}, w = said.website, k = said.wikidata, p2 = said.wikipedia, two = function (a, b) { return { a: esc(low(a)), b: esc(low(b)) }; };
        how = w && k && w !== k ? tr("The website says {a}, Wikidata says {b}", two(w, k))
          : w && p2 && w !== p2 ? tr("The website says {a}, Wikipedia says {b}", two(w, p2))
          : k && p2 && k !== p2 ? tr("Wikidata says {a}, Wikipedia says {b}", two(k, p2)) : tr("Too few signs to be sure");
      } else {
        title = tr("Not recognised");
        how = x.error ? plain(x.error) : x.checked ? (p.length ? tr("Too few signs to be sure") : tr("Nothing on its website says what the business is")) : tr("Not looked up yet");
      }
      return '<span class="stype"><span class="sdot ' + s + '" aria-hidden="true"></span>' + esc(title) + '</span><span class="sub">' + how + "</span>";
    }
    function cats(x) {
      var all = 0, list = Object.keys(x.cats || {}).map(function (c) { all += x.cats[c]; return [c, x.cats[c]]; })
        .sort(function (a, b) { return b[1] - a[1]; });
      return { all: all, list: list };
    }
    function pct(n, all) { return I18n.pct(Math.round(100 * n / (all || 1))); }
    function sortedCell(x) {
      var c = cats(x);
      if (!c.all) return '<span class="muted">–</span>';
      var lab = function (r) { return esc((CATS[r[0]] || [r[0]])[0]) + " " + pct(r[1], c.all); };
      return lab(c.list[0]) + '<div class="sbar" role="img" aria-label="' + esc(c.list.map(lab).join(", ")) + '">' +
        c.list.map(function (r) { return '<span class="' + (CATS[r[0]] || ["", "k-muted"])[1] + '" data-w="' + (100 * r[1] / c.all).toFixed(2) + '"></span>'; }).join("") + "</div>" +
        (c.list[1] ? '<span class="sub">' + c.list.slice(1, 3).map(lab).join(" · ") + "</span>" : "");
    }

    // ------------------------------------------------------------ the opened row
    function moves(x, t) {
      var m = (x.moves || {})[t];
      if (!x.cats || !Object.keys(x.cats).length || !m) return null;
      var n = 0;
      m.forEach(function (r) { n += r[2]; });
      var cat = function (c) { return (CATS[c] || [c])[0]; };
      if (m.length === 1) return { n: n, one: true, from: cat(m[0][0]), to: cat(m[0][1]) };
      return { n: n, text: m.slice(0, 3).map(function (r) {
        return tr("{n} from {from} to {to}", { n: num(r[2]), from: (CATS[r[0]] || [r[0]])[0], to: (CATS[r[1]] || [r[1]])[0] });
      }).join(", ") };
    }
    function effect(x, t, label) {
      var m = moves(x, t), all = cats(x).all;
      if (!all || !x.moves) return "";
      return "<li>" + (m && m.one ? tr("{as}: {n} of their {all} messages would move from {from} to {to}.", { as: esc(label), n: num(m.n), all: num(all), from: esc(m.from), to: esc(m.to) })
        : m ? tr("{as}: {n} of their {all} messages would move: {list}.", { as: esc(label), n: num(m.n), all: num(all), list: esc(m.text) })
        : tr("{as}: nothing would move.", { as: esc(label) })) + "</li>";
    }
    function detail(x) {
      var p = x.points || [], top = p.length ? p[0][1] : 0, now = kind(x), h = "";
      if (p.length) {
        h += '<div class="spoints">' + p.map(function (r, i) {
          return '<span>' + esc(name(r[0])) + '</span><span class="spbar"><span class="' + (i ? "k-muted" : "k-s1") + '" data-w="' + (100 * r[1] / top).toFixed(1) +
            '"></span></span><span class="num">' + I18n.fix(r[1], 1) + "</span>";
        }).join("") + "</div>";
      }
      var by = {};
      (x.why || []).forEach(function (w) { (by[w[0]] = by[w[0]] || []).push.apply(by[w[0]], w[2]); });
      var said = Object.keys(by).map(function (s) {
        var words = by[s].filter(function (w, i, a) { return w && a.indexOf(w) === i; }).slice(0, 10);
        return "<li><b>" + esc(LABELS[s] || s) + "</b>" + (words.length ? ": " + esc(words.join(", ")) : "") + "</li>";
      });
      if (x.error) said.push("<li><b>" + esc(plain(x.error)) + "</b> <span class=\"muted\">(" + esc(x.error) + ")</span></li>");
      if (!said.length) said.push("<li>" + (x.checked ? tr("Nothing that tells what kind of business it is.") : tr("Not looked up yet.")) + "</li>");
      said.push("<li>" + (x.checked ? tr("Looked up {date}", { date: esc(day(x.checked)) }) + (x.next > st.data.now ? " · " + tr("next lookup {date}", { date: esc(day(x.next)) }) : "")
        : x.mailboxes < 2 ? tr("Only domains that send to at least two mailboxes are looked up.") : tr("The lookup runs at night.")) + "</li>");
      h += '<ul class="why">' + said.join("") + "</ul>";

      // The likely choices, each with what it would change.
      var picks = p.slice(0, 2).map(function (r) { return r[0]; });
      if (x.type && picks.indexOf(x.type) < 0) picks.unshift(x.type);
      picks = picks.filter(function (t) { return t !== now; });
      var fx = picks.map(function (t) { return effect(x, t, tr("As {type}", { type: low(t) })); }).join("");
      if (x.chosen) fx = effect(x, x.status === "sure" ? x.type : "", tr("Back to the automatic answer")) + fx;
      if (st.stay[x.domain]) fx = "<li>" + tr("What another change would move is worked out again tonight.") + "</li>";
      if (fx) h += '<ul class="why seffect">' + fx + "</ul>";
      var dis = st.busy ? " disabled" : "";
      h += '<div class="sacts">' + picks.map(function (t, i) {
        return '<button type="button" class="btn small' + (i || x.chosen ? "" : " primary") + '" data-set="' + esc(t) + '"' + dis + ">" + esc(tr("Set as {type}", { type: low(t) })) + "</button>";
      }).join("") + (x.chosen ? '<button type="button" class="btn small" data-set=""' + dis + ">" + tr("Back to the automatic answer") + "</button>" : "") +
        '<select data-type="' + esc(x.domain) + '" aria-label="' + esc(tr("Another type for {domain}", { domain: x.domain })) + '"' + dis + '><option value="-">' + tr("Another type…") + "</option>" +
        Object.keys(st.data.types).filter(function (t) { return t !== now && picks.indexOf(t) < 0; }).map(function (t) {
          return '<option value="' + t + '">' + esc(name(t)) + "</option>";
        }).join("") + "</select></div>";
      return h;
    }

    // ------------------------------------------------------------ the page
    function rows() {
      var f = st.find.trim().toLowerCase(), since = st.age ? st.data.now - st.age * DAY : 0;
      return st.data.domains.filter(function (x) {
        return (inTab(x, st.tab) || st.stay[x.domain]) && (!st.type || kind(x) === st.type) && (!since || x.last >= since) &&
          (!f || x.domain.indexOf(f) >= 0 || (x.name || "").toLowerCase().indexOf(f) >= 0);
      }).sort(st.tab === "chosen" ? function (a, b) { return (b.at || 0) - (a.at || 0); }
        : st.tab === "quiet" ? function (a, b) { return (b.last || 0) - (a.last || 0) || b.messages - a.messages; }
        : function (a, b) { return b.recent - a.recent || b.messages - a.messages || (a.domain < b.domain ? -1 : 1); });
    }
    function row(x) {
      var open = st.open === x.domain;
      return '<tr class="' + (open ? "open" : "") + (quiet(x) ? " quiet" : "") + '"><td class="c-msg"><button type="button" class="slink" data-open="' + esc(x.domain) + '" aria-expanded="' + open + '">' +
        esc(x.domain) + "</button>" + '<span class="sub">' + esc([x.name, x.mailboxes ? tr("{n} mailboxes", { n: num(x.mailboxes) }) : ""].filter(Boolean).join(" · ")) + "</span>" +
        (st.note[x.domain] ? '<div class="qresult ' + (st.note[x.domain].ok ? "good" : "bad") + '">' + esc(st.note[x.domain].text) + "</div>" : "") +
        "</td><td>" + typeCell(x) + "</td><td>" + sortedCell(x) + '</td><td class="num">' + num(x.recent) + '</td><td class="num">' + esc(since(x.last)) + "</td></tr>" +
        (open ? '<tr class="sdetail"><td colspan="5">' + detail(x) + "</td></tr>" : "");
    }
    function table() {
      var list = rows(), f = st.find.trim().toLowerCase();
      var fresh = /^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$/.test(f) && !st.data.domains.some(function (x) { return x.domain === f; });
      var html = fresh ? '<div class="xbusy"><span>' + tr("<b>{domain}</b> is not in the list yet.", { domain: esc(f) }) + '</span><select data-type="' +
        esc(f) + '" aria-label="' + esc(tr("Type of {domain}", { domain: f })) + '"><option value="-">' + tr("Choose its type") + "</option>" +
        Object.keys(st.data.types).map(function (t) { return '<option value="' + t + '">' + esc(name(t)) + "</option>"; }).join("") + "</select></div>" : "";
      if (!list.length) return html + '<div class="empty">' + (st.tab === "review" && !f && !st.type && !st.age ? tr("Nothing to review: every domain with recent mail has a type.") : tr("No domain matches.")) + "</div>";
      return html + '<div class="table-wrap"><table class="stable sendertable"><thead><tr><th>' + tr("Domain") + "</th><th>" + tr("Type, and how it was decided") +
        "</th><th>" + tr("Sorted as") + '</th><th class="num">' + tr("Mail, 90 days") + '</th><th class="num">' + tr("Last mail") + "</th></tr></thead><tbody>" +
        list.slice(0, st.shown).map(row).join("") + "</tbody></table></div>" +
        (list.length > st.shown ? '<button type="button" class="more" data-more="1">' +
          tr("Show {n} more of {all}", { n: Math.min(50, list.length - st.shown), all: num(list.length) }) + "</button>" : "");
    }
    function count(tab) { return st.data.domains.filter(function (x) { return inTab(x, tab); }).length; }
    function summary() {
      var mail = 0, known = 0;
      st.data.domains.forEach(function (x) { mail += x.messages; if (kind(x)) known += x.messages; });
      function tile(v, label, sub) { return '<div class="stat"><div class="label">' + label + '</div><div class="value">' + v + '</div><div class="sub">' + sub + "</div></div>"; }
      return '<div class="stats">' + tile(num(count("review")), tr("To review"), tr("unclear or unknown, with mail in the last 30 days")) +
        tile(I18n.pct(mail ? Math.round(100 * known / mail) : 0), tr("Recognised"), tr("of all their mail comes from a domain with a type")) +
        tile(num(count("chosen")), tr("Set by administrators"), tr("always beat the lookup")) +
        tile(num(count("quiet")), tr("Quiet"), tr("no mail in 6 months")) + "</div>";
    }
    function tabs() {
      return '<div class="rc-tabs stabs" role="group" aria-label="' + tr("Which domains") + '">' + TABS.map(function (t) {
        return '<button type="button" class="rc-tab" data-tab="' + t[0] + '" aria-pressed="' + (st.tab === t[0]) + '">' + esc(t[1]) + " <small>" + num(count(t[0])) + "</small></button>";
      }).join("") + "</div>";
    }
    function put() {
      var el = main.querySelector("#senders-table"), a = document.activeElement,
        attr = a && ["data-open", "data-type", "data-more", "data-set", "data-tab"].filter(function (k) { return a.hasAttribute(k); })[0];
      var key = attr && "[" + attr + '="' + a.getAttribute(attr) + '"]';
      main.querySelector("#senders-tabs").innerHTML = tabs();
      el.innerHTML = table();
      Array.prototype.forEach.call(el.querySelectorAll("tbody tr:not(.sdetail)"), function (line) {
        Array.prototype.forEach.call(line.children, function (td, i) { td.setAttribute("data-label", [tr("Domain"), tr("Type"), tr("Sorted as"), tr("Mail, 90 days"), tr("Last mail")][i]); });
      });
      Array.prototype.forEach.call(main.querySelectorAll("[data-w]"), function (b) { b.style.width = b.getAttribute("data-w") + "%"; b.removeAttribute("data-w"); });
      if (key && main.querySelector(key)) main.querySelector(key).focus({ preventScroll: true });
      return key;
    }
    function frame() {
      if (!st.data.updated) {
        main.innerHTML = ctx.head + '<div class="card"><h3>' + tr("No sender has been looked up yet") + '</h3><p class="note">' +
          tr("The first lookup runs tonight. Until then mail is sorted by the messages alone. Only domains that send to at least two mailboxes are looked up.") +
          "</p></div>";
        return;
      }
      main.innerHTML = ctx.head + '<section class="section"><div id="senders-sum">' + summary() +
        '</div></section><section class="section"><div class="card"><div id="senders-tabs"></div><div class="filters"><input type="search" class="cfind" data-find="1" placeholder="' +
        tr("Find a domain or company") + '" aria-label="' + tr("Find a domain or company") + '" value="' + esc(st.find) + '"><select data-only="1" aria-label="' + tr("Type") + '"><option value="">' +
        tr("Any type") + "</option>" + Object.keys(st.data.types).map(function (t) {
          return '<option value="' + t + '"' + (t === st.type ? " selected" : "") + ">" + esc(name(t)) + "</option>"; }).join("") +
        '</select><select data-age="1" aria-label="' + tr("Last mail") + '">' + AGES.map(function (o) {
          return '<option value="' + o[0] + '"' + (o[0] === st.age ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("") +
        '</select></div><div id="senders-table"></div><p class="note gap">' +
        tr("Counts and sorting as of {date}. Only domains that send to at least two mailboxes are looked up, so no lookup concerns mail that one person gets. A change counts from the next mailbox overview, within 30 minutes.", { date: esc(day(st.data.updated)) }) +
        "</p></div></section>";
      put();
    }

    function choose(domain, type) {
      st.busy = domain; st.note = {};
      var key = put();
      ctx.post("/insights/api/senders", { domain: domain, type: type }).then(function (r) {
        if (r.error) throw new Error(r.error);
        var x = st.data.domains.filter(function (y) { return y.domain === domain; })[0];
        if (!x) {
          x = { domain: domain, name: "", type: "", status: "unknown", messages: 0, mailboxes: 0, checked: 0, error: "", why: [], next: 0, last: 0, recent: 0,
                cats: {}, moves: {}, points: [], from: [], says: {} };
          st.data.domains.unshift(x);
        }
        x.chosen = type; x.by = st.data.me || ""; x.at = Math.floor(Date.now() / 1000);
        st.stay[domain] = true;
        st.note[domain] = { ok: true, text: type ? tr("Saved as {type}.", { type: name(type) }) : tr("Back to the automatic answer.") };
      }).catch(function (e) {
        st.note[domain] = { ok: false, text: e.message };
        if (!st.data.domains.some(function (y) { return y.domain === domain; })) alertNew(domain);
      }).then(function () {
        st.busy = "";
        if (gen !== mine || !main.querySelector("#senders-table")) return;
        if (!st.note[domain] || st.note[domain].ok) { main.querySelector("#senders-sum").innerHTML = summary(); if (ctx.changed) ctx.changed(); }
        put();
        // The buttons were off while saving, which takes the keyboard focus away.
        var el = key && document.activeElement === document.body && main.querySelector(key);
        if (el) el.focus({ preventScroll: true });
      });
    }
    function alertNew(domain) {
      // Not in the list, so there is no row to show the message in.
      var el = main.querySelector("#senders-sum");
      if (el) el.insertAdjacentHTML("beforeend", '<div class="error">' + esc(domain + ": " + st.note[domain].text) + "</div>");
    }

    if (!main.hasAttribute("data-senders")) {
      main.setAttribute("data-senders", "1");
      ["click", "input", "change"].forEach(function (t) { main.addEventListener(t, function (e) { if (main.senders && main.querySelector("#senders-table")) main.senders(t, e); }); });
    }
    main.senders = function (type, e) {
      var t = e.target;
      if (type === "click") {
        var b = t.closest("button");
        if (!b) {
          // A click anywhere on a row opens it, unless it was on something of its own.
          var line = t.closest("#senders-table tbody tr:not(.sdetail)");
          if (line && !t.closest("a, select, input")) b = line.querySelector("[data-open]"); else return;
          if (!b) return;
        }
        if (b.hasAttribute("data-open")) { var d = b.getAttribute("data-open"); st.open = st.open === d ? "" : d; put(); }
        else if (b.hasAttribute("data-set")) choose(st.open, b.getAttribute("data-set"));
        else if (b.hasAttribute("data-tab")) { st.tab = b.getAttribute("data-tab"); st.shown = ROWS; st.stay = {}; put(); }
        else if (b.hasAttribute("data-more")) { st.shown += 50; put(); }
        return;
      }
      if (type === "input") { if (t.hasAttribute("data-find")) { st.find = t.value; st.shown = ROWS; put(); } return; }
      if (t.hasAttribute("data-type")) { if (t.value !== "-") choose(t.getAttribute("data-type"), t.value); return; }
      if (t.hasAttribute("data-only")) st.type = t.value; else if (t.hasAttribute("data-age")) st.age = Number(t.value); else return;
      st.shown = ROWS; put();
    };
    load().catch(function (e) { if (gen === mine) main.innerHTML = ctx.head + '<div class="error">' + esc(e.message) + "</div>"; });
  };
  window.InsightsSenders.speak = function (main) { return main.speakSenders(); };
})();
