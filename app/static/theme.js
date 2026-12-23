// Runs before first paint. Follows mailcow's own dark-mode switch (same origin, same key).
(function () {
  var t = null;
  try { t = localStorage.getItem("mailcow_theme"); } catch (e) {}
  if (t === "dark" || t === "light") document.documentElement.setAttribute("data-theme", t);
})();
