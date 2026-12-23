// The sign-in page forgets where a link pointed (the part after # never reaches the server), so keep it for half an
// hour; app.js goes there once Insights is opened after signing in.
(function () {
  if (!/^#view=/.test(location.hash)) return;
  try { localStorage.setItem("insights_goto", JSON.stringify({ hash: location.hash.slice(0, 500), at: Date.now() })); } catch (e) {}
  document.getElementById("kept").hidden = false;
})();
