/* Presets: save the current engines profile, theme and UI options under a name; apply (with restart switch); delete. */
import { api, ApiError } from "../api.js";
import { status, prefs, staged } from "../store.js";
import { h, ic, toast, fmtDate } from "../util.js";
import { pageHead, sec, load, empty, btn, confirmDialog, problem } from "../kit.js";

const NAME_RE = /^[A-Za-z0-9 _.-]{1,48}$/;
const errText = (e) => (e instanceof ApiError ? `${e.message} (${e.code})` : String(e));

function uiSummary(ui) {
  if (!ui) return "none";
  const parts = [];
  if (ui.motion !== null && ui.motion !== undefined) parts.push(`motion ${ui.motion === true || ui.motion === "on" ? "on" : "off"}`);
  if (ui.density) parts.push(ui.density);
  if (ui.refresh_s) parts.push(`${ui.refresh_s}s refresh`);
  return parts.length ? parts.join(", ") : "none";
}

function applyLocal(p) {
  if (p.theme) {
    try { window.UI.setTheme(p.theme); } catch (e) { toast(`Theme "${p.theme}" is not known to this panel version.`, { kind: "trap" }); }
  }
  if (p.ui) {
    const patch = {};
    if (p.ui.motion !== null && p.ui.motion !== undefined) patch.motion = p.ui.motion === true || p.ui.motion === "on";
    if (p.ui.density) patch.density = p.ui.density;
    if (p.ui.refresh_s) patch.refresh_s = p.ui.refresh_s;
    prefs.set(patch);
  }
}

export function mount(root) {
  const listHost = h("div");
  const formHost = h("div");
  let engines = null;
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Panel", "Presets", "A preset bundles an engines profile, a colour scheme, UI options and, optionally, the staged changes. Applying one switches the profile on the server and sets the theme and UI here; staged changes only replace the staged list and are never applied to the stack."),
    sec("Save", "Save the current setup", null, formHost),
    sec("Library", "Saved presets", null, listHost)));

  function form() {
    const profiles = engines ? Object.keys(engines.profiles || {}) : [];
    const name = h("input", { class: "input", id: "pr-name", maxlength: "48", placeholder: "e.g. Night run, cheap", autocomplete: "off" });
    const err = h("p", { class: "err", role: "alert", hidden: true });
    const prof = h("select", { class: "input", id: "pr-prof" }, h("option", { value: "", text: "Do not include" }),
      ...profiles.map((p) => h("option", { value: p, selected: engines && p === engines.active_profile, text: p === engines.active_profile ? `${p} (active now)` : p })));
    const theme = h("select", { class: "input", id: "pr-theme" }, h("option", { value: "", text: "Do not include" }),
      ...window.UI.themes.map((t) => h("option", { value: t.id, selected: t.id === window.UI.getTheme(), text: t.label })));
    const ui = h("input", { type: "checkbox", role: "switch", class: "switch", id: "pr-ui", checked: true });
    const note = h("input", { class: "input", id: "pr-note", maxlength: "200", placeholder: "Optional note" });
    const stg = h("input", { type: "checkbox", role: "switch", class: "switch", id: "pr-staged", checked: staged.count > 0, disabled: staged.count === 0 });
    const save = btn("Save preset", { cls: "btn btn-a", icon: "bookmark", onclick: onSave });
    async function onSave() {
      const n = name.value.trim();
      err.hidden = true;
      name.removeAttribute("aria-invalid");
      if (!NAME_RE.test(n)) {
        err.textContent = "Use 1 to 48 characters: letters, digits, space, underscore, dot or hyphen.";
        err.hidden = false; name.setAttribute("aria-invalid", "true"); name.focus(); return;
      }
      const body = { name: n };
      if (prof.value) body.engines_profile = prof.value;
      if (theme.value) body.theme = theme.value;
      if (ui.checked) body.ui = { motion: prefs.motion ? "on" : "off", density: prefs.density, refresh_s: prefs.refresh_s };
      if (note.value.trim()) body.note = note.value.trim();
      if (stg.checked && staged.count) body.staged = [...staged.map.values()].map((c) => ({ key: c.key, to: c.to, note: c.note || null }));
      if (!body.engines_profile && !body.theme && !body.ui && !body.staged) { err.textContent = "Include at least an engines profile, a theme, the UI options or the staged changes."; err.hidden = false; return; }
      if (currentList && currentList.some((p) => p.name.toLowerCase() === n.toLowerCase())) {
        const r = await confirmDialog({ kicker: "Overwrite", title: `Replace preset "${n}"?`, body: h("p", { text: "A preset with this name exists. Saving replaces its contents." }), confirmLabel: "Replace", danger: true });
        if (!r.ok) return;
      }
      save.disabled = true;
      try {
        await api.post("/api/presets", body);
        toast(`Preset "${n}" saved`, { kind: "cost" });
        name.value = "";
        refreshList();
      } catch (e) {
        err.textContent = errText(e); err.hidden = false;
        toast(errText(e), { title: "Could not save the preset", kind: "trap", timeout: 8000 });
      } finally { save.disabled = false; }
    }
    return h("div", { class: "set-panel" }, h("div", { class: "set-row stack" },
      h("div", { class: "form-grid" },
        h("div", { class: "field" }, h("label", { for: "pr-name", text: "Name" }), name, err),
        h("div", { class: "field" }, h("label", { for: "pr-prof", text: "Engines profile" }), prof),
        h("div", { class: "field" }, h("label", { for: "pr-theme", text: "Theme" }), theme),
        h("div", { class: "field" }, h("label", { class: "field-l", for: "pr-ui", text: "UI options" }),
          h("label", { class: "switch-row" }, ui, h("span", null, h("b", { text: "Include motion, density, refresh" }), h("small", { text: "Taken from the current settings." })))),
        h("div", { class: "field" }, h("label", { class: "field-l", for: "pr-staged", text: "Staged changes" }),
          h("label", { class: "switch-row" }, stg, h("span", null, h("b", { text: staged.count ? `Include the ${staged.count} staged change${staged.count === 1 ? "" : "s"}` : "Nothing is staged" }), h("small", { text: "Applying the preset later replaces the staged list. Never applied to the stack." })))),
        h("div", { class: "field full" }, h("label", { for: "pr-note", text: "Note" }), note)),
      h("div", { class: "btn-row" }, save)));
  }

  let currentList = null;
  function cards(list) {
    currentList = list;
    if (!list.length) return empty("bookmark", "No presets yet", "Save the current engines profile, theme and UI options above to reuse them in one click.");
    return h("div", { class: "preset-grid" }, list.map((p) => h("article", { class: "preset" },
      h("h3", { text: p.name }),
      h("dl", { class: "k-rows" },
        h("dt", { text: "Engines" }), h("dd", { text: p.engines_profile || "not included" }),
        h("dt", { text: "Theme" }), h("dd", { text: p.theme || "not included" }),
        h("dt", { text: "UI" }), h("dd", { text: uiSummary(p.ui) }),
        h("dt", { text: "Staged" }), h("dd", { text: p.staged && p.staged.length ? `${p.staged.length} change${p.staged.length === 1 ? "" : "s"}` : "not included" }),
        h("dt", { text: "Saved" }), h("dd", { text: fmtDate(p.created_at) })),
      p.note ? h("p", { class: "faint-s", text: p.note }) : null,
      h("div", { class: "btn-row" }, btn("Apply", { icon: "play", onclick: () => doApply(p) }), btn("Delete", { cls: "btn btn-danger", icon: "trash-2", onclick: () => doDelete(p) })))));
  }

  async function doApply(p) {
    const lines = [];
    if (p.engines_profile) lines.push(["Engines profile", p.engines_profile]);
    if (p.theme) lines.push(["Theme", p.theme]);
    if (p.ui) lines.push(["UI options", uiSummary(p.ui)]);
    if (p.staged) lines.push(["Staged list", `replaced by ${p.staged.length} change${p.staged.length === 1 ? "" : "s"} (not applied to the stack)`]);
    const body = h("div", null, h("p", { text: `Applying "${p.name}" will set:` }),
      h("dl", { class: "diff" }, lines.flatMap(([k, v]) => [h("i", { text: k }), h("span", { text: v })])));
    const r = await confirmDialog({
      kicker: "Apply preset", title: `Apply "${p.name}"?`, body, confirmLabel: "Apply preset",
      extra: p.engines_profile ? [{ key: "restart_orchestrator", label: "Also restart the orchestrator", hint: "Needed for the engines profile to take effect now.", checked: true }] : [],
    });
    if (!r.ok) return;
    try {
      const res = await api.post(`/api/presets/${encodeURIComponent(p.name)}/apply`, { restart_orchestrator: !!r.values.restart_orchestrator });
      applyLocal(p);
      if (p.staged) staged.load();
      toast(res.message || `Preset "${p.name}" applied`, { title: "Preset applied", kind: "cost", timeout: 7000 });
      status.refresh();
    } catch (e) {
      toast(errText(e), { title: `Could not apply "${p.name}"`, kind: "trap", timeout: 9000 });
    }
  }

  async function doDelete(p) {
    const r = await confirmDialog({ kicker: "Delete", title: `Delete preset "${p.name}"?`, body: h("p", { text: "The preset file is removed. Nothing that is currently applied changes." }), confirmLabel: "Delete preset", danger: true });
    if (!r.ok) return;
    try {
      await api.del(`/api/presets/${encodeURIComponent(p.name)}`);
      toast(`Preset "${p.name}" deleted`, { kind: "cost" });
      refreshList();
    } catch (e) {
      toast(errText(e), { title: `Could not delete "${p.name}"`, kind: "trap", timeout: 8000 });
    }
  }

  function refreshList() { return load(listHost, async () => (await api.get("/api/presets")).presets, cards, { skeletonCount: 2 }); }

  api.get("/api/engines").then((e) => { engines = e; }).catch((e) => { engines = { profiles: {}, active_profile: null, error: e }; })
    .finally(() => {
      formHost.replaceChildren(...(engines.error ? [problem(engines.error, { kind: "warn", title: "Engines profiles unavailable: presets can still hold a theme and UI options" })] : []), form());
      window.UI.init(formHost);
    });
  refreshList();
  return () => {};
}
