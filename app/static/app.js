"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var state = { me: null, page: null, tab: "", range: "7d", domain: "", data: null, seq: 0, fig: "received", counts: {} };
  var charts = [];
  var SLOTS = 8;
  var ROLE_NAMES, RANGE_NAMES, RANGE_SHORT, RANGE_LAST, STATUS_NAMES, LEVEL_NAMES, EVERY_NAMES, WHAT_NAMES, ROLE_PLURAL, regionNames;
  I18n.tables(function () {
    ROLE_NAMES = { admin: tr("Administrator"), domainadmin: tr("Domain admin"), user: tr("Mailbox") };
    RANGE_NAMES = { "24h": tr("24 h"), "7d": tr("7 days"), "30d": tr("30 days"), "90d": tr("90 days"), "6m": tr("6 months"), "1y": tr("1 year") };
    RANGE_SHORT = { "24h": tr("24h"), "7d": tr("7d"), "30d": tr("30d"), "90d": tr("90d"), "6m": tr("6m"), "1y": tr("1y") };
    RANGE_LAST = { "24h": tr("last 24 h"), "7d": tr("last 7 days"), "30d": tr("last 30 days"), "90d": tr("last 90 days"), "6m": tr("last 6 months"), "1y": tr("last year") };
    STATUS_NAMES = { good: tr("OK"), warning: tr("Check"), critical: tr("Problem") };
    LEVEL_NAMES = { all: tr("Warnings and critical"), critical: tr("Critical only") };
    EVERY_NAMES = { instant: tr("Straight away"), hourly: tr("Every hour"), daily: tr("Every day"), weekly: tr("Every week (Sunday)"), monthly: tr("Every month (the 1st)") };
    WHAT_NAMES = { held: tr("Held-back messages only"), all: tr("Also messages moved to Junk") };
    ROLE_PLURAL = { user: tr("Mailboxes"), domainadmin: tr("Domain admins"), admin: tr("Administrators") };
    try { regionNames = new Intl.DisplayNames([I18n.locale], { type: "region" }); } catch (e) { regionNames = null; }
  });
  var phone = window.matchMedia("(max-width: 760px)");

  // ------------------------------------------------------------ formatting
  function site() { return (state.me && state.me.site) || tr("the mail server"); }
  var esc = UI.esc;
  function num(v, digits) {
    if (v == null || v === "" || isNaN(v)) return "–";
    v = Number(v);
    var a = Math.abs(v);
    if (a >= 1e9) return I18n.upTo(v / 1e9, 1) + (I18n.lang === "en" ? "B" : "\u00a0" + tr("B"));
    if (a >= 1e6) return I18n.upTo(v / 1e6, 1) + (I18n.lang === "en" ? "M" : "\u00a0" + tr("M"));
    if (a >= 1e4) return I18n.upTo(v / 1e3, 1) + "k";
    if (a >= 100 || Number.isInteger(v)) return I18n.num(Math.round(v));
    return I18n.upTo(v, digits == null ? 1 : digits);
  }
  // Binary units with one decimal, as mailcow shows them (17 GiB quota = "17.0 GiB", not "18.3 GB").
  function bytes(v) {
    return v == null || isNaN(v) ? "–" : I18n.bytes(v);
  }
  function seconds(v) {
    v = Number(v);
    if (isNaN(v)) return "–";
    if (v === 0) return "0";
    if (v < 1) return Math.round(v * 1000) + " ms";
    if (v < 90) return I18n.fix(v, v < 10 ? 1 : 0) + " s";
    if (v < 5400) return Math.round(v / 60) + " min";
    if (v < 172800) return tr("{n} h", { n: I18n.upTo(v / 3600, 1) });
    return tr("{n} days", { n: Math.round(v / 86400) });
  }
  function fmt(v, unit) {
    if (typeof v === "string" && isNaN(Number(v))) return v;
    if (unit === "bytes") return bytes(v);
    if (unit === "Bps") return bytes(v) + "/s";
    if (unit === "percent") return v == null ? "–" : I18n.pct(num(v, 1));
    if (unit === "s") return seconds(v);
    if (unit === "duration") return seconds(v);
    if (unit === "minutes") return v == null ? "–" : seconds(v * 60);
    return num(v);
  }
  // The value and its unit separately, so tiles can set the unit smaller.
  function split(v, unit) {
    var s = fmt(v, unit), m = s.match(/^(-?[\d.,\u00a0\u202f]*\d[kMB]?)\s*(.*)$/);
    return m ? [m[1], m[2]] : [s, ""];
  }
  function ago(iso) {
    if (!iso) return "";
    var t = Date.parse(iso);
    if (isNaN(t)) return iso;
    var d = (Date.now() - t) / 1000;
    if (d < 60) return tr("just now");
    if (d < 3600) return tr("{n} min ago", { n: Math.round(d / 60) });
    if (d < 86400) return tr("{n} h ago", { n: Math.round(d / 3600) });
    if (d < 86400 * 14) { var days = Math.round(d / 86400); return days === 1 ? tr("yesterday") : tr("{n} days ago", { n: days }); }
    return new Date(t).toLocaleDateString(I18n.locale, { day: "numeric", month: "short", year: "numeric" });
  }
  function absTime(iso) {
    var t = Date.parse(iso);
    return isNaN(t) ? "" : new Date(t).toLocaleString(I18n.locale, { dateStyle: "medium", timeStyle: "short" });
  }
  function country(code) {
    if (!code || code === "unknown" || !/^[A-Z]{2}$/.test(code)) return '<span class="pill">' + tr("unknown") + "</span>";
    var name = code;
    try { name = regionNames ? regionNames.of(code) : code; } catch (e) {}
    var flag = String.fromCodePoint.apply(null, code.split("").map(function (c) { return 127397 + c.charCodeAt(0); }));
    return '<span class="land" title="' + esc(name) + '"><span aria-hidden="true">' + flag + "</span>" + esc(name) + "</span>";
  }
  function seriesColor(i) { return "var(--s" + ((i % SLOTS) + 1) + ")"; }
  // The page's CSP forbids inline style attributes, so widths and swatch colours are
  // written as data attributes and applied through the DOM, which CSP allows.
  function paint(root) {
    Array.prototype.forEach.call(root.querySelectorAll("[data-w]"), function (el) {
      el.style.width = el.getAttribute("data-w") + "%";
      el.removeAttribute("data-w");
    });
    Array.prototype.forEach.call(root.querySelectorAll("[data-c]"), function (el) {
      el.style.background = seriesColor(Number(el.getAttribute("data-c")));
      el.removeAttribute("data-c");
    });
  }

  // ------------------------------------------------------------ tooltip
  var tip = $("tip");
  function showTip(html, x, y) {
    tip.innerHTML = html;
    paint(tip);
    tip.hidden = false;
    var r = tip.getBoundingClientRect();
    var left = x + 14, top = y + 14;
    if (left + r.width > window.innerWidth - 8) left = x - r.width - 14;
    if (top + r.height > window.innerHeight - 8) top = y - r.height - 14;
    tip.style.left = Math.max(8, left) + "px";
    tip.style.top = Math.max(8, top) + "px";
  }
  function hideTip() { tip.hidden = true; }
  var tipOwner = null;
  document.addEventListener("click", function (e) {
    var t = e.target.closest && e.target.closest("[data-tip]");
    if (t && t !== tipOwner) {
      var r = t.getBoundingClientRect();
      showTip(esc(t.getAttribute("data-tip")), r.left, r.bottom - 6);
      tipOwner = t;
    } else {
      hideTip();
      tipOwner = null;
    }
  });
  window.addEventListener("scroll", function () { if (tipOwner) { hideTip(); tipOwner = null; } }, { passive: true });
  document.addEventListener("mouseover", function (e) {
    var t = e.target.closest && e.target.closest("[data-tip]");
    if (t) {
      var r = t.getBoundingClientRect();
      showTip(esc(t.getAttribute("data-tip")), r.left, r.bottom - 6);
    }
  });
  document.addEventListener("mouseout", function (e) {
    if (e.target.closest && e.target.closest("[data-tip]")) hideTip();
  });

  // ------------------------------------------------------------ data
  function api(path) {
    return fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) {
      if (r.status === 401) { location.reload(); throw new Error(tr("signed out")); }
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      }, function () { throw new Error("HTTP " + r.status); });
    });
  }

  // ------------------------------------------------------------ where we are: the page, its tab, the period and the domain
  // Pages had other names until December 2026; links in emails and bookmarks from then still open the right place.
  function fromOld(h) {
    var show = h.show, own = state.me.role === "user", admin = state.me.role === "admin";
    var storage = show === "log" ? "clean/log" : show === "cleanup" ? "clean/auto" : show && show !== "empty" ? "clean/browse" : "clean/tips";
    var to = { mail: "home", storage: storage, threats: own ? "spam/stopped" : "spam/threats", dmarc: own ? "spam/stopped" : "domains/who", quarantine: "spam/held",
      security: own ? "account/safe" : "signins/in", health: admin ? "server/status" : "domains/all", senders: "types", notifications: "emails" }[h.page];
    if (!to) return h;
    h.page = to.split("/")[0];
    h.tab = to.split("/")[1] || "";
    return h;
  }
  function readHash() {
    var h = new URLSearchParams(location.hash.slice(1));
    return fromOld({ page: h.get("view"), tab: h.get("tab"), range: h.get("range"), domain: h.get("domain"), show: h.get("show"), name: h.get("name"), age: h.get("age") });
  }
  // A link from an email that met the sign-in page first: go where it pointed, once, after signing in.
  function resumeLink() {
    var kept = null;
    try { kept = JSON.parse(localStorage.getItem("insights_goto")); localStorage.removeItem("insights_goto"); } catch (e) {}
    if (!location.hash && kept && Date.now() - kept.at < 1800000 && /^#view=/.test(kept.hash)) history.replaceState(null, "", kept.hash);
  }
  function byId(list, id) { return list.filter(function (x) { return x.id === id; })[0]; }
  function pages() { return state.me.menu.filter(function (p) { return p.id !== "-"; }); }
  function page() { return byId(pages(), state.page); }
  function tab() { return byId(page().tabs, state.tab); }
  function viewName() { return state.page + (state.tab ? "/" + state.tab : ""); }
  // Takes over what an address asks for, as far as this visitor has it.
  function take(h) {
    var p = byId(pages(), h.page) || pages()[0], me = state.me;
    state.page = p.id;
    state.tab = p.tabs.length ? (byId(p.tabs, h.tab) || p.tabs[0]).id : "";
    if (me.ranges.indexOf(h.range) >= 0) state.range = h.range;
    state.domain = me.domains.length > 1 && me.domains.indexOf(h.domain) >= 0 ? h.domain : "";
    state.want = h.show ? { show: h.show, name: h.name, age: h.age } : null;     // what a link asks a page to show; used once
  }
  // The address of a page, "spam" or "spam&tab=held", with the period and domain in use.
  function viewLink(to) {
    return "#view=" + to + "&range=" + encodeURIComponent(state.range) + (state.domain ? "&domain=" + encodeURIComponent(state.domain) : "");
  }
  function hasView(to) {
    var p = byId(pages(), to.split("&")[0]), t = /&tab=([a-z]+)/.exec(to);
    return !!p && (!t || !!byId(p.tabs, t[1]));
  }
  function address() { return viewLink(state.page + (state.tab ? "&tab=" + state.tab : "")); }
  function writeHash() {
    history.replaceState(null, "", address());
    try { localStorage.setItem("insights_range", state.range); } catch (e) {}
  }

  // ------------------------------------------------------------ the frame: menu, Find and what is about the visitor
  var ICONS = { home: "home", clean: "clean", spam: "shield", account: "key", emails: "bell", mailboxes: "users", domains: "globe", flow: "mail",
    signins: "key", server: "server", types: "tag" };
  var IN_BAR = 4;     // pages in the bar at the bottom of a phone; the others are behind More
  function iconOf(id) { return UI.icon(id === "emails" && state.me.role === "admin" ? "gear" : ICONS[id]); }
  function frame() {
    var me = state.me;
    $("skip").textContent = tr("Skip to the page");
    $("menu").setAttribute("aria-label", tr("Menu"));
    $("back").href = me.home;
    $("back").innerHTML = UI.icon("back") + "<span>" + esc(tr("Back to {site}", { site: site() })) + "</span>";
    $("back").title = tr("Back to {site}", { site: site() });
    $("who").innerHTML = "<b>" + esc(me.user) + "</b>" + (me.role === "user" ? "" : "<small>" + ROLE_NAMES[me.role] +
      (me.role === "domainadmin" ? ", " + plural(me.domains.length, "domain") : "") + "</small>");
    $("find-btn").hidden = me.role === "user";
    $("find-btn").innerHTML = UI.icon("search") + "<span>" + tr("Find mailbox or domain") + "</span><kbd>/</kbd>";
    $("find-btn").setAttribute("aria-label", tr("Find mailbox or domain"));
    $("theme").setAttribute("aria-label", tr("Light or dark"));
    $("theme").title = tr("Light or dark");
    $("theme").innerHTML = UI.icon("moon") + "<span>" + tr("Light or dark") + "</span>";
    langButton();
    drawMenu();
  }
  function badge(id) {
    var n = state.counts[id];
    if (!n || (id !== "spam" && id !== "types")) return "";
    var text = id === "spam" ? tr("{n} to look at", { n: I18n.num(n) }) : tr("{n} to review", { n: I18n.num(n) });
    return '<span class="n' + (id === "types" ? " quiet" : "") + '" title="' + esc(text) + '"><span aria-hidden="true">' + (n > 999 ? "999+" : n) +
      '</span><span class="visually-hidden">' + esc(text) + "</span></span>";
  }
  function drawMenu() {
    var all = state.me.menu, n = pages(), many = n.length > IN_BAR + 1;
    var later = many ? n.slice(IN_BAR).map(function (p) { return p.id; }) : [];
    $("menu").innerHTML = all.map(function (p) {
      if (p.id === "-") return "<hr>";
      return '<a href="' + esc(viewLink(p.id)) + '" data-page="' + p.id + '"' + (p.id === state.page ? ' aria-current="page"' : "") + (later.indexOf(p.id) >= 0 ? ' class="later"' : "") + ">" +
        iconOf(p.id) + "<span>" + esc(p.title) + "</span>" + badge(p.id) + "</a>";
    }).join("") + (many ? '<button type="button" class="more-btn" id="more"' + (later.indexOf(state.page) >= 0 ? ' aria-current="page"' : "") + ">" + UI.icon("more") + "<span>" + tr("More") + "</span></button>" : "");
  }
  function openMore() {
    UI.side(tr("More"), '<nav class="more-list">' + pages().slice(IN_BAR).map(function (p) {
      return '<a href="' + esc(viewLink(p.id)) + '" data-page="' + p.id + '"' + (p.id === state.page ? ' aria-current="page"' : "") + ">" + iconOf(p.id) + "<span>" + esc(p.title) + "</span>" + badge(p.id) + "</a>";
    }).join("") + "</nav>");
  }
  // The numbers in the menu and on the tabs: at the start, and after something was done about them.
  function counts() {
    api("/insights/api/counts").then(function (c) {
      state.counts = c;
      drawMenu();
      Array.prototype.forEach.call(document.querySelectorAll("#main [data-count]"), function (el) {
        var n = c[el.getAttribute("data-count")];
        el.textContent = n == null ? "" : I18n.num(n);
      });
    }).catch(function () {});       // the menu works without them
  }

  function init() {
    api("/insights/api/me").then(function (me) {
      state.me = me;
      var saved = null;
      try { saved = localStorage.getItem("insights_range"); } catch (e) {}
      state.range = me.ranges.indexOf(saved) >= 0 ? saved : "7d";
      resumeLink();
      take(readHash());
      frame();
      window.addEventListener("hashchange", function () { take(readHash()); UI.closeSide(); if ($("find").open) $("find").close(); load(); });
      document.addEventListener("click", function (e) {
        if (e.target.closest("#more")) return openMore();
        // A link to where we already are: load it again.
        var a = e.target.closest('a[href^="#view="]');
        if (a && !e.metaKey && !e.ctrlKey && a.getAttribute("href") === location.hash) { e.preventDefault(); UI.closeSide(); take(readHash()); load(); }
      });
      $("main").addEventListener("change", function (e) {
        if (e.target.id === "range") state.range = e.target.value;
        else if (e.target.id === "domain") state.domain = e.target.value;
        else return;
        load();
        var again = $(e.target.id);
        if (again) again.focus({ preventScroll: true });
      });
      load();
      counts();
    }).catch(function (e) {
      $("main").innerHTML = '<div class="error">' + esc(e.message) + "</div>";
    });
  }

  // The title of the page with the choices that apply to what is shown, and its tabs.
  function pageHead(between) {
    var p = page(), at = tab() || p, me = state.me, tools = "";
    if (at.domain && me.domains.length > 1) {
      tools += '<select id="domain" aria-label="' + tr("Domain") + '"><option value="">' + (me.role === "admin" ? tr("All domains") : tr("All my domains")) + "</option>" +
        me.domains.map(function (d) { return opt(d, d, state.domain); }).join("") + "</select>";
    }
    if (at.range) tools += '<select id="range" aria-label="' + tr("Time range") + '">' + me.ranges.map(function (r) { return opt(r, RANGE_NAMES[r] || r, state.range); }).join("") + "</select>";
    if (p.grafana) {       // Grafana writes months as "M"
      tools += '<a class="btn small" target="_blank" rel="noopener" href="/insights/grafana/d/' + p.grafana + "?from=now-" + (at.range ? esc(state.range.replace("m", "M")) : "7d") + '&amp;to=now">' +
        (p.id === "server" ? tr("Open Grafana") : tr("More detail in Grafana")) + ' <span aria-hidden="true">↗</span></a>';
    }
    return '<header class="page-head"><div class="words"><h1>' + esc(p.title) + "</h1>" + (p.intro ? "<p>" + esc(p.intro) + "</p>" : "") + "</div>" + (tools ? '<div class="tools">' + tools + "</div>" : "") + "</header>" + (typeof between === "string" ? between : "") +
      (p.tabs.length ? '<nav class="tabs" aria-label="' + esc(p.title) + '">' + p.tabs.map(function (t) {
        var key = p.id + "/" + t.id, n = state.counts[key];
        return '<a href="' + esc(viewLink(p.id + "&tab=" + t.id)) + '"' + (t.id === state.tab ? ' aria-current="page"' : "") + ">" + esc(t.title) + ' <span data-count="' + key + '">' + (n == null ? "" : I18n.num(n)) + "</span></a>";
      }).join("") + "</nav>" : "");
  }
  function opt(value, label, now) { return '<option value="' + esc(value) + '"' + (String(value) === String(now) ? " selected" : "") + ">" + esc(label) + "</option>"; }
  function showTab() {        // the open tab in view when the row of tabs is wider than a phone
    var row = document.querySelector("#main .tabs"), on = row && row.querySelector("[aria-current]");
    if (on) row.scrollLeft = on.offsetLeft - (row.clientWidth - on.offsetWidth) / 2;
  }
  function query() { return "?range=" + encodeURIComponent(state.range) + (state.domain ? "&domain=" + encodeURIComponent(state.domain) : ""); }

  var shown = null;
  function load() {
    var p = page(), at = tab(), main = $("main"), name = viewName(), want = state.want, fresh = shown !== name;
    // Another page or tab starts at its top; a new period or domain keeps the place.
    if (shown && fresh) window.scrollTo(0, 0);
    if (fresh) lists = {};
    var before = shown;
    main.onchange = main.onclick = null;      // those of Emails
    shown = name;
    state.want = null;
    tables = {}; tableNo = 0;
    writeHash();
    drawMenu();
    document.title = (at ? at.title + " · " : "") + p.title + " · Insights";
    $("generated").textContent = "";
    var seq = ++state.seq;
    if (p.id === "clean") {
      charts = [];
      window.InsightsStorage(main, { head: pageHead, tab: state.tab, link: viewLink, api: api, post: post, after: afterStorage, want: want, again: (before || "").split("/")[0] === "clean" });
      return showTab();
    }
    if (p.id === "types") {
      charts = [];
      window.InsightsSenders(main, { head: pageHead(), api: api, post: post, changed: counts });
      return;
    }
    if (p.id === "emails") return renderNotifications();
    if (name === "spam/held") {
      charts = [];
      main.innerHTML = pageHead() + '<div id="qmgr"></div>' + heldTrends();
      showTab();
      bindTrends(seq);
      window.InsightsQuarantine($("qmgr"), { domain: state.domain, api: api, pageSize: 25, show: want && want.show, changed: counts });
      return;
    }
    if (want) lists[name] = { filter: want.show };
    if (fresh) { charts = []; main.innerHTML = pageHead() + '<div class="loading">' + tr("Loading…") + "</div>"; showTab(); }
    main.setAttribute("aria-busy", "true");
    api("/insights/api/view/" + name + query()).then(function (data) {
      if (seq !== state.seq) return;
      state.data = data;
      render(data);
    }).catch(function (e) {
      if (seq !== state.seq) return;
      main.innerHTML = pageHead() + '<div class="error">' + tr("Could not load this view: {message}", { message: esc(e.message) }) + "</div>";
    }).then(function () { if (seq === state.seq) main.removeAttribute("aria-busy"); });
  }

  // Held mail: the trends of the last 30 days below it, asked for when they are opened.
  function heldTrends() { return '<details class="card fold" id="qtrends"><summary>' + tr("The last 30 days") + '</summary><div class="fold-in"></div></details>'; }
  function getTrends() { return api("/insights/api/view/spam/held" + (state.domain ? "?domain=" + encodeURIComponent(state.domain) : "")); }
  function drawTrends(data) {
    var el = $("qtrends") && $("qtrends").querySelector(".fold-in");
    if (!el) return;
    charts = []; tableNo = 0;
    el.innerHTML = "";
    data.sections[0].title = "";      // it is the summary of the fold
    renderSections(el, data);
  }
  function bindTrends(seq) {
    $("qtrends").addEventListener("toggle", function () {
      var el = this.querySelector(".fold-in");
      if (!this.open || el.firstChild) return;
      el.innerHTML = '<div class="loading">' + tr("Loading…") + "</div>";
      getTrends().then(function (data) { if (seq === state.seq) drawTrends(data); }).catch(function (e) { el.innerHTML = '<div class="error">' + esc(e.message) + "</div>"; });
    });
  }

  // ------------------------------------------------------------ Clean up extras
  // The page redraws itself after every click; the mailbox size chart is put back each time.
  var sizeHistory = { range: "1y", data: {} };
  function afterStorage(main) {
    charts = [];
    showTab();
    var el = main.querySelector("#size-history");
    if (!el || !el.offsetParent) return;      // folded away
    var range = sizeHistory.range, d = sizeHistory.data[range];
    el.innerHTML = '<div><div class="card-head"><p class="note">' + tr("Peak size against your quota.") +
      '</p><div class="seg" role="group" aria-label="' + tr("Time range") + '">' +
      state.me.ranges.map(function (r) {
        return '<button type="button" data-hrange="' + r + '" aria-label="' + esc(RANGE_NAMES[r] || r) + '" aria-pressed="' + (r === range) + '">' + esc(RANGE_SHORT[r] || r) + "</button>";
      }).join("") +
      '</div></div><div class="body"></div></div>';
    Array.prototype.forEach.call(el.querySelectorAll("[data-hrange]"), function (b) {
      b.addEventListener("click", function () { sizeHistory.range = b.getAttribute("data-hrange"); afterStorage(main); });
    });
    var body = el.querySelector(".body");
    if (d) {
      timeseries(body, { kind: "lines", unit: "bytes", fit: true, title: tr("Mailbox size"), series: d.series }, d);
      paint(body);
      drawCharts();
      return;
    }
    body.innerHTML = '<div class="empty">' + tr("Loading…") + "</div>";
    api("/insights/api/mailbox?mailbox=" + encodeURIComponent(state.me.user) + "&range=" + range).then(function (got) {
      sizeHistory.data[range] = got;
      setTimeout(function () { delete sizeHistory.data[range]; }, 300000);
      if (viewName() === "clean/tips" && sizeHistory.range === range) afterStorage(main);
    }).catch(function (e) { body.innerHTML = '<div class="error">' + esc(e.message) + "</div>"; });
  }

  // ------------------------------------------------------------ rendering
  function render(data) {
    var main = $("main");
    charts = []; tableNo = 0;
    main.innerHTML = pageHead();
    showTab();
    renderSections(main, data);
  }

  function renderSections(main, data) {
    data.sections.forEach(function (sec) {
      var s = document.createElement("section");
      s.className = "section";
      s.innerHTML = (sec.title ? '<div class="section-head"><h2>' + esc(sec.title) + "</h2>" +
        (sec.link && hasView(sec.link.view) ? '<a class="see" href="' + esc(viewLink(sec.link.view)) + '">' + esc(sec.link.text) + " →</a>" : "") + "</div>" : "") +
        (sec.note ? '<p class="section-note">' + esc(sec.note) + "</p>" : "");
      var grid = document.createElement("div");
      grid.className = "grid";
      sec.panels.forEach(function (p) { grid.appendChild(panel(p, data)); });
      s.appendChild(grid);
      main.appendChild(s);
    });
    drawCharts();
    paint(main);
    $("generated").textContent = tr("Updated {time} · times shown in your local time zone", { time: clock(data.generated) });
  }
  function clock(t) { return new Date(t * 1000).toLocaleTimeString(I18n.locale, { timeStyle: "short" }); }

  // Panels that are a whole card of their own: they fill the element given to them.
  var OWN = {
    stats: function (el, p) { el.innerHTML = '<div class="stats">' + p.items.map(statTile).join("") + "</div>"; },
    home: homePanel, size: sizePanel, numbers: numbersPanel, boxes: boxesPanel, domains: domainsPanel, lines: linesPanel, steps: stepsPanel
  };
  function panel(p, data) {
    var el = document.createElement("div");
    el.className = p.size || "full";
    if (OWN[p.type] && !p.error) { OWN[p.type](el, p, data); return el; }
    var card = document.createElement("div");
    card.className = "card";
    card.innerHTML = (p.title ? "<h3>" + esc(p.title) + "</h3>" : "") + (p.note ? '<p class="note">' + esc(p.note) + "</p>" : "");
    var body = document.createElement("div");
    body.className = "body";
    card.appendChild(body);
    el.appendChild(card);
    if (p.error) {
      body.innerHTML = '<div class="error">' + tr("This panel could not be loaded.") + "</div>";
      return el;
    }
    // A panel with its own start and step (e.g. 90-day quota history) keeps its own time axis.
    if (p.type === "timeseries") timeseries(body, p, p.step ? p : data);
    else if (p.type === "table") table(body, p);
    else if (p.type === "bars") hbars(body, p);
    else if (p.type === "guide") {
      card.classList.add("guide");
      body.innerHTML = "<ul>" + p.items.map(function (parts) {
        return "<li>" + parts.map(function (x) { return x[1] ? "<b>" + esc(x[0]) + "</b>" : esc(x[0]); }).join("") + "</li>";
      }).join("") + "</ul>";
    }
    else if (p.type === "heatmap") heatmap(body, p);
    return el;
  }

  function statTile(it) {
    var parts = split(it.value, it.unit);
    return '<div class="stat"><div class="label">' + esc(it.label) +
      (it.hint ? ' <span class="info" tabindex="0" data-tip="' + esc(it.hint) + '" aria-label="' + esc(it.hint) + '">i</span>' : "") +
      '</div><div class="value">' + esc(parts[0]) + (parts[1] ? "<small>" + esc(parts[1]) + "</small>" : "") + "</div>" +
      (it.status ? '<span class="status ' + it.status + '">' + STATUS_NAMES[it.status] + "</span>" : "") + "</div>";
  }

  // ------------------------------------------------------------ Home
  var LEVEL_TEXT, LEVEL_CLASS = { critical: "bad", warning: "warn", info: "tipped" };
  I18n.tables(function () {
    LEVEL_TEXT = { critical: tr("Now"), warning: tr("Soon"), info: tr("Tip") };
  });
  function todoItem(kind, icon, level, it, href) {
    return '<li><span class="dot ' + kind + '" title="' + esc(level) + '">' + icon + '<span class="visually-hidden">' + esc(level) + ':</span></span><div class="what"><h3>' + esc(it.title) + "</h3>" +
      (it.detail ? "<p>" + esc(it.detail) + "</p>" : "") + "</div>" + (href ? '<a class="btn small"' + (/^https:/.test(href) ? ' target="_blank" rel="noopener"' : "") + ' href="' + esc(href) + '">' + esc(it.action) + "</a>" : "") + "</li>";
  }
  function homePanel(el, p, data) {
    var own = state.me.role === "user", n = p.todo.length;
    var h = document.querySelector("#main .page-head h1"), sub = h.nextElementSibling;
    h.textContent = n ? (own ? (n === 1 ? tr("1 thing for you to look at") : tr("{n} things for you to look at", { n: n })) :
      n === 1 ? tr("1 thing needs attention") : tr("{n} things need attention", { n: n })) :
      p.unknown ? tr("Nothing found so far") : own ? tr("Nothing needs you") : tr("Nothing needs attention");
    if (!sub) { sub = document.createElement("p"); h.parentNode.appendChild(sub); }
    sub.textContent = (p.unknown ? tr("Some checks gave no answer just now, so this may not be everything.") + " " : "") + tr("Checked at {time}.", { time: clock(data.generated) });
    el.innerHTML = '<div class="card flush">' + (n ? '<ul class="todo">' + p.todo.map(function (it) {
      var href = it.url || (hasView(it.link || it.view) ? viewLink(it.link || it.view) : "");
      return todoItem(LEVEL_CLASS[it.level], it.level === "critical" ? UI.icon("alert") : iconOf(it.view.split("&")[0]), LEVEL_TEXT[it.level], it, href);
    }).join("") + "</ul>" : p.unknown ? "" : '<div class="calm"><span class="dot good">' + UI.icon("check") + "</span><p>" + tr("Nothing needs your attention right now.") + "</p></div>") +
      (p.fine.length ? '<ul class="oks" aria-label="' + tr("Checked and fine") + '">' + p.fine.map(function (x) {
        return "<li>" + UI.icon("check") + (hasView(x.link) ? '<a href="' + esc(viewLink(x.link)) + '">' + esc(x.text) + "</a>" : "<span>" + esc(x.text) + "</span>") + "</li>";
      }).join("") + "</ul>" : "") + "</div>";
  }
  function meter(used, quota) {
    var pct = quota ? 100 * used / quota : 0;
    return '<div class="meter ' + (pct >= 95 ? "critical" : pct >= 80 ? "warning" : "") + '"><span data-w="' + Math.min(100, pct).toFixed(1) + '"></span></div>';
  }
  function sizePanel(el, p) {
    var z = p.box;
    if (!z) { el.hidden = true; return; }
    el.innerHTML = '<div class="card sized"><div><span class="big">' + bytes(z.used) + "</span> " + (z.quota ? tr("of {quota} used", { quota: bytes(z.quota) }) : tr("used, without a limit")) + "</div><div>" +
      (z.quota ? meter(z.used, z.quota) : "") + "<p>" + (z.when ? esc(tr("At this pace it is full in {when}.", { when: z.when })) + " " : "") + plural(z.messages, "message") + '. <a href="' + esc(viewLink("clean")) + '">' + tr("Clean up") + "</a></p></div></div>";
  }
  function numbersPanel(el, p, data) {
    el.innerHTML = '<div class="card flush"><h2 class="in-card">' + tr("In numbers") + ' <small>' + esc(RANGE_LAST[state.range]) + '</small></h2><div class="figs" role="group" aria-label="' + tr("Choose what the chart shows") + '">' + p.items.map(function (x) {
      return '<button type="button" data-fig="' + x.id + '"><span>' + esc(x.label) + "</span><b>" + (x.value == null ? "–" : num(x.value)) + "</b></button>";
    }).join("") + '</div><div class="body"></div><p class="further"></p></div>';
    var body = el.querySelector(".body");
    function draw() {
      var x = byId(p.items, state.fig) || p.items[0];
      Array.prototype.forEach.call(el.querySelectorAll("[data-fig]"), function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-fig") === x.id ? "true" : "false"); });
      charts = charts.filter(function (c) { return !body.contains(c.el); });
      body.innerHTML = "";
      if (!x.values) body.innerHTML = '<div class="error">' + tr("This panel could not be loaded.") + "</div>";
      else timeseries(body, { kind: "bars", title: x.label, one: true, series: [{ name: x.label, values: x.values }] }, data);
      el.querySelector(".further").innerHTML = x.link && hasView(x.link) ? '<a href="' + esc(viewLink(x.link)) + '">' + tr("More about this") + "</a>" : "";
      charts.forEach(function (c) { if (body.contains(c.el) && c.el.isConnected) drawChart(c); });
    }
    el.addEventListener("click", function (e) {
      var b = e.target.closest("[data-fig]");
      if (b) { state.fig = b.getAttribute("data-fig"); draw(); }
    });
    draw();
  }

  function stepsPanel(el, p) {
    el.innerHTML = '<div class="card flush"><h2 class="in-card">' + esc(p.title) + ' <small>' + tr("{done} of {steps} done", { done: p.items.filter(function (x) { return x.done; }).length, steps: p.items.length }) + '</small></h2><ul class="todo">' + p.items.map(function (x) {
      return todoItem(x.done ? "good" : "warn", UI.icon(x.done ? "check" : "key"), x.done ? tr("Done") : tr("To do"), x.done ? { title: x.title } : { title: x.todo || x.title, detail: x.detail, action: x.action }, x.done ? "" : x.url);
    }).join("") + "</ul></div>";
  }
  // One line per thing that must work, with its state in words.
  function linesPanel(el, p) {
    el.innerHTML = '<div class="card flush"><ul class="lines">' + p.items.map(function (x) {
      var name = x.link && hasView(x.link) ? '<a href="' + esc(viewLink(x.link)) + '">' + esc(x.title) + "</a>" : esc(x.title);
      return "<li><div><b>" + name + "</b><p>" + esc(x.detail) + "</p></div>" + (x.state === "unknown" ? '<span class="st">' + esc(x.value) + "</span>" : UI.state(x.value, x.state)) + "</li>";
    }).join("") + "</ul></div>";
  }

  // ------------------------------------------------------------ lists of mailboxes and domains
  // A table with filters, a search field and sorting, where every row opens the panel about it.
  // o: name, rows, id(row), open(row), filters [[key, label, test]], search, columns [{key, label, cls, sort(row), html(row)}], sort [key, direction], none(filter)
  var lists = {}, PAGE = 25;
  function list(el, o) {
    var st = lists[o.name] = Object.assign({ filter: "", find: "", sort: o.sort, rows: PAGE }, lists[o.name]);
    if (!o.filters.some(function (f) { return f[0] === st.filter; })) st.filter = "";
    el.innerHTML = '<div class="card flush"><div class="chips">' + '<div class="chip-row" role="group" aria-label="' + tr("Show") + '"></div><input type="search" class="look" placeholder="' + esc(o.search) + '" aria-label="' + esc(o.search) + '" value="' + esc(st.find) + '"></div><div class="rows"></div></div>';
    var row = el.querySelector(".chip-row"), body = el.querySelector(".rows");
    function draw() {
      var f = o.filters.filter(function (x) { return x[0] === st.filter; })[0], col = o.columns.filter(function (c) { return c.key === st.sort[0]; })[0] || o.columns[0];
      row.innerHTML = o.filters.map(function (x) {
        var n = o.rows.filter(x[2]).length;
        return '<button type="button" class="chip-btn" data-filter="' + x[0] + '" aria-pressed="' + (x === f) + '">' + esc(x[1]) + " <span>" + n + "</span></button>";
      }).join("");
      var found = o.rows.filter(f[2]).filter(function (r) { return o.id(r).indexOf(st.find.trim().toLowerCase()) >= 0; });
      found.sort(function (a, b) {
        var x = col.sort(a), y = col.sort(b), c = x == null || x === "" ? 1 : y == null || y === "" ? -1 : (typeof x === "number" ? x - y : String(x).localeCompare(String(y))) * st.sort[1];
        return c || o.id(a).localeCompare(o.id(b));
      });
      if (!found.length) { body.innerHTML = '<div class="empty">' + (st.find.trim() ? tr("Nothing matches") : o.none(st.filter)) + "</div>"; return; }
      body.innerHTML = '<div class="scroll"><table class="listed"><thead><tr>' + o.columns.map(function (c) {
        var on = c === col;
        return '<th scope="col" class="' + (c.cls || "") + '"' + (on ? ' aria-sort="' + (st.sort[1] > 0 ? "ascending" : "descending") + '"' : "") + '><button type="button" data-by="' + c.key + '">' + esc(c.label) + "</button></th>";
      }).join("") + "</tr></thead><tbody>" + found.slice(0, st.rows).map(function (r) {
        return '<tr data-id="' + esc(o.id(r)) + '">' + o.columns.map(function (c) { return '<td class="' + (c.cls || "") + '">' + c.html(r) + "</td>"; }).join("") + "</tr>";
      }).join("") + "</tbody></table></div>" + (found.length > st.rows ? '<button type="button" class="more" data-more>' + tr("Show {n} more", { n: found.length - st.rows }) + "</button>" : "");
      paint(body);
    }
    el.addEventListener("input", function (e) { if (e.target.classList.contains("look")) { st.find = e.target.value; st.rows = PAGE; draw(); } });
    el.addEventListener("click", function (e) {
      var b = e.target.closest("[data-filter]"), by = e.target.closest("[data-by]"), line = e.target.closest("tr[data-id]"), again = "";
      if (b) { st.filter = b.getAttribute("data-filter"); st.rows = PAGE; again = '[data-filter="' + st.filter + '"]'; }
      else if (by) {
        var k = by.getAttribute("data-by"), c = o.columns.filter(function (x) { return x.key === k; })[0];
        st.sort = [k, st.sort[0] === k ? -st.sort[1] : c.first || 1];
        again = '[data-by="' + k + '"]';
      }
      else if (e.target.closest("[data-more]")) st.rows += 100;
      else { if (line && !e.target.closest("[data-tip]")) o.open(line.getAttribute("data-id")); return; }
      draw();
      var next = again && el.querySelector(again);
      if (next) next.focus({ preventScroll: true });
    });
    draw();
  }
  function opener(text) { return '<button type="button" class="slink">' + esc(text).replace("@", "<wbr>@") + "</button>"; }
  function days(epoch) { return epoch ? (Date.now() / 1000 - epoch) / 86400 : Infinity; }
  function protection(r) {
    if (!r.tfa && !r.passkey) return UI.state(tr("Only a password"), "warning");
    return UI.state(r.tfa && r.passkey ? tr("Two-factor, passkey") : r.tfa ? tr("Two-factor") : tr("Passkey"), "good");
  }
  function boxesPanel(el, p) {
    list(el, { name: "mailboxes/all", rows: p.rows, id: function (r) { return r.mailbox; }, open: boxPanel, search: tr("Find a mailbox"), sort: ["pct", -1],
      filters: [["", tr("All"), function () { return true; }], ["full", tr("80% full or more"), function (r) { return r.pct >= 80; }],
        ["pw", tr("Only a password"), function (r) { return !r.tfa && !r.passkey; }], ["aged", tr("Old password"), function (r) { return r.aged; }],
        ["unused", tr("Not used for 90 days"), function (r) { return days(r.last) > 90; }], ["forwards", tr("Forwards elsewhere"), function (r) { return r.forwards.length > 0; }],
        ["tidy", tr("Regular cleanup"), function (r) { return !!r.cleanup; }]],
      none: function (f) { return f === "forwards" ? tr("No mailbox sends copies of its mail to another server.") : tr("None"); },
      columns: [
        { key: "mailbox", label: tr("Mailbox"), sort: function (r) { return r.mailbox; }, html: function (r) { return opener(r.mailbox); } },
        { key: "pct", label: tr("Space"), first: -1, sort: function (r) { return r.pct; }, html: function (r) {
          return (r.pct == null ? "" : '<span class="pct ' + (r.pct >= 95 ? "critical" : r.pct >= 80 ? "warning" : "") + '"><b>' + I18n.pct(num(r.pct, 0)) + '</b><span class="mini"><span data-w="' + Math.min(100, r.pct) + '"></span></span></span>') +
            '<small class="sub">' + (r.quota ? tr("{used} of {quota}", { used: bytes(r.used), quota: bytes(r.quota) }) : bytes(r.used)) + "</small>"; } },
        { key: "messages", label: tr("Messages"), cls: "num wide", first: -1, sort: function (r) { return r.messages; }, html: function (r) { return num(r.messages); } },
        { key: "safe", label: tr("Protection"), cls: "mid", sort: function (r) { return (r.tfa ? 2 : 0) + (r.passkey ? 1 : 0); }, html: protection },
        { key: "last", label: tr("Last sign-in"), cls: "wide", first: -1, sort: function (r) { return r.last || null; }, html: function (r) { return '<span title="' + esc(absTime(isoOf(r.last))) + '">' + (r.last ? esc(ago(isoOf(r.last))) : tr("Not in the logs")) + "</span>"; } },
        { key: "held", label: tr("Held"), cls: "num wide", first: -1, sort: function (r) { return r.held; }, html: function (r) { return r.held ? num(r.held) : ""; } }
      ] });
  }

  var CHECKS, ISSUES;
  I18n.tables(function () {
    CHECKS = { ok: tr("In order"), problem: tr("To fix"), warning: tr("Could be better"), info: tr("Optional") };
    ISSUES = { problem: { MX: tr("Mail goes elsewhere"), SPF: tr("SPF is wrong or missing"), DKIM: tr("DKIM is wrong or missing"), DMARC: tr("DMARC missing") },
      warning: { SPF: tr("SPF is too soft"), DMARC: tr("DMARC only reports") } };
  });
  function checkMark(name, c) {
    if (!c) return '<span class="ic" data-tip="' + esc(name + ": " + tr("Not checked yet")) + '">–</span>';
    var text = name + ": " + CHECKS[c.status] + (c.detail ? ", " + c.detail : "");
    return '<span class="ic ' + c.status + '" role="img" aria-label="' + esc(text) + '" data-tip="' + esc(text) + '">' + (c.status === "info" ? "–" : UI.icon({ ok: "check", warning: "alert", problem: "bad" }[c.status])) + "</span>";
  }
  function worst(r, names) {      // 2 something to fix, 1 something could be better, 0 in order, -1 never checked
    var all = names.map(function (c) { return (r.checks[c] || {}).status; });
    return all.indexOf("problem") >= 0 ? 2 : all.indexOf("warning") >= 0 ? 1 : all.some(Boolean) ? 0 : -1;
  }
  function issueText(name, status) { return (ISSUES[status] || {})[name] || name + ": " + CHECKS[status]; }
  function domainState(r, names) {
    var w = worst(r, names);
    if (w < 0) return '<span class="st">' + tr("Not checked yet") + "</span>";
    if (!w) return '<span class="st plain">' + tr("In order") + "</span>";
    return UI.state(names.filter(function (c) { return /problem|warning/.test((r.checks[c] || {}).status); }).sort(function (a, b) { return r.checks[a].status < r.checks[b].status ? -1 : 1; })
      .map(function (c) { return issueText(c, r.checks[c].status); }).join(", "), w === 2 ? "critical" : "warning");
  }
  function domainsPanel(el, p) {
    var names = p.checks;
    function count(key) { return function (r) { return r[key] == null ? "–" : num(r[key]); }; }
    list(el, { name: "domains/all", rows: p.rows, id: function (r) { return r.domain; }, open: domainPanel, search: tr("Find a domain"), sort: ["state", -1],
      filters: [["", tr("All"), function () { return true; }], ["fix", tr("To fix"), function (r) { return worst(r, names) === 2; }], ["better", tr("Could be better"), function (r) { return worst(r, names) === 1; }],
        ["fine", tr("In order"), function (r) { return worst(r, names) === 0; }]],
      none: function () { return tr("None"); },
      columns: [
        { key: "domain", label: tr("Domain"), sort: function (r) { return r.domain; }, html: function (r) { return opener(r.domain); } },
        { key: "state", label: tr("Status"), first: -1, sort: function (r) { return worst(r, names) * 1e6 + (r.failed || 0); }, html: function (r) { return domainState(r, names); } }
      ].concat(names.map(function (c) {
        return { key: c, label: c, cls: "mark mid", sort: function (r) { return ["problem", "warning", "info", "ok"].indexOf((r.checks[c] || {}).status); }, html: function (r) { return checkMark(c, r.checks[c]); } };
      }), [
        { key: "mailboxes", label: tr("Mailboxes"), cls: "num wide", first: -1, sort: function (r) { return r.mailboxes; }, html: count("mailboxes") },
        { key: "sent", label: tr("Sent in its name"), cls: "num wide", first: -1, sort: function (r) { return r.sent; }, html: count("sent") },
        { key: "failed", label: tr("Failed"), cls: "num wide", first: -1, sort: function (r) { return r.failed; }, html: function (r) { return '<span class="' + (r.failed > 5 ? "st critical" : "") + '">' + count("failed")(r) + "</span>"; } }
      ]) });
    el.insertAdjacentHTML("beforeend", '<p class="under-card">' + tr("DNS is checked every hour. Open a domain to see its records and what to change. The last two columns count what other servers reported in the past 7 days.") + "</p>");
  }

  // ------------------------------------------------------------ everything about one mailbox or domain, in the panel at the side
  function kv(name, text, value) { return '<li><div><b>' + esc(name) + "</b>" + (text ? "<p>" + esc(text) + "</p>" : "") + "</div><div>" + value + "</div></li>"; }
  function yes(on, good, bad) { return on ? UI.state(good, "good") : '<span class="st plain">' + esc(bad) + "</span>"; }
  var open = null;        // {kind, id, range}: what the panel shows, to draw it again in another language
  function forget() { open = null; charts = charts.filter(function (c) { return c.el.isConnected && !$("side").contains(c.el); }); }
  function getBox(box, range) { return api("/insights/api/mailbox?about=1&mailbox=" + encodeURIComponent(box) + "&range=" + encodeURIComponent(range)); }
  function boxPanel(box) {
    var body = UI.side(box, '<div class="loading">' + tr("Loading…") + "</div>", forget), range = "90d";
    open = { kind: "box", id: box, range: range };
    getBox(box, range).then(function (d) { if (open && open.id === box) drawBox(body, d); }).catch(function (e) { body.innerHTML = '<div class="error">' + esc(e.message) + "</div>"; });
  }
  function drawBox(body, d) {
    var a = d.about, h = "";
    if (a) {
      h = "<p>" + (a.last ? tr("Last sign-in {when}", { when: ago(isoOf(a.last)) }) : tr("No sign-in in the logs")) + "</p><h3>" + tr("Space") + "</h3>" + (a.quota ? meter(a.used, a.quota) : "") +
        "<p>" + (a.quota ? tr("{used} of {quota}", { used: bytes(a.used), quota: bytes(a.quota) }) + " (" + I18n.pct(num(a.pct, 0)) + ")" : bytes(a.used)) + ", " + plural(a.messages, "message") + "." +
        (a.when ? " " + esc(tr("At this pace it is full in {when}.", { when: a.when })) : "") + "</p>";
    }
    h += '<div class="side-chart"><div class="card-head"><h3>' + tr("Size over time") + '</h3><select data-size-range aria-label="' + tr("Time range") + '">' + state.me.ranges.map(function (r) { return opt(r, RANGE_NAMES[r] || r, open.range); }).join("") + '</select></div><div class="body"></div></div>';
    if (a) {
      h += "<h3>" + tr("Protection") + '</h3><ul class="lines">' + kv(tr("Two-factor login"), "", a.tfa ? UI.state(tr("On"), "good") : UI.state(tr("Off"), "warning")) + kv(tr("Passkey"), "", yes(a.passkey, tr("Added"), tr("None"))) +
        (a.local ? kv(tr("Password changed"), "", a.password ? (a.aged ? UI.state(ago(isoOf(a.password)), "warning") : esc(ago(isoOf(a.password)))) : tr("Not on record")) + kv(tr("Recovery address"), "", yes(a.recovery, tr("Added"), tr("None"))) :
          kv(tr("Password"), tr("Signs in through another service, which looks after the password."), "")) +
        kv(tr("App passwords"), "", num(a.apps)) + kv(tr("Forwards elsewhere"), a.forwards.join(", "), a.forwards.length ? UI.state(num(a.forwards.length), "warning") : '<span class="st plain">' + tr("None") + "</span>") + "</ul>" +
        "<h3>" + tr("Sign-ins, last 30 days") + "</h3>" + (a.signins == null ? '<p class="error">' + tr("This panel could not be loaded.") + "</p>" : a.signins.length ? '<ul class="lines">' + a.signins.map(function (x) {
          return '<li><div><b>' + country(x.country) + "</b><p>" + esc([x.network, x.with].filter(Boolean).join(", ")) + "</p></div><div>" + num(x.n) + '<small class="sub">' + esc(ago(x.last)) + "</small></div></li>";
        }).join("") + "</ul>" : "<p>" + tr("Nobody has signed in.") + "</p>") + '<ul class="lines">' + kv(tr("Failed attempts"), tr("Tries with a wrong password, by anyone"), num(a.failed)) + "</ul>" +
        "<h3>" + tr("Mail") + '</h3><ul class="lines">' + kv(tr("Held now"), "", a.held ? '<a href="' + esc(viewLink("spam&tab=held")) + '">' + plural(a.held, "message") + "</a>" : tr("None")) +
        kv(tr("Regular cleanup"), "", esc(a.cleanup || tr("Off"))) + "</ul>";
    }
    body.innerHTML = h;
    function chart(d) {
      var el = body.querySelector(".side-chart .body");
      el.innerHTML = "";
      charts = charts.filter(function (c) { return c.el.isConnected; });
      timeseries(el, { kind: "lines", unit: "bytes", fit: true, title: d.mailbox, series: d.series }, d);
      paint(body);
      charts.forEach(function (c) { if (el.contains(c.el)) drawChart(c); });
    }
    chart(d);
    body.querySelector("[data-size-range]").addEventListener("change", function () {
      var range = open.range = this.value;
      api("/insights/api/mailbox?mailbox=" + encodeURIComponent(d.mailbox) + "&range=" + encodeURIComponent(range)).then(function (got) { if (open && open.range === range) chart(got); }).catch(function (e) { UI.note(e.message, true); });
    });
  }
  function getDomain(d) { return api("/insights/api/domain?domain=" + encodeURIComponent(d)); }
  function domainPanel(domain) {
    var body = UI.side(domain, '<div class="loading">' + tr("Loading…") + "</div>", forget);
    open = { kind: "domain", id: domain };
    getDomain(domain).then(function (d) { if (open && open.id === domain) drawDomain(body, d); }).catch(function (e) { body.innerHTML = '<div class="error">' + esc(e.message) + "</div>"; });
  }
  function drawDomain(body, d) {
    var who = "domains&tab=who&range=" + encodeURIComponent(state.range) + (state.me.domains.length > 1 ? "&domain=" + encodeURIComponent(d.domain) : "");
    body.innerHTML = "<p>" + plural(d.mailboxes, "mailbox", "mailboxes") + "</p>" + d.fixes.map(function (f, i) {
      return '<div class="fix"><h3>' + esc(issueText(f.check, f.status)) + "</h3><p>" + esc(f.text) + "</p>" + (f.value ? "<dl><dt>" + tr("Type") + "</dt><dd><code>" + esc(f.type) + "</code></dd><dt>" + tr("Name") + "</dt><dd><code>" + esc(f.name) +
        "</code></dd><dt>" + tr("Value") + "</dt><dd><code>" + esc(f.value) + '</code></dd></dl><button type="button" class="btn small primary" data-copy="' + i + '">' + tr("Copy the value") + "</button>" : "") + "</div>";
    }).join("") + "<h3>" + tr("DNS records") + '</h3><ul class="lines">' + d.names.map(function (c) {
      var x = d.checks[c];
      return kv(c, x ? x.detail : "", !x ? '<span class="st">' + tr("Not checked yet") + "</span>" : x.status === "info" ? '<span class="st plain">' + CHECKS.info + "</span>" : UI.state(CHECKS[x.status], x.status === "ok" ? "good" : x.status === "problem" ? "critical" : "warning"));
    }).join("") + "</ul><h3>" + tr("Mail in its name, last 7 days") + '</h3><ul class="lines">' + kv(tr("Reported by other servers"), "", num(d.sent)) + kv(tr("Failed the check"), "", d.failed > 5 ? UI.state(num(d.failed), "critical") : num(d.failed)) +
      '</ul><p><a href="#view=' + esc(who) + '">' + tr("See who sends as this domain") + "</a></p>";
    body.addEventListener("click", function (e) {
      var b = e.target.closest("[data-copy]");
      if (!b) return;
      var text = d.fixes[Number(b.getAttribute("data-copy"))].value;
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () { b.textContent = tr("Copied"); }).catch(function () {
        var at = document.createRange();
        at.selectNodeContents(b.parentNode.querySelector("dl dd:last-child code"));
        getSelection().removeAllRanges();
        getSelection().addRange(at);
        b.textContent = tr("Selected; copy it with your keyboard");
      });
    });
  }

  // ------------------------------------------------------------ Find: a mailbox, a domain or a page (administrators and domain admins)
  var found = [], at = 0, known = null, WORDS;
  I18n.tables(function () {
    WORDS = { "spam/held": tr("Quarantine"), "spam/threats": tr("Phishing and viruses"), "domains/all": tr("DNS records"), "domains/who": tr("DMARC reports"), "signins/blocked": tr("Banned addresses"),
      "flow/delivery": tr("Bounces and delays"), "server/status": tr("Certificate and blocklists"), "server/services": tr("Containers"), "server/load": tr("Disk and memory"), "mailboxes/growth": tr("Quota over time") };
  });
  function places() {
    var out = [];
    pages().forEach(function (p) {
      out.push({ text: p.title, kind: tr("Page"), icon: iconOf(p.id), to: p.id });
      p.tabs.forEach(function (t) {
        out.push({ text: p.title + ", " + t.title, more: WORDS[p.id + "/" + t.id] || "", kind: WORDS[p.id + "/" + t.id] || tr("Page"), icon: iconOf(p.id), to: p.id + "&tab=" + t.id, sub: true });
      });
    });
    return out;
  }
  function openFind() {
    var d = $("find");
    if (d.open || state.me.role === "user") return;
    d.innerHTML = '<input type="search" id="find-q" role="combobox" aria-expanded="true" aria-controls="find-hits" aria-autocomplete="list" autocomplete="off" spellcheck="false" placeholder="' + tr("Find mailbox or domain") + '" aria-label="' + tr("Find mailbox or domain") + '"><div class="hits" id="find-hits" role="listbox" aria-label="' + tr("Found") + '"></div>';
    d.showModal();
    drawHits();
    api("/insights/api/find").then(function (got) { known = got; if (d.open) drawHits(); }).catch(function (e) { UI.note(e.message, true); });
  }
  function drawHits() {
    var q = $("find-q").value.trim().toLowerCase(), all = places();
    ((known || {}).mailboxes || []).forEach(function (m) { all.push({ text: m, kind: tr("Mailbox"), icon: UI.icon("users"), box: m }); });
    ((known || {}).domains || []).forEach(function (m) { all.push({ text: m, kind: tr("Domain"), icon: UI.icon("globe"), domain: m }); });
    // Mailboxes and domains that start with it first, then pages with a word that does, then the rest of the mailboxes.
    all.forEach(function (x) {
      var i = x.to ? (" " + x.text + " " + (x.more || "")).toLowerCase().replace(/[,/(-]/g, " ").indexOf(" " + q) : x.text.toLowerCase().indexOf(q);
      x.rank = !q ? (x.sub ? -1 : 0) : i < 0 ? -1 : x.to ? 1 : i ? 2 : 0;
    });
    found = all.filter(function (x) { return x.rank >= 0; }).sort(function (a, b) { return a.rank - b.rank; }).slice(0, q ? 14 : 12);
    at = 0;
    $("find-hits").innerHTML = found.map(function (x, i) {
      return '<div class="hit" role="option" id="hit-' + i + '" data-hit="' + i + '">' + x.icon + "<span>" + esc(x.text) + "</span><small>" + esc(x.kind) + "</small></div>";
    }).join("") || '<p class="empty">' + (known ? tr("Nothing matches") : tr("Loading…")) + "</p>";
    markHit();
  }
  function markHit() {
    Array.prototype.forEach.call($("find-hits").children, function (x, i) { x.setAttribute("aria-selected", i === at ? "true" : "false"); if (i === at && x.scrollIntoView) x.scrollIntoView({ block: "nearest" }); });
    $("find-q").setAttribute("aria-activedescendant", found.length ? "hit-" + at : "");
  }
  function openHit(x) {
    if (!x) return;
    $("find").close();
    if (x.box) boxPanel(x.box);
    else if (x.domain) domainPanel(x.domain);
    else location.hash = viewLink(x.to);
  }
  $("find-btn").addEventListener("click", openFind);
  $("find").addEventListener("input", drawHits);
  $("find").addEventListener("click", function (e) { var b = e.target.closest("[data-hit]"); if (b) openHit(found[Number(b.getAttribute("data-hit"))]); });
  $("find").addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); return openHit(found[at]); }
    var step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step || !found.length) return;
    e.preventDefault();
    at = (at + step + found.length) % found.length;
    markHit();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || !state.me || e.target.closest("input, select, textarea, dialog")) return;
    if (state.me.role === "user") return;
    e.preventDefault();
    openFind();
  });

  function hbars(body, p) {
    if (!p.items.length) { body.innerHTML = '<div class="empty">' + tr("Nothing in this period") + "</div>"; return; }
    var max = Math.max.apply(null, p.items.map(function (i) { return i.value; })) || 1;
    body.innerHTML = '<div class="hbars">' + p.items.map(function (i) {
      return '<div class="hbar"><span class="name" title="' + esc(i.hint || i.label) + '">' + (i.cc ? country(i.cc) : esc(i.label || tr("(empty)"))) +
        '</span><span class="num">' + num(i.value) + '</span><div class="track"><span data-w="' +
        Math.max(0.6, 100 * i.value / max).toFixed(1) + '"></span></div></div>';
    }).join("") + "</div>";
  }

  // ------------------------------------------------------------ tables
  var PILLS = { known_user: 1, own_server: 1, result: 1, spf: 1, dkim: 1, status: 1, disposition: 1 };
  var WRAP = { reason: 1, why: 1, as_name: 1, accounts: 1, fix: 1, cause: 1, from: 1, detail: 1, subject: 1 };
  function until(epoch) {
    var d = epoch - Date.now() / 1000;
    if (d <= 0) return tr("any moment");
    return tr("in {time}", { time: seconds(d) });
  }
  function isoOf(epoch) { return epoch ? new Date(epoch * 1000).toISOString() : ""; }
  var CHECK_CLASS = { ok: "pass", problem: "fail", warning: "yes", info: "" };
  var CHECK_TEXT;
  I18n.tables(function () {
    CHECK_TEXT = { ok: tr("OK"), problem: tr("Problem"), warning: tr("Warning"), info: tr("Optional") };
  });
  function cell(col, v) {
    if (col.check) {
      if (!v) return '<td><span class="pill">–</span></td>';
      return '<td class="check s-' + esc(v.status) + '" data-tip="' + esc(v.detail || "") + '"><span class="pill ' + (CHECK_CLASS[v.status] || "") + '">' +
        esc(CHECK_TEXT[v.status] || v.status) + '</span><small>' + esc(v.detail || "") + "</small></td>";
    }
    if (col.pills) {
      if (v == null || v === "") return "<td>–</td>";
      return '<td><span class="pill ' + esc(col.pills[v] || "") + '">' + esc(tr(v)) + "</span></td>";
    }
    if (col.unit === "links") {
      return '<td class="links">' + (v || []).map(function (l) {
        return '<a href="' + esc(l[1]) + '" target="_blank" rel="noopener">' + esc(l[0]) + "</a>";
      }).join(" ") + "</td>";
    }
    if (col.unit === "until") return '<td title="' + esc(absTime(isoOf(v))) + '">' + (v ? esc(until(v)) : "–") + "</td>";
    if (col.unit === "since") return '<td title="' + esc(absTime(isoOf(v))) + '">' + esc(ago(isoOf(v))) + "</td>";
    if (col.key === "last") return '<td title="' + esc(absTime(v)) + '">' + (v ? esc(ago(v)) : "–") + "</td>";
    if (col.key === "country") return "<td>" + country(v) + "</td>";
    if (col.unit === "percent") {
      if (v == null) return '<td class="num">–</td>';
      var lvl = v >= 95 ? "critical" : v >= 80 ? "warning" : "";
      return '<td class="num"><span class="pct ' + lvl + '"><b>' + I18n.pct(num(v, 1)) + '</b><span class="mini"><span data-w="' +
        Math.min(100, v) + '"></span></span></span></td>';
    }
    if (col.numeric) return '<td class="num">' + esc(fmt(v, col.unit)) + "</td>";
    if (PILLS[col.key] && v) {
      var cls = /^(banned|fail|bounced|reject)/.test(v) ? "fail" : /^(pass|sent)$/.test(v) ? "pass" : (col.key === "known_user" && v === "yes") ? "yes" : "";
      return '<td><span class="pill ' + cls + '">' + esc(tr(String(v))) + "</span></td>";
    }
    return "<td" + (WRAP[col.key] ? ' class="wrap"' : "") + ">" + esc(v) + "</td>";
  }
  var tables = {}, tableNo = 0;
  function table(body, p) {
    if (!p.rows.length) { body.innerHTML = '<div class="empty">' + esc(p.empty || tr("Nothing in this period")) + "</div>"; return; }
    // How a table is sorted stays when the page is drawn again in another language.
    var sort = tables[++tableNo] = tables[tableNo] || { key: null, dir: -1, all: false }, LIMIT = 5;
    function draw() {
      var rows = p.rows.slice();
      if (sort.key) {
        rows.sort(function (a, b) {
          var x = a[sort.key], y = b[sort.key];
          if (x == null || x === "") return 1;
          if (y == null || y === "") return -1;
          return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sort.dir;
        });
      }
      var groupOrder = [];
      if (p.group) {
        p.rows.forEach(function (r) { if (groupOrder.indexOf(r[p.group]) < 0) groupOrder.push(r[p.group]); });
        rows.sort(function (a, b) { return groupOrder.indexOf(a[p.group]) - groupOrder.indexOf(b[p.group]); });
      }
      var lastGroup = null;
      body.innerHTML = '<div class="table-wrap' + (p.group ? " tall" : "") + '"><table><thead><tr>' + p.columns.map(function (c) {
        var s = sort.key === c.key ? (sort.dir > 0 ? "ascending" : "descending") : "none";
        return '<th scope="col" data-key="' + esc(c.key) + '" aria-sort="' + s + '"' + (c.numeric ? ' class="num"' : "") + ">" + esc(c.label) + "</th>";
      }).join("") + "</tr></thead><tbody>" + rows.map(function (r) {
        var drill = p.drill && r[p.drill] ? ' class="drill" tabindex="0" data-drill="' + esc(r[p.drill]) + '" title="' + tr("See this mailbox") + '"' : "";
        var head = "";
        if (p.group && r[p.group] !== lastGroup) {
          lastGroup = r[p.group];
          var members = rows.filter(function (x) { return x[p.group] === lastGroup; }).length;
          head = '<tr class="group"><th colspan="' + p.columns.length + '" scope="rowgroup">' +
            esc((p.groups || {})[lastGroup] || lastGroup) + ' <span class="count">' + members + "</span></th></tr>";
        }
        return head + "<tr" + drill + ">" + p.columns.map(function (c) { return cell(c, r[c.key]); }).join("") + "</tr>";
      }).join("") + "</tbody></table></div>";
      // Phones show each row as a card; the labels come from the column headings.
      Array.prototype.forEach.call(body.querySelectorAll("tbody tr:not(.group)"), function (line, i) {
        Array.prototype.forEach.call(line.children, function (td, j) { td.setAttribute("data-label", p.columns[j].label); td.setAttribute("data-key", p.columns[j].key); });
        if (phone.matches && !sort.all && i >= LIMIT) line.hidden = true;
      });
      if (phone.matches && !sort.all && rows.length > LIMIT) {
        // Our own text and a number.
        // nosemgrep: typescript.react.security.audit.react-unsanitized-method.react-unsanitized-method
        body.insertAdjacentHTML("beforeend", '<button type="button" class="more">' + tr("Show all {rows} rows", { rows: rows.length }) + "</button>");
      }
      paint(body);
    }
    function openDrill(e) {
      var line = e.target.closest("tr[data-drill]");
      if (!line || (e.type === "keydown" && e.key !== "Enter")) return false;
      boxPanel(line.getAttribute("data-drill"));
      return true;
    }
    body.addEventListener("keydown", openDrill);
    body.addEventListener("click", function (e) {
      if (e.target.closest(".more")) { sort.all = true; draw(); return; }
      if (openDrill(e)) return;
      var th = e.target.closest("th[data-key]");
      if (!th) return;
      var k = th.getAttribute("data-key");
      sort.dir = sort.key === k ? -sort.dir : (p.columns.filter(function (c) { return c.key === k; })[0].numeric || k === "last" ? -1 : 1);
      sort.key = k;
      draw();
    });
    draw();
  }

  // Hour-of-day by weekday, in the viewer's time zone, averaged over the weeks given.
  var DAYS;
  I18n.tables(function () {
    DAYS = [tr("Mon"), tr("Tue"), tr("Wed"), tr("Thu"), tr("Fri"), tr("Sat"), tr("Sun")];
  });
  function heatmap(body, p) {
    var sum = [], cnt = [];
    for (var d = 0; d < 7; d++) { sum.push(new Array(24).fill(0)); cnt.push(new Array(24).fill(0)); }
    p.values.forEach(function (v, i) {
      var t = new Date((p.start + i * p.step) * 1000), day = (t.getDay() + 6) % 7, h = t.getHours();
      sum[day][h] += v || 0;
      cnt[day][h] += 1;
    });
    var max = 0, avg = sum.map(function (row, d) {
      return row.map(function (v, h) { var a = cnt[d][h] ? v / cnt[d][h] : 0; if (a > max) max = a; return a; });
    });
    if (!max) { body.innerHTML = '<div class="empty">' + tr("Nothing in this period") + "</div>"; return; }
    var html = '<div class="heat" role="img" aria-label="' + tr("Messages per hour by weekday") + '"><span></span>';
    for (var h = 0; h < 24; h++) html += '<span class="hh">' + (h % 3 === 0 ? String(h).padStart(2, "0") : "") + "</span>";
    avg.forEach(function (row, d) {
      html += '<span class="hd">' + DAYS[d] + "</span>";
      row.forEach(function (a, h) {
        var tipText = DAYS[d] + " " + hourLabel(h) + "–" + hourLabel((h + 1) % 24) + " · " +
          tr("{n} messages per hour on average", { n: num(a, 1) });
        html += '<span class="hc" data-heat="' + (a / max).toFixed(3) + '" data-tip="' + esc(tipText) + '"></span>';
      });
    });
    body.innerHTML = html + '</div><div class="heat-scale"><span>' + tr("fewer") + "</span><i></i><span>" + tr("more") + "</span></div>";
    Array.prototype.forEach.call(body.querySelectorAll("[data-heat]"), function (el) {
      var f = Number(el.getAttribute("data-heat"));
      el.style.background = f > 0 ? "color-mix(in srgb, var(--one) " + Math.round(12 + f * 88) + "%, var(--surface-2))" : "var(--surface-2)";
    });
  }

  // ------------------------------------------------------------ time series
  function foldSeries(series) {
    if (series.length <= SLOTS) return series;
    var keep = series.slice(0, SLOTS - 1), rest = series.slice(SLOTS - 1);
    var other = rest[0].values.map(function (_, i) {
      return rest.reduce(function (a, s) { return a + (s.values[i] || 0); }, 0);
    });
    return keep.concat([{ name: tr("other"), values: other }]);
  }
  function timeseries(body, p, data) {
    var series = foldSeries(p.series || []);
    var total = series.reduce(function (a, s) { return a + s.values.reduce(function (x, y) { return x + y; }, 0); }, 0);
    if (!series.length || (!total && p.kind !== "lines")) { body.innerHTML = '<div class="empty">' + tr("Nothing in this period") + "</div>"; return; }
    if (series.length > 1) {
      // Names go through esc().
      // nosemgrep: typescript.react.security.audit.react-unsanitized-method.react-unsanitized-method
      body.insertAdjacentHTML("beforeend", '<div class="legend">' + series.map(function (s, i) {
        return '<span><i data-c="' + i + '"></i>' + esc(s.name) + "</span>";
      }).join("") + "</div>");
    }
    var holder = document.createElement("div");
    holder.className = "chart";
    body.appendChild(holder);
    charts.push({ el: holder, p: p, series: series, data: data });
  }

  // Gridline spacing of 1, 2 or 5 × 10^k, about four lines high.
  function niceStep(v, whole) {
    if (!(v > 0)) return 1;
    var raw = v / 4, e = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / e;
    var step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * e;
    return whole ? Math.max(1, step) : step;
  }
  function tickLabel(t, step, span) {
    var d = new Date(t * 1000);
    if (step < 86400 && span <= 86400 * 2) return d.toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit" });
    return d.toLocaleDateString(I18n.locale, { day: "numeric", month: "short" });
  }
  function bucketLabel(t, step) {
    var a = new Date(t * 1000), b = new Date((t + step) * 1000);
    if (step >= 86400 * 7) return tr("Week of {date}", { date: a.toLocaleDateString(I18n.locale, { day: "numeric", month: "short", year: "numeric" }) });
    if (step >= 86400) return a.toLocaleDateString(I18n.locale, { weekday: "short", day: "numeric", month: "short" });
    return a.toLocaleDateString(I18n.locale, { weekday: "short", day: "numeric", month: "short" }) + ", " +
      a.toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit" }) + "–" +
      b.toLocaleTimeString(I18n.locale, { hour: "2-digit", minute: "2-digit" });
  }

  function drawChart(c) {
    var p = c.p, series = c.series, data = c.data;
    function color(i) { return series.length === 1 ? "var(--one)" : seriesColor(i); }
    var W = Math.max(280, c.el.clientWidth), H = 210;
    var padL = 46, padR = 6, padT = 8, padB = 24;
    var n = series[0].values.length, plotW = W - padL - padR, plotH = H - padT - padB;
    var stacked = p.kind !== "lines";
    var max = 0;
    for (var i = 0; i < n; i++) {
      if (stacked) {
        var sum = 0;
        series.forEach(function (s) { sum += s.values[i] || 0; });
        max = Math.max(max, sum);
      } else {
        series.forEach(function (s) { max = Math.max(max, s.values[i] || 0); });
      }
    }
    // fit: the axis starts near the lowest value (sizes that barely change); otherwise at zero.
    var lo = 0;
    if (p.fit) {
      var min = Infinity;
      series.forEach(function (s) { s.values.forEach(function (v) { if (v != null && v < min) min = v; }); });
      if (isFinite(min) && max > min) lo = min - (max - min) * 0.25;
      if (lo < 0) lo = 0;
    }
    var whole = !p.unit;
    var gstep = niceStep(max - lo, whole);
    lo = Math.floor(lo / gstep) * gstep;
    var lines = Math.max(1, Math.ceil((max - lo) / gstep));
    if (p.unit === "percent" && !lo && max <= 102) { gstep = 25; lines = 4; }
    var top = lo + gstep * lines;
    var x = function (i) { return padL + (i / n) * plotW; };
    var y = function (v) { return Math.max(padT, padT + plotH - ((v - lo) / (top - lo)) * plotH); };
    var slot = plotW / n;
    var out = ['<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + esc(p.title || tr("chart")) + '">'];

    for (var g = 0; g <= lines; g++) {
      var gv = lo + gstep * g, gy = y(gv);
      out.push('<line class="' + (g === 0 ? "baseline" : "gridline") + '" x1="' + padL + '" x2="' + (W - padR) + '" y1="' + gy + '" y2="' + gy + '"/>');
      out.push('<text x="' + (padL - 8) + '" y="' + (gy + 3.5) + '" text-anchor="end">' + esc(fmt(gv, p.unit)) + "</text>");
    }
    var span = n * data.step, every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 80))));
    // Date-only labels: at most one per day, so a day never repeats.
    if (data.step < 86400 && span > 86400 * 2) every = Math.max(every, Math.ceil(86400 / data.step));
    for (var t = 0; t < n; t += every) {
      out.push('<text x="' + (x(t) + slot / 2) + '" y="' + (H - 6) + '" text-anchor="middle">' + esc(tickLabel(data.start + t * data.step, data.step, span)) + "</text>");
    }

    if (p.kind === "bars") {
      var bw = Math.max(1, Math.min(slot * 0.72, 28)), off = (slot - bw) / 2, r = Math.min(3, bw / 3);
      for (i = 0; i < n; i++) {
        var base = 0, last = -1;
        series.forEach(function (s, si) { if (s.values[i] > 0) last = si; });
        series.forEach(function (s, si) {
          var v = s.values[i] || 0;
          if (v <= 0) return;
          var y0 = y(base), y1 = y(base + v), h = y0 - y1;
          var gap = base > 0 ? Math.min(2, h / 2) : 0;
          y0 -= gap; h -= gap;
          var bx = x(i) + off;
          if (h <= 0) { base += v; return; }
          if (si === last && h > r) {
            out.push('<path fill="' + color(si) + '" d="M' + bx + "," + y0 + "V" + (y1 + r) + "Q" + bx + "," + y1 + " " + (bx + r) + "," + y1 +
              "H" + (bx + bw - r) + "Q" + (bx + bw) + "," + y1 + " " + (bx + bw) + "," + (y1 + r) + "V" + y0 + 'Z"/>');
          } else {
            out.push('<rect fill="' + color(si) + '" x="' + bx + '" y="' + y1 + '" width="' + bw + '" height="' + h + '"/>');
          }
          base += v;
        });
      }
    } else {
      // Null means no data (before collection began, or a gap): the line breaks there.
      var acc = new Array(n).fill(0);
      series.forEach(function (s, si) {
        var runs = [], pts = [], lower = [];
        for (var k = 0; k <= n; k++) {
          var v = k < n ? s.values[k] : null;
          if (v == null) {
            if (pts.length) runs.push([pts, lower]);
            pts = []; lower = [];
            continue;
          }
          var b0 = p.kind === "area" ? acc[k] : 0, px = (x(k) + slot / 2).toFixed(1);
          pts.push(px + "," + y(b0 + v).toFixed(1));
          lower.push(px + "," + y(b0).toFixed(1));
          if (p.kind === "area") acc[k] += v;
        }
        runs.forEach(function (r) {
          if (p.kind === "area") {
            out.push('<polygon fill="' + color(si) + '" fill-opacity=".28" points="' + r[0].join(" ") + " " + r[1].slice().reverse().join(" ") + '"/>');
          }
          if (r[0].length === 1) {
            var xy = r[0][0].split(",");
            out.push('<circle fill="' + color(si) + '" cx="' + xy[0] + '" cy="' + xy[1] + '" r="2.5"/>');
          } else {
            out.push('<polyline fill="none" stroke="' + color(si) + '" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="' + r[0].join(" ") + '"/>');
          }
        });
      });
    }
    out.push('<rect class="hover-band" x="0" y="' + padT + '" width="' + slot + '" height="' + plotH + '"/>');
    out.push('<rect class="hit" x="' + padL + '" y="0" width="' + plotW + '" height="' + H + '" fill="transparent"/>');
    out.push("</svg>");
    c.el.innerHTML = out.join("");

    var svg = c.el.firstChild, band = svg.querySelector(".hover-band"), hit = svg.querySelector(".hit");
    function move(e) {
      var rect = svg.getBoundingClientRect(), scale = W / rect.width;
      var px = (e.clientX - rect.left) * scale;
      var i = Math.floor((px - padL) / slot);
      if (i < 0 || i >= n) return leave();
      band.setAttribute("x", x(i));
      band.classList.add("on");
      var t0 = data.start + i * data.step, sum = 0;
      var rows = series.map(function (s, si) {
        sum += s.values[i] || 0;
        return '<div class="r"><i data-c="' + si + '"></i><span>' + esc(s.name) + "</span><b>" + (s.values[i] == null ? tr("no data") : esc(fmt(s.values[i], p.unit))) + "</b></div>";
      });
      if (stacked && series.length > 1) rows.push('<div class="r"><i></i><span>' + tr("total") + "</span><b>" + esc(fmt(sum, p.unit)) + "</b></div>");
      showTip('<div class="t">' + esc(bucketLabel(t0, data.step)) + "</div>" + rows.join(""), e.clientX, e.clientY);
    }
    function leave() { band.classList.remove("on"); hideTip(); }
    hit.addEventListener("pointermove", move);
    hit.addEventListener("pointerdown", move);
    hit.addEventListener("pointerleave", function (e) { if (e.pointerType === "mouse") leave(); });
    hit.addEventListener("pointercancel", leave);
    hit.addEventListener("pointerup", function (e) { if (e.pointerType !== "mouse") setTimeout(leave, 1800); });
  }
  function drawCharts() { charts.forEach(drawChart); }
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(drawCharts, 120);
  });

  // ------------------------------------------------------------ notifications
  var KIND_ORDER = ["quota", "quarantine", "stats", "alerts", "cleanup"];
  var KIND_INFO;
  I18n.tables(function () {
    KIND_INFO = {
    cleanup: { title: tr("Regular cleanup"), desc: {
      user: tr("Comes with regular cleanup, under Clean up: what can go, for you to approve, or what an automatic cleanup did. It is always on while you use it."), domainadmin: "", admin: "" } },
    quota: { title: tr("Quota warnings"), desc: {
      user: tr("An email when your mailbox passes the level you choose, again at 95%, and when it is full: how much room you can make, the quickest ways to do it, and what fills it."),
      domainadmin: tr("An email when a mailbox in your domains passes the level you choose, again at 95%, and when it is full, and whether it can be cleaned up or needs a larger quota."),
      admin: tr("An email when any mailbox passes the level you choose, again at 95%, and when it is full, and whether it can be cleaned up or needs a larger quota.") } },
    quarantine: { title: tr("Quarantine summary"), desc: {
      user: tr("The few held messages that are worth a look come first, with a link to preview them; the rest is summed up. Straight away or as a summary, and only when there is something new."),
      domainadmin: tr("What was held in your domains: campaigns that hit several mailboxes, how many messages are worth a look per mailbox, and which ones. Sent only when there is something new."),
      admin: tr("What was held on the server: campaigns that hit several mailboxes, how many messages are worth a look per mailbox, and which ones. Sent only when there is something new.") } },
    stats: { title: tr("Mail report"), desc: {
      user: tr("What needs your attention, the same as on Home, also when your mailbox will be full within a few months, then what is worth cleaning up, your mail in numbers and a tip for a safer account."),
      domainadmin: tr("What needs your attention in your domains, the same as on Home, then which mailboxes grow, mail and spam in numbers, and mail sent in your domains' names."),
      admin: tr("What needs your attention on the server, the same as on Home, then which mailboxes grow, mail and spam in numbers, and what is running well.") } },
    alerts: { title: tr("Alerts"), desc: {
      user: "",
      domainadmin: tr("An email within minutes when something looks wrong in your domains: a password attack on a mailbox, a break-in after password guessing, a sign-in from a new country, an account sending spam or far more than usual, new forwarding to outside, or DNS records that stopped working."),
      admin: tr("An email within minutes when something looks wrong: the mail queue growing, a mail server service stopping, a sign-in attack far above normal, a likely break-in or hijacked account (password guessed, new country, outgoing spam or a sending burst, new forwarding), the server on a blocklist, or a domain's DNS records that stopped working.") } }
  };
  });
  var STATUS_PILL = { sent: "pass", "test sent": "pass", failed: "fail", "test failed": "fail" };
  var notif = null;

  function post(path, body) {
    return fetch(path, {
      method: "POST", credentials: "same-origin", body: JSON.stringify(body),
      headers: { Accept: "application/json", "Content-Type": "application/json", "X-Insights-Csrf": "1" }
    }).then(function (r) {
      if (r.status === 401) { location.reload(); throw new Error(tr("signed out")); }
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      }, function () { throw new Error("HTTP " + r.status); });
    });
  }
  function hourLabel(h) { return (h < 10 ? "0" : "") + h + ":00"; }

  function kindOptions(kind, p, o, prefix) {
    var a = prefix ? ' data-scope="' + prefix + '"' : "";
    if (kind === "quota") {
      return '<label class="field"><span>' + tr("Warn at") + '</span><select data-k="quota" data-f="threshold"' + a + ">" +
        o.threshold.map(function (t) { return opt(t, tr("{n}% full", { n: t }), p.threshold); }).join("") + "</select></label>";
    }
    if (kind === "quarantine") {
      return '<label class="field"><span>' + tr("How often") + '</span><select data-k="quarantine" data-f="every"' + a + ">" +
        o.quarantineEvery.map(function (e) { return opt(e, EVERY_NAMES[e], p.every); }).join("") + '</select></label><label class="field"><span>' +
        tr("Include") + '</span><select data-k="quarantine" data-f="what"' + a + ">" +
        o.quarantineWhat.map(function (e) { return opt(e, WHAT_NAMES[e], p.what); }).join("") + "</select></label>";
    }
    if (kind === "alerts") {
      return '<label class="field"><span>' + tr("Send") + '</span><select data-k="alerts" data-f="level"' + a + ">" +
        o.alertLevels.map(function (e) { return opt(e, LEVEL_NAMES[e], p.level); }).join("") + "</select></label>";
    }
    return '<label class="field"><span>' + tr("How often") + '</span><select data-k="stats" data-f="every"' + a + ">" +
      o.statsEvery.map(function (e) { return opt(e, EVERY_NAMES[e], p.every); }).join("") + "</select></label>";
  }

  function previewHref(kind, p) {
    var q = new URLSearchParams({ kind: kind });
    if (p.threshold) q.set("threshold", p.threshold);
    if (p.every) q.set("every", p.every);
    if (p.what) q.set("what", p.what);
    if (p.level) q.set("level", p.level);
    return "/insights/preview?" + q.toString();
  }

  function logTable(rows, showLogin) {
    if (!rows.length) return '<div class="empty">' + tr("No emails sent yet.") + "</div>";
    var cols = [{ key: "at", label: tr("When") }].concat(showLogin ? [{ key: "login", label: tr("For") }] : [])
      .concat([{ key: "kind", label: tr("Type") }, { key: "rcpt", label: tr("To") }, { key: "subject", label: tr("Subject") }, { key: "status", label: tr("Status") }]);
    return '<div class="table-wrap"><table><thead><tr>' + cols.map(function (c) { return "<th>" + esc(c.label) + "</th>"; }).join("") +
      "</tr></thead><tbody>" + rows.map(function (r) {
        return "<tr>" + cols.map(function (c) {
          var v = r[c.key], lab = ' data-label="' + esc(c.label) + '"';
          if (c.key === "at") return "<td" + lab + ' title="' + esc(absTime(isoOf(v))) + '">' + esc(ago(isoOf(v))) + "</td>";
          if (c.key === "kind") return "<td" + lab + ">" + esc(KIND_INFO[v] ? KIND_INFO[v].title : v) + "</td>";
          if (c.key === "subject") return '<td class="wrap"' + lab + ">" + esc(v || "–") + "</td>";
          if (c.key === "status") return "<td" + lab + (r.detail ? ' data-tip="' + esc(r.detail) + '"' : "") + '><span class="pill ' +
            (STATUS_PILL[v] || "") + '">' + esc(tr(v)) + "</span></td>";
          return "<td" + lab + ">" + esc(v || "–") + "</td>";
        }).join("") + "</tr>";
      }).join("") + "</tbody></table></div>";
  }

  function renderNotifications() {
    charts = [];
    $("main").innerHTML = pageHead() + '<div class="loading">' + tr("Loading…") + "</div>";
    var seq = state.seq;
    api("/insights/api/notifications").then(function (n) {
      if (seq !== state.seq) return;
      notif = n;
      drawNotifications();
    }).catch(function (e) {
      if (seq !== state.seq) return;
      $("main").innerHTML = pageHead() + '<div class="error">' + tr("Could not load notification settings: {message}", { message: esc(e.message) }) + "</div>";
    });
  }

  function drawNotifications() {
    var n = notif, role = n.role, main = $("main");
    var scopeText = role === "user" ? tr("About your mailbox.") : role === "domainadmin" ? tr("About the domains you manage.") : tr("About the whole server.");
    if (state.tab === "everyone") {
      main.innerHTML = pageHead() + adminNotifications(n);
      return bindNotifications();
    }
    var h = pageHead() + '<section class="section"><p class="section-note">' +
      esc(scopeText) + " " + (n.usingDefaults && KIND_ORDER.some(function (k) { return n.prefs[k].on; }) ?
        tr("All of them are off until you turn them on, except the ones your administrator turned on for every mailbox. You can turn those off here.") : tr("All of them are off until you turn them on.")) +
      '</p><div class="grid">';

    var warn = [];
    if (!n.notifierRunning) warn.push(tr("The notifier is not running, so nothing is being sent right now. An administrator can start it with docker compose in /opt/mailcow-insights."));
    if (n.exportAge == null || n.exportAge > 1800) warn.push(tr("Mailbox data from {site} is missing or more than 30 minutes old, so checks are paused.", { site: site() }));
    h += '<div class="full"><div class="card"><h3>' + tr("Delivery") + "</h3>";
    if (n.emailFixed) {
      h += '<p class="note">' + tr("Emails go to your mailbox, <b>{email}</b>, from {sender}.", { email: esc(n.email), sender: esc(n.sender) }) +
        "</p>";
    } else {
      h += '<p class="note">' +
        tr("Administrator accounts on {site} have no mailbox of their own, so enter where these emails should go. They come from {sender}.", { site: esc(site()), sender: esc(n.sender) }) +
        '</p><div class="fields"><label class="field grow"><span>' + tr("Send to") +
        '</span><input type="email" id="n-email" autocomplete="email" placeholder="you@example.com" value="' + esc(n.email) + '"></label></div>';
      if (!n.email) warn.push(tr("Add an address above, or nothing can be sent."));
    }
    h += '<p class="note gap">' +
      tr("Daily, weekly and monthly emails arrive around {hour} ({tz}).", { hour: hourLabel(n.schedule.hour), tz: esc(n.schedule.tz) }) + "</p>" +
      warn.map(function (w) { return '<p class="callout">' + esc(w) + "</p>"; }).join("") + "</div></div>";

    var shown = KIND_ORDER.filter(function (k) { return n.allowed.indexOf(k) >= 0; });
    if (!shown.length) h += '<div class="full"><div class="card"><p class="note">' +
      tr("Your administrator has not made any notifications available to you.") + "</p></div></div>";
    shown.forEach(function (k) {
      var p = n.prefs[k], info = KIND_INFO[k];
      var extra = "";
      if (k === "quarantine" && role === "user" && n.mailcowQuarantine && n.mailcowQuarantine !== "never") {
        extra = '<p class="note gap">' +
          tr("{site} itself also sends you a quarantine notice ({every}). You can keep both, or turn that one off in your account on {site} under Quarantine notifications.", { site: esc(site()), every: esc(tr(n.mailcowQuarantine)) }) +
          "</p>";
      }
      h += '<div class="third"><div class="card notif' + (p.on ? " on" : "") + '" data-kind="' + k +
        '"><div class="notif-head"><label class="switch"><input type="checkbox" data-k="' + k + '" data-f="on"' + (p.on ? " checked" : "") +
        (k === "cleanup" ? " disabled" : "") + ' aria-label="' + esc(info.title) + '"><span aria-hidden="true"></span></label><h3>' +
        esc(info.title) + '</h3></div><p class="note">' + esc(info.desc[role]) + "</p>" + extra +
        (k === "cleanup" ? '<p class="note gap"><a href="#view=clean&amp;tab=auto">' + (p.on ? tr("Change or stop the cleanup") : tr("Set up regular cleanup")) + "</a></p>" :
          '<div class="fields">' + kindOptions(k, p, n.options) + "</div>") +
        '<div class="notif-actions"><a class="btn small" target="_blank" rel="noopener" data-preview="' + k + '" href="' + esc(previewHref(k, p)) +
        '">' + tr("Preview") + '</a><button type="button" class="btn small" data-test="' + k + '">' + tr("Send test") +
        '</button><span class="hint" data-hint="' + k + '"></span></div></div></div>';
    });
    h += '<div class="full"><div class="card"><div class="card-head"><h3>' + tr("Emails sent to you") +
      '</h3><span class="saved" id="n-saved" aria-live="polite"></span></div><div class="body" id="n-log">' + logTable(n.log, false) +
      "</div></div></div></div></section>";

    main.innerHTML = h;
    bindNotifications();
  }

  function adminNotifications(n) {
    var c = n.config, o = n.options;
    var h = '<section class="section"><p class="section-note">' +
      tr("Only administrators see this. It decides who may turn which emails on, and what mailboxes get before their owner chooses.") +
      '</p><div class="grid">';
    h += '<div class="half"><div class="card"><h3>' + tr("Sender and schedule") + '</h3><div class="fields"><label class="field grow"><span>' +
      tr("From address") + '</span><input id="c-from" list="c-from-list" placeholder="' + esc(n.defaultSender) + '" value="' + esc(c.from) +
      '"></label><datalist id="c-from-list">' + n.senderDomains.map(function (d) { return '<option value="postmaster@' + esc(d) + '">'; }).join("") +
      '</datalist><label class="field grow"><span>' + tr("Sender name") + '</span><input id="c-name" maxlength="60" value="' + esc(c.from_name) +
      '"></label><label class="field grow"><span>' + tr("Time zone") + '</span><select id="c-tz">' +
      n.timezones.map(function (z) { return opt(z, z, c.tz); }).join("") + '</select></label><label class="field"><span>' + tr("Send at") +
      '</span><select id="c-hour">' + Array.apply(null, Array(24)).map(function (_, i) { return opt(i, hourLabel(i), c.hour); }).join("") +
      '</select></label><label class="field"><span>' + tr("Default language") + '</span><select id="c-lang">' +
      Object.keys(n.langs).map(function (x) { return opt(x, n.langs[x], c.lang); }).join("") + '</select></label></div><p class="note gap">' +
      tr("The default language is for those who have not chosen one, when neither their sign-in nor their webmail says which they use.") +
      '</p><p class="note">' + tr("The sender must be an address in one of this server's domains, so the emails are signed and pass DMARC. Replies go to it.") +
      "</p></div></div>";

    h += '<div class="half"><div class="card"><h3>' + tr("Who may use what") + '</h3><div class="table-wrap plain"><table><thead><tr><th>' +
      tr("Email") + "</th>" + notifRoles().map(function (r) { return '<th class="num">' + ROLE_PLURAL[r] + "</th>"; }).join("") +
      "</tr></thead><tbody>" +
      KIND_ORDER.map(function (k) {
        return '<tr><td data-label="' + tr("Email") + '">' + esc(KIND_INFO[k].title) + "</td>" + notifRoles().map(function (r) {
          if ((n.roleKinds[r] || []).indexOf(k) < 0) return '<td class="num muted" data-label="' + ROLE_PLURAL[r] + '">–</td>';
          var on = (c.allow[r] || []).indexOf(k) >= 0;
          return '<td class="num" data-label="' + ROLE_PLURAL[r] + '"><input type="checkbox" class="c-allow" data-r="' + r + '" data-k="' + k + '"' +
            (on ? " checked" : "") + ' aria-label="' + esc(tr("{kind} for {roles}", { kind: KIND_INFO[k].title, roles: ROLE_PLURAL[r] })) + '"> <span class="count">' +
            tr("{n} on", { n: n.subscribers[r][k] }) + "</span></td>";
        }).join("") + "</tr>";
      }).join("") +
      '</tbody></table></div><p class="note gap">' +
      tr("The number shows how many accounts currently get each email. Regular cleanup is turned on by the owner of a mailbox only; without the tick here nobody can use it.") +
      "</p></div></div>";

    h += '<div class="full"><div class="card"><h3>' + tr("Defaults for mailboxes") + '</h3><p class="note">' +
      tr("Applies to every mailbox whose owner has not chosen for themselves. Turning one on emails all of those mailboxes; owners can still turn it off in Insights.") +
      '</p><div class="defaults">' +
      KIND_ORDER.filter(function (k) { return k !== "cleanup" && n.roleKinds.user.indexOf(k) >= 0; }).map(function (k) {
        var p = c.defaults[k];
        return '<div class="default-row"><label class="switch"><input type="checkbox" data-k="' + k + '" data-f="on" data-scope="d"' +
          (p.on ? " checked" : "") + ' aria-label="' + tr("{title} on by default", { title: esc(KIND_INFO[k].title) }) +
          '"><span aria-hidden="true"></span></label><b>' + esc(KIND_INFO[k].title) + '</b><div class="fields">' + kindOptions(k, p, o, "d") +
          "</div></div>";
      }).join("") +
      "</div></div></div>";

    h += '<div class="full"><div class="card"><h3>' + tr("All recent emails") + '</h3><div class="body">' + logTable(n.recentAll, true) +
      "</div></div></div></div></section>";
    return h;
  }
  function notifRoles() { return ["user", "domainadmin", "admin"]; }

  function collectPrefs() {
    var prefs = {};
    KIND_ORDER.forEach(function (k) { prefs[k] = Object.assign({}, notif.prefs[k]); });
    Array.prototype.forEach.call($("main").querySelectorAll("[data-k]:not([data-scope]):not(.c-allow)"), function (el) {
      var k = el.getAttribute("data-k"), f = el.getAttribute("data-f");
      prefs[k][f] = el.type === "checkbox" ? el.checked : (f === "threshold" ? Number(el.value) : el.value);
    });
    return prefs;
  }

  function collectConfig() {
    var allow = { user: [], domainadmin: [], admin: [] }, defaults = {};
    Array.prototype.forEach.call($("main").querySelectorAll(".c-allow"), function (el) {
      if (el.checked) allow[el.getAttribute("data-r")].push(el.getAttribute("data-k"));
    });
    KIND_ORDER.forEach(function (k) { defaults[k] = Object.assign({}, notif.config.defaults[k]); });
    Array.prototype.forEach.call($("main").querySelectorAll('[data-scope="d"]'), function (el) {
      var k = el.getAttribute("data-k"), f = el.getAttribute("data-f");
      defaults[k][f] = el.type === "checkbox" ? el.checked : (f === "threshold" ? Number(el.value) : el.value);
    });
    return { from: $("c-from").value.trim(), from_name: $("c-name").value.trim(), tz: $("c-tz").value,
             hour: Number($("c-hour").value), lang: $("c-lang").value, allow: allow, defaults: defaults };
  }

  function flash(text, bad) {
    var el = $("n-saved");
    if (!el) { if (bad || text !== tr("Saving…")) UI.note(text, bad); return; }
    el.textContent = text;
    el.className = "saved " + (bad ? "bad" : "ok");
    clearTimeout(flash.t);
    if (!bad) flash.t = setTimeout(function () { el.textContent = ""; }, 2500);
  }

  function refreshAfterSave(n, redraw) {
    notif = n;
    if (redraw) { var y = window.scrollY; drawNotifications(); window.scrollTo(0, y); return; }
    if (!$("n-log")) return;
    $("n-log").innerHTML = logTable(n.log, false);
    KIND_ORDER.forEach(function (k) {
      var a = $("main").querySelector('[data-preview="' + k + '"]');
      if (a) a.href = previewHref(k, n.prefs[k]);
      var card = $("main").querySelector('.notif[data-kind="' + k + '"]');
      if (card) card.classList.toggle("on", !!n.prefs[k].on);
    });
  }

  function savePrefs() {
    var body = { prefs: collectPrefs() };
    if (!notif.emailFixed && $("n-email")) body.email = $("n-email").value.trim();
    flash(tr("Saving…"));
    post("/insights/api/notifications", body).then(function (n) {
      refreshAfterSave(n, false);
      flash(!n.email && !n.emailFixed ? tr("Saved, but there is no address to send to") : tr("Saved"), !n.email && !n.emailFixed);
    }).catch(function (e) { flash(e.message, true); });
  }

  function saveConfig() {
    flash(tr("Saving…"));
    post("/insights/api/notifications/config", collectConfig()).then(function (n) {
      refreshAfterSave(n, true);
      flash(tr("Saved for everyone"));
    }).catch(function (e) { flash(e.message, true); });
  }

  function bindNotifications() {
    var main = $("main");
    main.onchange = function (e) {
      var t = e.target;
      if (t.id === "n-email" || (t.hasAttribute("data-k") && !t.hasAttribute("data-scope") && !t.classList.contains("c-allow"))) return savePrefs();
      if (/^c-/.test(t.id) || t.classList.contains("c-allow") || t.getAttribute("data-scope") === "d") return saveConfig();
    };
    main.onclick = function (e) {
      var b = e.target.closest("[data-test]");
      if (!b) return;
      var k = b.getAttribute("data-test"), hint = main.querySelector('[data-hint="' + k + '"]');
      b.disabled = true;
      hint.textContent = tr("Queuing…");
      post("/insights/api/notifications/test", { kind: k }).then(function () {
        hint.textContent = tr("On its way to {email}. It usually arrives within a minute.", { email: notif.email });
        setTimeout(function () {
          api("/insights/api/notifications").then(function (n) { if (state.page === "emails" && state.tab !== "everyone") refreshAfterSave(n, false); });
        }, 30000);
      }).catch(function (err) { hint.textContent = err.message; })
        .then(function () { setTimeout(function () { b.disabled = false; }, 4000); });
    };
  }

  // ------------------------------------------------------------ language
  // Windows has no flag emojis (it shows the two letters), so there they are drawn.
  var DRAWN = /Win/.test(navigator.platform || "");
  var FLAGS = {
    da: ["\uD83C\uDDE9\uD83C\uDDF0", '<path fill="#c8102e" d="M0 0h20v14H0z"/><path fill="#fff" d="M6 0h2.4v14H6zM0 5.8h20v2.4H0z"/>'],
    de: ["\uD83C\uDDE9\uD83C\uDDEA", '<path d="M0 0h20v4.7H0z"/><path fill="#d00" d="M0 4.7h20v4.6H0z"/><path fill="#ffce00" d="M0 9.3h20V14H0z"/>'],
    en: ["\uD83C\uDDEC\uD83C\uDDE7", '<path fill="#012169" d="M0 0h20v14H0z"/><path stroke="#fff" stroke-width="2.8" d="M0 0l20 14M20 0L0 14"/><path stroke="#c8102e" stroke-width="1.2" d="M0 0l20 14M20 0L0 14"/>' +
      '<path stroke="#fff" stroke-width="4.6" d="M10 0v14M0 7h20"/><path stroke="#c8102e" stroke-width="2.6" d="M10 0v14M0 7h20"/>']
  };
  function flag(x) {
    return '<span class="flag" aria-hidden="true">' + (DRAWN ? '<svg viewBox="0 0 20 14">' + FLAGS[x][1] + "</svg>" : FLAGS[x][0]) + "</span>";
  }
  var langBusy = false;
  function langButton() {
    var b = $("lang-btn"), names = I18n.langs;
    b.innerHTML = UI.icon("lang") + "<span>" + esc(names[I18n.lang]) + "</span>";
    b.setAttribute("aria-label", tr("Language: {name}", { name: names[I18n.lang] }));
    b.title = tr("Language");
    $("lang-menu").setAttribute("aria-label", tr("Language"));
    $("lang-menu").innerHTML = Object.keys(names).sort(function (a, b) { return names[a] < names[b] ? -1 : 1; }).map(function (x) {
      return '<button type="button" role="menuitemradio" tabindex="-1" data-lang="' + x + '" lang="' + x + '" aria-checked="' + (x === I18n.lang) + '">' +
        flag(x) + "<span>" + esc(names[x]) + '</span><svg class="tick" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5l3.2 3.2L13 5"/></svg></button>';
    }).join("");
  }
  function langMenu(open) {
    $("lang-menu").hidden = !open;
    $("lang-btn").setAttribute("aria-expanded", open ? "true" : "false");
    if (open) $("lang-menu").querySelector('[aria-checked="true"]').focus();
  }

  // Fetches what is shown in the language chosen; the answer is a function that shows it, all at once.
  function pageAgain() {
    var name = viewName(), main = $("main");
    if (state.page === "clean") {
      var range = sizeHistory.range;
      return Promise.all([window.InsightsStorage.speak(), api("/insights/api/mailbox?mailbox=" + encodeURIComponent(state.me.user) + "&range=" + range)]).then(function (got) {
        return function () { sizeHistory.data = {}; sizeHistory.data[range] = got[1]; got[0](); };
      });
    }
    if (name === "types") return window.InsightsSenders.speak(main).then(function (show) { return function () { show(pageHead()); }; });
    if (state.page === "emails") return api("/insights/api/notifications").then(function (n) { return function () { notif = n; drawNotifications(); }; });
    if (name === "spam/held") {
      var trends = $("qtrends").open;
      return Promise.all([window.InsightsQuarantine.speak(), trends ? getTrends() : null]).then(function (got) {
        return function () {
          var head = document.createElement("div");
          head.innerHTML = pageHead();
          Array.prototype.slice.call(head.children).forEach(function (x) { main.querySelector(x.className === "tabs" ? ".tabs" : ".page-head").replaceWith(x); });
          showTab();
          got[0]();
          $("qtrends").querySelector("summary").textContent = tr("The last 30 days");
          if (got[1]) drawTrends(got[1]);
        };
      });
    }
    return api("/insights/api/view/" + name + query()).then(function (data) {
      return function () { state.data = data; render(data); };
    });
  }
  // The panel at the side, when it is open.
  function sideAgain() {
    if (!open) return Promise.resolve(null);
    var was = open;
    return (was.kind === "box" ? getBox(was.id, was.range) : getDomain(was.id)).then(function (d) {
      return function () {
        open = was;
        var body = UI.side(was.id, "", forget);
        open = was;
        (was.kind === "box" ? drawBox : drawDomain)(body, d);
      };
    }).catch(function () { return UI.closeSide; });
  }
  // Saves the choice, for the emails too, and changes the page where it is: nothing is loaded again but its texts.
  function setLanguage(lang) {
    if (langBusy || lang === I18n.lang) return;
    langBusy = true;
    $("lang-btn").setAttribute("aria-busy", "true");
    var mails = false, at = address(), seq = state.seq;
    I18n.fetch(lang).then(function () {
      return post("/insights/api/language", { lang: lang });
    }).then(function (r) {
      mails = r.mails;
      // A page that cannot be fetched now is opened anew instead.
      return Promise.all([api("/insights/api/me"), pageAgain().catch(function () { return null; }), sideAgain()]);
    }).then(function (got) {
      var y = window.scrollY;
      I18n.use(lang);
      state.me = got[0];
      frame();
      document.title = (tab() ? tab().title + " · " : "") + page().title + " · Insights";
      if (got[1] && seq === state.seq && at === address()) got[1](); else load();
      if (got[2]) got[2]();
      window.scrollTo(0, y);
      UI.note(mails ? tr("Saved. Your emails from Insights come in English too.") : tr("Saved."));
    }).catch(function (e) {
      UI.note(tr("The language could not be changed: {error}", { error: e.message }), true);
    }).then(function () {
      langBusy = false;
      $("lang-btn").removeAttribute("aria-busy");
    });
  }
  $("lang-btn").addEventListener("click", function () { langMenu($("lang-menu").hidden); });
  $("lang-menu").addEventListener("click", function (e) {
    var b = e.target.closest("[data-lang]");
    if (!b) return;
    langMenu(false);
    $("lang-btn").focus({ preventScroll: true });
    setLanguage(b.getAttribute("data-lang"));
  });
  $("lang").addEventListener("keydown", function (e) {
    if ($("lang-menu").hidden) { if (e.key === "ArrowDown") { e.preventDefault(); langMenu(true); } return; }
    if (e.key === "Escape") { langMenu(false); $("lang-btn").focus({ preventScroll: true }); return; }
    if (e.key === "Tab") return langMenu(false);
    var all = Array.prototype.slice.call($("lang-menu").children), i = all.indexOf(document.activeElement);
    var to = { ArrowDown: i + 1, ArrowUp: i - 1 + all.length, Home: 0, End: all.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    all[to % all.length].focus();
  });
  document.addEventListener("click", function (e) { if (!$("lang-menu").hidden && !$("lang").contains(e.target)) langMenu(false); });

  // ------------------------------------------------------------ theme
  function isDark() {
    var t = document.documentElement.getAttribute("data-theme");
    return t ? t === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  $("theme").addEventListener("click", function () {
    var next = isDark() ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("mailcow_theme", next); } catch (e) {}
  });
  I18n.ready(init);
})();
