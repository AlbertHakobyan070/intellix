/* Settings & toggles: every setting in the registry, grouped by area. Four are live in v0.1; the rest are disabled
   controls that show their milestone, so later versions only flip them on. */
import { cached } from "../store.js";
import { h } from "../util.js";
import { pageHead, load, segment, empty, MILESTONES } from "../kit.js";
import { settingRow, isActive } from "./settingrow.js";

export function mount(root) {
  const host = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Station 07", "Settings and toggles", "The map of every setting through M10 and beyond. Only appearance and refresh are writable in v0.1; locked rows keep their design defaults visible and never show secret values."), host));

  function render(f) {
    let mode = "all", q = "", ms = "all";
    const areas = f.areas.map((a) => ({ ...a, items: a.items.filter((i) => i.setting) })).filter((a) => a.items.length);
    const total = areas.reduce((n, a) => n + a.items.length, 0);
    const list = h("div");
    const count = h("p", { class: "faint-s", role: "status" });
    const search = h("input", { type: "search", class: "input", placeholder: "Search settings, keys, descriptions", "aria-label": "Search settings" });
    const msSel = h("select", { class: "input", "aria-label": "Milestone" }, h("option", { value: "all", text: "Any milestone" }), ...MILESTONES.map((m) => h("option", { value: m, text: m })));
    search.addEventListener("input", () => { q = search.value.trim().toLowerCase(); paint(); });
    msSel.addEventListener("change", () => { ms = msSel.value; paint(); });

    function paint() {
      let shown = 0;
      const out = [];
      for (const a of areas) {
        const items = a.items.filter((i) =>
          (mode === "all" || (mode === "active" ? isActive(i) : !isActive(i))) &&
          (ms === "all" || i.milestone === ms) &&
          (!q || `${i.title} ${i.description} ${i.setting.key} ${a.title}`.toLowerCase().includes(q)));
        if (!items.length) continue;
        shown += items.length;
        out.push(h("section", { class: "area", "aria-label": a.title },
          h("h3", null, a.title, h("small", { text: `${items.length}` })),
          h("div", { class: "set-panel" }, items.map((i) => settingRow(i)))));
      }
      count.textContent = `${shown} of ${total} settings shown`;
      list.replaceChildren(...(out.length ? out : [empty("filter", "No setting matches", "Loosen the filter or clear the search.")]));
    }

    const bar = h("div", { class: "filters" },
      segment([["all", "All"], ["active", "Active"], ["planned", "Planned"]], mode, (v) => { mode = v; paint(); }, "Filter by status"), search, msSel);
    paint();
    return h("div", null, bar, count, list,
      h("p", { class: "faint-s", text: f.note || "" }));
  }

  load(host, () => cached("/api/features"), render, { skeletonCount: 5 });
  return () => {};
}
