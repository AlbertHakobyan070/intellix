/* cfg.js: the Configure-screen engine. Takes inventory settings (and optional custom blocks), groups them by area and group into
   collapsible cards with a "why" line, adds a sticky in-page group nav with scroll-spy, collapse/expand all, a search that filters
   inside the screen and a state filter. Rows come from setting.js. Returns {node, destroy}. */
import { staged, settingsDoc } from "./store.js";
import { h, ic } from "./util.js";
import { empty, pageHead, load } from "./kit.js";
import { settingRow } from "./setting.js";
import { AREA_TITLES, groupWhy } from "./screens.js";

const STATES = [["all", "All"], ["live", "Live"], ["read-only", "Read-only"], ["stageable", "Stageable"], ["planned", "Planned"]];
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

/* settings: inventory items; areas: ordered area ids to show; extras: [{id, title, why, kicker, node, count, filter(q) -> shown count}]
   (extras are placed first; filter is called on search so custom tables can hide rows too). params: URLSearchParams ("s" = key to reveal). */
export function configPanel({ settings, areas, extras = [], params, label = "settings" }) {
  const blocks = [];
  for (const x of extras) blocks.push({ id: `g-${x.id}`, extra: x, kicker: x.kicker || "Overview", title: x.title, why: x.why, items: [] });
  const multi = areas.length > 1;
  for (const a of areas) {
    const inArea = settings.filter((s) => s.area === a);
    const byGroup = new Map();
    for (const s of inArea) { if (!byGroup.has(s.group)) byGroup.set(s.group, []); byGroup.get(s.group).push(s); }
    for (const [g, items] of byGroup) {
      blocks.push({ id: `g-${slug(a)}-${slug(g)}`, area: a, kicker: multi || areas[0] === "models" ? AREA_TITLES[a] || a : "Group", title: g, why: groupWhy(a, g, items), items });
    }
  }
  const total = blocks.reduce((n, b) => n + b.items.length, 0);

  const counts = { all: total, live: 0, "read-only": 0, stageable: 0, planned: 0 };
  for (const b of blocks) for (const s of b.items) counts[s.state] = (counts[s.state] || 0) + 1;

  let q = "", state = "all";
  const rows = new Map(); // key -> {el, s, block}
  const search = h("input", { type: "search", class: "input", placeholder: `Search ${label} on this screen`, "aria-label": `Search ${label} on this screen`, "data-fk": "cfg-search" });
  const countEl = h("p", { class: "faint-s cfg-count", role: "status", "aria-live": "polite" });
  const seg = h("div", { class: "seg seg-s", "data-ui": "seg", role: "group", "aria-label": "Filter by state" },
    ...STATES.filter(([v]) => v === "all" || counts[v]).map(([v, l]) => h("button", { type: "button", value: v, "aria-pressed": String(v === state), text: `${l} ${counts[v] ?? 0}` })));
  seg.addEventListener("change", (e) => { state = e.detail.value; apply(); });
  search.addEventListener("input", () => { q = search.value.trim().toLowerCase(); apply(); });

  const navLinks = [];
  const nav = h("nav", { class: "cfg-nav", "aria-label": "Groups on this screen" }, h("span", { class: "label cfg-nav-k", text: "On this screen" }));
  const list = h("div", { class: "cfg-groups" });
  const emptyEl = h("div", { hidden: true });

  for (const b of blocks) {
    const body = h("div", { class: "acc-b cfg-body" });
    if (b.extra) body.append(b.extra.node);
    else {
      for (const s of b.items) { const el = settingRow(s); rows.set(s.key, { el, s, block: b }); body.append(el); }
    }
    const mini = [];
    if (!b.extra) for (const [st, lab] of [["live", "live"], ["stageable", "stageable"], ["read-only", "read-only"], ["planned", "planned"]]) {
      const n = b.items.filter((s) => s.state === st).length;
      if (n) mini.push(h("span", { class: "gc", "data-st": st, text: `${n} ${lab}` }));
    }
    b.countEl = h("span", { class: "gc-n", text: b.extra ? "" : `${b.items.length}` });
    b.el = h("details", { class: "acc cfg-group", id: b.id, open: total <= 40 || !!b.extra || blocks.findIndex((x) => !x.extra) === blocks.indexOf(b) },
      h("summary", null,
        h("div", null, h("span", { class: "acc-k", text: b.kicker }), h("h3", { class: "acc-t", text: b.title }), b.why ? h("p", { class: "cfg-why", text: b.why }) : null),
        h("div", { class: "cfg-sum" }, mini, b.countEl)),
      body);
    list.append(b.el);
    const a = h("a", { href: `#${b.id}`, "data-g": b.id }, h("span", { text: b.title }), b.extra ? null : h("small", { text: String(b.items.length) }));
    a.addEventListener("click", (e) => { e.preventDefault(); b.el.open = true; b.el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" }); });
    b.navA = a;
    navLinks.push(a);
    nav.append(a);
  }

  const matches = (s) => {
    if (state !== "all" && s.state !== state) return false;
    if (!q) return true;
    return `${s.label} ${s.key} ${s.description} ${s.group} ${s.value_source || ""} ${s.note || ""} ${s.applies_when || ""} ${JSON.stringify(s.current_value ?? "")}`.toLowerCase().includes(q);
  };

  function apply() {
    let shown = 0;
    for (const b of blocks) {
      let n;
      if (b.extra) {
        n = b.extra.filter ? b.extra.filter(q, state) : (q || state !== "all" ? 0 : 1);
        b.el.hidden = !n;
      } else {
        n = 0;
        for (const s of b.items) { const r = rows.get(s.key); const ok = matches(s); r.el.hidden = !ok; if (ok) n++; }
        shown += n;
        b.countEl.textContent = n === b.items.length ? `${n}` : `${n} of ${b.items.length}`;
        b.el.hidden = n === 0;
        if (q && n) b.el.open = true;
      }
      b.navA.hidden = b.el.hidden;
    }
    countEl.textContent = `${shown} of ${total} ${label} shown`;
    const anyVisible = blocks.some((b) => !b.el.hidden);
    emptyEl.hidden = anyVisible;
    list.hidden = !anyVisible;
  }

  emptyEl.append(empty("search", "Nothing matches", "Loosen the search or the state filter.",
    h("button", { type: "button", class: "btn btn-s", onclick: () => { search.value = ""; q = ""; state = "all"; seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.value === "all"))); apply(); } }, "Clear filters")));

  const setAll = (open) => blocks.forEach((b) => { if (!b.el.hidden) b.el.open = open; });
  const bar = h("div", { class: "cfg-bar" },
    h("div", { class: "cfg-search" }, ic("search"), search),
    seg,
    h("div", { class: "btn-row" },
      h("button", { type: "button", class: "btn btn-s", onclick: () => setAll(true) }, ic("chevrons-up-down"), "Expand all"),
      h("button", { type: "button", class: "btn btn-s", onclick: () => setAll(false) }, ic("chevron-up"), "Collapse all")),
    countEl);

  const node = h("div", { class: "cfg" }, bar, h("div", { class: "cfg-body-grid" }, nav, h("div", { class: "cfg-main" }, list, emptyEl)));
  apply();

  /* scroll-spy: the nav link of the group nearest the top gets aria-current */
  let io = null;
  if ("IntersectionObserver" in window) {
    const vis = new Set();
    io = new IntersectionObserver((entries) => {
      for (const e of entries) { if (e.isIntersecting) vis.add(e.target.id); else vis.delete(e.target.id); }
      const first = blocks.find((b) => vis.has(b.id));
      for (const b of blocks) { if (first && b.id === first.id) b.navA.setAttribute("aria-current", "true"); else b.navA.removeAttribute("aria-current"); }
    }, { rootMargin: "-70px 0px -65% 0px" });
    blocks.forEach((b) => io.observe(b.el));
  }

  const off = staged.subscribe((info) => { for (const { el } of rows.values()) el.refreshIfChanged(info && info.pulse && el.dataset.key === info.pulse); });

  /* deep link: ?s=<setting key> opens its group, scrolls to it and flashes it once */
  const want = params && params.get("s");
  if (want && rows.has(want)) {
    const r = rows.get(want);
    requestAnimationFrame(() => {
      r.block.el.open = true;
      r.el.scrollIntoView({ block: "center" });
      r.el.classList.add("flash");
      setTimeout(() => r.el.classList.remove("flash"), 1900);
    });
  }

  return { node, destroy() { off(); if (io) io.disconnect(); } };
}

/* A whole Configure screen: header, loader (skeleton -> content | problem) and the panel. extrasFn(settings) may add custom blocks. */
export function mountConfigScreen(root, ctx, { kicker, title, lede, areas, extrasFn, label }) {
  const host = h("div");
  root.append(h("div", { class: "view enter-stagger" }, pageHead(kicker, title, lede), host));
  let panel = null;
  load(host, () => settingsDoc(), (d) => {
    panel = configPanel({ settings: d.settings, areas, params: ctx.params, extras: extrasFn ? extrasFn(d.settings) : [], label: label || "settings" });
    return panel.node;
  }, { skeletonCount: 5 });
  return () => { if (panel) panel.destroy(); };
}
