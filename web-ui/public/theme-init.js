// Apply the stored theme before React renders, to prevent a flash.
// A file, not an inline script: the page's Content-Security-Policy allows scripts from its own
// files only.
(function () {
  try {
    var t = localStorage.getItem("synthadoc-theme");
    if (t === "dark" || t === "light") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* storage blocked: keep the system theme */ }
}());
