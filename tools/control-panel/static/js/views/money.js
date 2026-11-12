/* Money and policy: account caps, per-run caps by tier (with a side-by-side tier matrix), and how budgets are enforced. */
import { mountConfigScreen } from "../cfg.js";
import { h } from "../util.js";
import { stateChip } from "../kit.js";

const TIERS = ["T0", "T1", "T2", "T3"];

function cell(s, v) {
  if (v === null || v === undefined) return "none";
  if (typeof v !== "number") return String(v);
  if (/usd/.test(s.key)) return `$${v}`;
  if (/bytes/.test(s.key)) return v >= 1e9 ? `${v / 1e9} GB` : v >= 1e6 ? `${v / 1e6} MB` : String(v);
  if (/_s$|seconds/.test(s.key)) return v >= 3600 ? `${v / 3600} h` : v >= 60 ? `${v / 60} min` : `${v} s`;
  return v.toLocaleString("en-US");
}

function tierMatrix(settings) {
  const items = settings.filter((s) => s.area === "money" && s.current_value && typeof s.current_value === "object" && !Array.isArray(s.current_value)
    && Object.keys(s.current_value).length && Object.keys(s.current_value).every((k) => TIERS.includes(k)));
  if (!items.length) return [];
  const rows = items.map((s) => ({ s, el: h("tr", null,
    h("td", null, h("a", { href: `#/money?s=${encodeURIComponent(s.key)}`, text: s.label.replace(/ per run$/, "") }), " ", stateChip(s.state)),
    ...TIERS.map((t) => h("td", { class: "n", text: cell(s, s.current_value[t]) }))) }));
  const table = h("div", { class: "tw dense tier-tw" }, h("table", null,
    h("thead", null, h("tr", null, h("th", { scope: "col", text: "Cap per run" }), ...TIERS.map((t) => h("th", { scope: "col", class: "n", text: t })))),
    h("tbody", null, rows.map((r) => r.el)),
    h("caption", { text: "Read from the repo's settings. T0 is a quick answer; higher tiers are plans and projects. Change a value by staging it in the rows below." })));
  return [{ id: "tiers", kicker: "Overview", title: "Caps by tier, side by side", why: "The same numbers as the per-run rows below, one column per tier, so a change to one tier can be judged against the others.",
    node: table, filter: (q, st) => { if (st !== "all") return 0; let n = 0; for (const r of rows) { const ok = !q || `${r.s.label} ${r.s.key}`.toLowerCase().includes(q); r.el.hidden = !ok; if (ok) n++; } return n; } }];
}

export function mount(root, ctx) {
  return mountConfigScreen(root, ctx, {
    kicker: "Configure", title: "Money and policy",
    lede: "Hard spend limits, what one run may use at each tier, and how budgets are enforced. Each value names where it comes from; staging records the number you want for the day it can be applied.",
    areas: ["money"], extrasFn: tierMatrix,
  });
}
