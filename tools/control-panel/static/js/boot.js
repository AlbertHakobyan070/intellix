/* Classic script, runs before first paint: applies the saved Motion and Density preferences so there is no flash. */
(function () {
  try {
    var p = JSON.parse(localStorage.getItem("dsa-panel-ui") || "{}");
    var r = document.documentElement;
    r.dataset.motion = p.motion === false ? "off" : "on";
    r.dataset.density = p.density === "compact" ? "compact" : "comfortable";
    r.dataset.font = p.font === "sm" || p.font === "lg" ? p.font : "md";
  } catch (e) {
    document.documentElement.dataset.motion = "on";
  }
})();
