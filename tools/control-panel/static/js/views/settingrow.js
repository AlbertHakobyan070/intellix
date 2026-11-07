/* One registry setting rendered as a control of the right type. Live ones (theme, motion, density, refresh) are editable;
   every other one is a disabled control with a milestone badge, a status tag and a one-line description. */
import { h, ic } from "../util.js";
import { msTag, stTag } from "../kit.js";
import { prefs } from "../store.js";

const ACTIVE = new Set(["done", "live", "partial"]);
export const isActive = (it) => ACTIVE.has(it.status);

/* editable-in-v0.1 settings, keyed by registry setting.key */
const LIVE = {
  "panel.theme": () => {
    const sel = h("select", { class: "input", id: "set-theme", "aria-label": "Colour scheme" },
      h("option", { value: "system", text: "Follow system" }),
      ...window.UI.themes.map((t) => h("option", { value: t.id, text: t.label })));
    sel.value = window.UI.getTheme();
    sel.addEventListener("change", () => window.UI.setTheme(sel.value));
    const sync = () => { sel.value = window.UI.getTheme(); };
    new MutationObserver(sync).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return sel;
  },
  "panel.motion": () => {
    const c = h("input", { type: "checkbox", role: "switch", class: "switch", id: "set-motion", "aria-label": "Motion", checked: prefs.motion });
    c.addEventListener("change", () => prefs.set({ motion: c.checked }));
    return c;
  },
  "panel.density": () => {
    const sel = h("select", { class: "input", id: "set-density", "aria-label": "Density" },
      h("option", { value: "comfortable", text: "Comfortable" }), h("option", { value: "compact", text: "Compact" }));
    sel.value = prefs.density;
    sel.addEventListener("change", () => prefs.set({ density: sel.value }));
    return sel;
  },
  "panel.refresh_s": () => {
    const sel = h("select", { class: "input", id: "set-refresh", "aria-label": "Refresh interval" },
      ...prefs.REFRESH_CHOICES.map((n) => h("option", { value: n, text: `${n} seconds` })));
    sel.value = String(prefs.refresh_s);
    sel.addEventListener("change", () => prefs.set({ refresh_s: Number(sel.value) }));
    return sel;
  },
};

function disabledControl(s, id) {
  const def = s.default;
  switch (s.type) {
    case "switch":
      return h("input", { type: "checkbox", role: "switch", class: "switch", id, disabled: true, checked: def === true, "aria-label": "design default" });
    case "select": {
      const opts = s.options || [];
      const sel = h("select", { class: "input", id, disabled: true }, ...(def === undefined || def === null || !opts.map(String).includes(String(def)) ? [h("option", { value: "", text: "not set" })] : []),
        ...opts.map((o) => h("option", { value: String(o), text: String(o) })));
      sel.value = def === undefined || def === null || !opts.map(String).includes(String(def)) ? "" : String(def);
      return sel;
    }
    case "number":
      return h("input", { type: "number", class: "input mono", id, disabled: true, value: def === undefined ? null : def, placeholder: "not set" });
    case "secret-name":
      return h("input", { type: "text", class: "input mono", id, disabled: true, value: def === undefined ? null : def, placeholder: "env var name", "aria-label": "environment variable name (value never shown)" });
    default: // text, path
      return h("input", { type: "text", class: "input mono", id, disabled: true, value: def === undefined ? null : String(def), placeholder: "not set" });
  }
}

export function settingRow(it, idPrefix = "s") {
  const s = it.setting;
  const id = `${idPrefix}-${it.id.replace(/[^a-z0-9]+/gi, "-")}`;
  const live = s.editable && LIVE[s.key];
  const ctl = live ? live() : disabledControl(s, id);
  if (live) ctl.id = ctl.id || id;
  return h("div", { class: "srow", "data-planned": isActive(it) ? null : "1" },
    h("div", { class: "set-l" },
      h("b", null, h("label", { for: ctl.id, text: it.title }), msTag(it.milestone), stTag(it.status),
        live ? null : h("span", { class: "lock" }, ic("lock"), s.type === "secret-name" ? "name only" : "locked")),
      h("small", { text: it.description }),
      h("small", null, h("code", { text: s.key }), s.type === "secret-name" ? " value lives in .env, never shown" : s.default !== undefined && s.default !== null && !live ? " design default shown" : "")),
    h("div", { class: "ctl" }, ctl));
}
