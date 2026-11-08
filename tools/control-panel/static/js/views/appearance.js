/* Appearance: theme gallery with live previews (token values read from the real theme CSS, never copied), motion, density,
   text size and refresh interval. All of it is LIVE and saved in this browser only. The panel's own runtime settings follow. */
import { prefs } from "../store.js";
import { h, ic } from "../util.js";
import { pageHead, sec, segment, load, stateChip } from "../kit.js";

import { configPanel } from "../cfg.js";
import { settingsDoc } from "../store.js";

const TOKENS = ["ground", "panel", "panel-2", "line", "ink", "ink-dim", "ink-faint", "accent", "accent-soft", "status-good", "status-warning", "status-critical", "on-fill"];

/* Read each theme's real token values from the loaded stylesheets (CSSOM), never by flipping data-theme on <html>: every flip restyles the
   whole document, and seven of them per paint made opening this screen and picking a theme slow. The theme CSS is static, so this runs once. */
let themeVals = null;
function readThemes() {
  if (themeVals) return themeVals;
  const ids = window.UI.themes.map((t) => t.id);
  const base = {};
  const own = Object.fromEntries(ids.map((id) => [id, {}]));
  const take = (dst, style) => { for (const t of TOKENS) { const v = style.getPropertyValue(`--${t}`).trim(); if (v) dst[t] = v; } };
  for (const sheet of document.styleSheets) {
    for (const rule of sheet.cssRules) {
      if (!(rule instanceof CSSStyleRule)) continue;
      if (rule.selectorText === ":root") take(base, rule.style);
      for (const id of ids) if (rule.selectorText.includes(`[data-theme="${id}"]`)) take(own[id], rule.style);
    }
  }
  const out = {};
  for (const id of ids) {
    out[id] = { ...base, ...own[id] };
    for (const t of TOKENS) if (!out[id][t]) throw new Error(`Appearance: theme "${id}" has no --${t} in the loaded stylesheets.`);
  }
  themeVals = out;
  return out;
}

function preview(vals) {
  const el = h("span", { class: "tprev", "aria-hidden": "true" },
    h("i", { class: "tp-rail" }), h("i", { class: "tp-h" }), h("i", { class: "tp-l1" }), h("i", { class: "tp-l2" }), h("i", { class: "tp-btn" }),
    h("i", { class: "tp-s tp-s1" }), h("i", { class: "tp-s tp-s2" }), h("i", { class: "tp-s tp-s3" }));
  for (const [k, v] of Object.entries(vals)) el.style.setProperty(`--pv-${k}`, v);
  return el;
}

function liveRow(title, why, control, note) {
  return h("article", { class: "srow2", "data-state": "live" },
    h("div", { class: "sr-main" }, h("div", { class: "sr-title" }, h("b", { text: title }), stateChip("live")), h("p", { class: "sr-desc", text: why }),
      h("dl", { class: "sr-meta" }, h("dt", { text: "Stored" }), h("dd", { text: "this browser only (localStorage)" }))),
    h("div", { class: "sr-side" }, h("div", { class: "sr-val" }, control), note ? h("small", { class: "faint-s", text: note }) : null));
}

export function mount(root, ctx) {
  const gallery = h("div", { class: "tgal", role: "radiogroup", "aria-label": "Colour scheme" });
  const cfgHost = h("div");
  let panel = null;
  let painted = null;

  function paintGallery() {
    const vals = readThemes();
    const cur = window.UI.getTheme();
    painted = cur;
    const cards = [["system", "Follow system", null]].concat(window.UI.themes.map((t) => [t.id, t.label, t.scheme]));
    gallery.replaceChildren(...cards.map(([id, label, scheme]) => {
      const pv = id === "system" ? vals[matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "ledger"] : vals[id];
      const on = cur === id;
      const b = h("button", { type: "button", class: "tcard", role: "radio", "aria-checked": String(on), "data-theme-id": id },
        preview(pv), h("span", { class: "tc-t" }, h("b", { text: label }), h("small", { text: id === "system" ? "light or dark by your OS" : scheme })),
        on ? h("span", { class: "tag tc-on" }, ic("check"), "Active") : null);
      b.addEventListener("click", () => { window.UI.setTheme(id); paintGallery(); });
      return b;
    }));
  }

  const motion = h("input", { type: "checkbox", role: "switch", class: "switch", id: "ap-motion", "aria-label": "Motion", checked: prefs.motion });
  motion.addEventListener("change", () => prefs.set({ motion: motion.checked }));
  const density = segment([["comfortable", "Comfortable"], ["compact", "Compact"]], prefs.density, (v) => prefs.set({ density: v }), "Density");
  const font = segment([["sm", "Small"], ["md", "Medium"], ["lg", "Large"]], prefs.font, (v) => prefs.set({ font: v }), "Text size");
  const refresh = h("select", { class: "input", id: "ap-refresh", "aria-label": "Refresh interval" }, ...prefs.REFRESH_CHOICES.map((n) => h("option", { value: n, text: `${n} seconds` })));
  refresh.value = String(prefs.refresh_s);
  refresh.addEventListener("change", () => prefs.set({ refresh_s: Number(refresh.value) }));

  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Panel", "Appearance", "How the panel looks and how often it asks for fresh status. Everything here is live, saved in this browser, and does not touch the stack."),
    sec("Theme", "Colour scheme", "Each card is drawn from the theme's real colours. One accent per theme; status colours stay the same everywhere and always come with a word or a shape.", gallery),
    sec("Display", "Motion, density and text", null, h("div", { class: "set-stack" },
      liveRow("Motion", "Short, purposeful transitions: counters, group expand, uptime bars drawing once. Off removes all of it. Your system's reduced-motion setting always wins.",
        h("label", { class: "ed-switch", for: "ap-motion" }, motion, h("span", { text: "On or off" }))),
      liveRow("Density", "Compact tightens table and card padding so more fits on a screen.", density),
      liveRow("Text size", "Scales the whole panel. Large still fits a 390 px phone without sideways scrolling.", font),
      liveRow("Refresh interval", "How often service status is polled while this tab is visible. Logs follow every 3 seconds on their own screen.", refresh))),
    sec("Runtime", "Panel runtime settings", "What this panel reads and writes on the host, from the inventory.", cfgHost)));

  paintGallery();
  load(cfgHost, () => settingsDoc(), (d) => { panel = configPanel({ settings: d.settings, areas: ["panel"], params: ctx.params }); return panel.node; }, { skeletonCount: 2 });

  /* the theme can also change from the top-bar picker or the command palette; repaint only when it differs from what is painted */
  const obs = new MutationObserver(() => { if (window.UI.getTheme() !== painted) paintGallery(); });
  obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  return () => { obs.disconnect(); if (panel) panel.destroy(); };
}
