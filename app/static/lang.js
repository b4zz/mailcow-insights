// Languages in the browser. English is the language of the code: tr("Show {n} more", { n: 5 }) answers in the language in
// use and falls back to English when a translation is missing. Only the file of that language is fetched, when it is
// needed; the server translates its own texts the same way (i18n.py).
(function () {
  "use strict";
  var me = document.currentScript, files = JSON.parse(me.getAttribute("data-files")), got = { en: {} }, words = {}, redo = [];
  var I18n = window.I18n = { langs: JSON.parse(me.getAttribute("data-langs")), lang: "en", locale: "en" };

  // The words of a language: from memory, or its one file.
  I18n.fetch = function (lang) {
    if (got[lang]) return Promise.resolve(got[lang]);
    return fetch(files[lang], { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (w) { got[lang] = w; return w; });
  };
  // Takes a language into use, once its words are here.
  I18n.use = function (lang) {
    words = got[lang];
    I18n.lang = document.documentElement.lang = lang;
    // Dates and numbers follow the language; English ones the kind of English the browser asks for.
    I18n.locale = lang !== "en" ? lang : (navigator.languages || []).filter(function (x) { return /^en/i.test(x); })[0] || "en-GB";
    redo.forEach(function (fn) { fn(); });
  };
  // fn fills a script's tables of texts; it runs now and again for every language taken into use.
  I18n.tables = function (fn) { redo.push(fn); fn(); };

  window.tr = function (text, values) {
    text = words[text] || text;
    return values ? text.replace(/\{([a-z_][a-z0-9_]*)\}/g, function (all, k) { return values[k] == null ? all : values[k]; }) : text;
  };
  // "1,204 messages": the number with its noun; `many` defaults to the noun with an s.
  window.plural = function (n, one, many) { return I18n.num(n) + " " + tr(n === 1 ? one : (many || one + "s")); };
  I18n.num = function (v) { return Number(v || 0).toLocaleString(I18n.locale); };
  // Exactly, or at most, this many decimals.
  I18n.fix = function (v, n) { return Number(v).toLocaleString(I18n.locale, { minimumFractionDigits: n, maximumFractionDigits: n }); };
  I18n.upTo = function (v, n) { return Number(v).toLocaleString(I18n.locale, { maximumFractionDigits: n }); };
  // 72%, or 72 % where that is the custom. Takes a number that is already written out.
  I18n.pct = function (v) { return v + (I18n.lang === "en" ? "%" : "\u00a0%"); };
  I18n.bytes = function (v) {
    var u = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"], i = 0;
    v = Number(v) || 0;
    while (Math.abs(v) >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i ? I18n.fix(v, 1) : Math.round(v)) + " " + u[i];
  };
  I18n.date = function (t, how) { return new Date(t * 1000).toLocaleString(I18n.locale, how); };
  // Lower case for a word in the middle of a sentence. German nouns keep their capital.
  I18n.low = function (s) { return I18n.lang === "de" ? s : s.toLowerCase(); };

  var first = document.documentElement.lang, start = I18n.fetch(files[first] ? first : "en").then(function () {
    I18n.use(files[first] ? first : "en");
  }).catch(function () { I18n.use("en"); });       // the page still works, in English
  // Runs fn once the language of the page is here.
  I18n.ready = function (fn) { start.then(fn); };
})();
