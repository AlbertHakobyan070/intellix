/* Classic script, runs before first paint: applies the saved colour scheme, Motion and Density preferences so there is no flash.
   The colour scheme lives under the kit's own key ("arsenal-theme", written by UI.setTheme in vendor/ui.classic.js). The kit applies it too,
   but from a deferred script that can run after the first paint; setting data-theme here, in a blocking script in <head>, removes that flash.
   THEME_IDS must list the ids in THEMES (vendor/ui.classic.js) and the [data-theme] blocks in css/themes.css; an unknown saved id is ignored. */
(function () {
  var THEME_IDS = ["ledger", "dark", "imperial", "bordeaux", "emerald", "obsidian", "obsidian-lime", "graphite-lime", "crimson-cobalt"];
  var r = document.documentElement;
  try {
    var t = localStorage.getItem("arsenal-theme");
    if (t && THEME_IDS.indexOf(t) !== -1 && !r.hasAttribute("data-theme")) r.setAttribute("data-theme", t);
  } catch (e) { /* storage unavailable: the kit falls back to following the system theme */ }
  try {
    var p = JSON.parse(localStorage.getItem("dsa-panel-ui") || "{}");
    r.dataset.motion = p.motion === false ? "off" : "on";
    r.dataset.density = p.density === "compact" ? "compact" : "comfortable";
    r.dataset.font = p.font === "sm" || p.font === "lg" ? p.font : "md";
  } catch (e) {
    r.dataset.motion = "on";
  }
})();
