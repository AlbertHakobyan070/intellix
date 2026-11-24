/* Roadmap: the registry as a milestone lane M0..M10, Beyond. Counts are computed live from the registry. */
import { cached } from "../store.js";
import { h, countUp } from "../util.js";
import { pageHead, load, segment, MILESTONES, FEATURE_STATUS, setBar, sec } from "../kit.js";
import { msProgress, msInfo, msLabel } from "./overview.js";

export function mount(root) {
  const host = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Build", "Roadmap", "Every feature in the registry on its milestone. Done and live are real today; partial waits on a live check or a merge; planned is not built and shows disabled elsewhere."), host));

  function render(f) {
    const all = f.areas.flatMap((a) => a.items.map((i) => ({ ...i, area: a.title })));
    const tot = msProgress(all);
    const info = msInfo(f);
    const nums = ["done", "live", "partial", "planned"].map((k) => [k, h("span")]);
    const kpis = h("div", { class: "kpis" },
      h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: "Features" }), h("span", { class: "kpi-v" }, (() => { const s = h("span"); countUp(s, tot.total); return s; })()), h("span", { class: "kpi-s", text: `${tot.pct}% weighted progress` })),
      ...nums.map(([k, el]) => { countUp(el, tot.c[k] || 0); return h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: k }), h("span", { class: "kpi-v" }, el), h("span", { class: "kpi-s" }, h("span", { class: "status", "data-s": FEATURE_STATUS[k], text: k }))); }));

    let filt = "all";
    const lanes = h("div", { class: "lanes" });
    const narrow = matchMedia("(max-width: 760px)").matches;
    function paint() {
      lanes.replaceChildren(...MILESTONES.map((m) => {
        const items = all.filter((i) => i.milestone === m);
        if (!items.length) return null;
        const p = msProgress(items);
        const bar = h("div", { class: "bar", role: "img", "aria-label": `${m} ${p.pct} percent` }, h("i"));
        setBar(bar, p.pct);
        const mi = info[m];
        const line = mi && h("p", { class: "faint-s lane-sum" }, h("span", { class: "status", "data-s": msLabel(mi.state)[1], text: msLabel(mi.state)[0] }),
          ` ${mi.summary || ""}${mi.as_of ? ` As of ${mi.as_of}.` : ""}`);
        const shown = items.filter((i) => filt === "all" || i.status === filt || (filt === "real" && (i.status === "done" || i.status === "live")));
        return h("section", { class: "lane", "aria-label": m },
          h("div", { class: "lane-h" }, h("b", { text: m }), h("span", { text: `${items.length} items, ${p.pct}%` })), bar, line,
          h("details", { class: "lane-items", open: !narrow || items.length <= 6 },
            h("summary", { class: "faint-s", text: `${shown.length} shown` }),
            h("ul", null, shown.map((i) => h("li", null, h("span", { class: "status", "data-s": FEATURE_STATUS[i.status], text: i.status }), h("span", null, i.title, h("small", { text: i.area })))))));
      }).filter(Boolean));
    }
    paint();
    const legend = h("p", { class: "legend" },
      ...["done", "live", "partial", "planned"].map((k) => h("span", null, h("span", { class: "status", "data-s": FEATURE_STATUS[k], text: k }),
        { done: "code complete and tested", live: "running in the stack today", partial: "waiting on a live check or a merge", planned: "not built yet" }[k])));
    return h("div", null, kpis,
      h("div", { class: "filters" }, segment([["all", "All"], ["real", "Done or live"], ["partial", "Partial"], ["planned", "Planned"]], filt, (v) => { filt = v; paint(); }, "Filter roadmap by status")),
      lanes, legend);
  }

  load(host, () => cached("/api/features"), render, { skeletonCount: 4 });
  return () => {};
}
