/* Models & engines: active profile, profiles x roles matrix, providers (env var NAMES only), safe profile switch. */
import { api, ApiError } from "../api.js";
import { status } from "../store.js";
import { h, ic, toast } from "../util.js";
import { pageHead, sec, load, btn, confirmDialog, problem } from "../kit.js";
import { configPanel } from "../cfg.js";
import { settingsDoc } from "../store.js";

function binding(b) {
  if (!b) return h("td", { class: "cell-empty", text: "not set" });
  return h("td", null, h("span", { text: `${b.provider}/${b.model}` }), b.effort ? h("small", { text: `effort ${b.effort}` }) : null);
}

export function mount(root, ctx) {
  const host = h("div");
  const cfgHost = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Configure", "Models and engines", "Which provider and model each role uses, per profile. Roles read the active profile when the orchestrator starts. The switch below is a safe action; everything else is shown with its source and can be staged."), host,
    sec("Settings", "Every model setting, by group", "Profiles, provider connections (variable names only), price table and call behaviour, read from the repo and ds_agents_engines.json.", cfgHost)));
  let panel = null;
  load(cfgHost, () => settingsDoc(), (d) => { panel = configPanel({ settings: d.settings, areas: ["models"], params: ctx.params }); return panel.node; }, { skeletonCount: 4 });

  function render(e) {
    const profiles = Object.keys(e.profiles || {});
    const roles = e.roles && e.roles.length ? e.roles : [...new Set(profiles.flatMap((p) => Object.keys(e.profiles[p])))];
    let select;
    const go = btn("Switch profile", { cls: "btn btn-a", icon: "zap", disabled: true, onclick: doSwitch });
    select = h("select", { class: "input", id: "target-profile", "aria-label": "Target profile" },
      ...profiles.map((p) => h("option", { value: p, selected: p === e.active_profile, text: p === e.active_profile ? `${p} (active)` : p })));
    select.addEventListener("change", () => { go.disabled = select.value === e.active_profile; });

    async function doSwitch() {
      const next = select.value;
      const diff = h("dl", { class: "diff" }, h("i", { text: "from" }), h("span", { text: e.active_profile }), h("i", { text: "to" }), h("span", { text: next }));
      const body = h("div", null,
        h("p", { text: "Only the active_profile value in the engines file changes. The previous file is backed up first." }), diff);
      const r = await confirmDialog({
        kicker: "Switch engines profile", title: `Switch to ${next}?`, body, confirmLabel: "Switch profile",
        extra: [{ key: "restart_orchestrator", label: "Also restart the orchestrator", hint: "The orchestrator reads the file at start; without a restart the switch takes effect on its next start.", checked: true }],
      });
      if (!r.ok) return;
      go.disabled = true;
      try {
        const res = await api.post("/api/engines/active-profile", { profile: next, restart_orchestrator: !!r.values.restart_orchestrator });
        toast(`${res.message || `Active profile is now ${res.active}`}${res.backup ? ` Backup: ${res.backup}` : ""}`, { title: res.restarted ? "Profile switched, orchestrator restarted" : "Profile switched", kind: "cost", timeout: 8000 });
        status.refresh();
        load(host, () => api.get("/api/engines"), render, { skeletonCount: 4 });
      } catch (err) {
        go.disabled = select.value === e.active_profile;
        toast(err instanceof ApiError ? `${err.message} (${err.code})` : String(err), { title: "Profile switch failed", kind: "trap", timeout: 9000 });
      }
    }

    const head = h("tr", null, h("th", { scope: "col", text: "Role" }),
      ...profiles.map((p) => h("th", { scope: "col", class: p === e.active_profile ? "col-active" : null }, p, p === e.active_profile ? h("span", { class: "vh", text: " (active)" }) : null, p === e.active_profile ? [" ", h("span", { class: "tag", text: "active" })] : null)));
    const body = roles.map((r) => h("tr", null, h("td", { text: r }),
      ...profiles.map((p) => { const td = binding((e.profiles[p] || {})[r]); if (p === e.active_profile) td.classList.add("col-active"); return td; })));

    const narrowSel = h("select", { class: "input", "aria-label": "Profile to inspect" }, ...profiles.map((p) => h("option", { value: p, selected: p === e.active_profile, text: p })));
    const narrowList = h("div", { class: "panel-box" });
    const fillNarrow = () => narrowList.replaceChildren(...roles.map((r) => {
      const b = (e.profiles[narrowSel.value] || {})[r];
      return h("div", { class: "provider" }, h("b", { text: r }), h("div", null, b ? h("span", { class: "mono", text: `${b.provider}/${b.model}${b.effort ? ` (effort ${b.effort})` : ""}` }) : h("span", { class: "faint", text: "not set" })));
    }));
    narrowSel.addEventListener("change", fillNarrow);
    fillNarrow();

    const provs = Object.entries(e.providers || {});
    return h("div", { class: "enter-stagger" },
      sec("Active", "Active profile", null,
        h("div", { class: "profile-line" }, h("b", { text: e.active_profile }), h("span", { class: "status", "data-s": "good", text: "in the engines file" }))),
      sec("Switch", "Change the active profile", "Safe action: a targeted one-value edit, written in place, with a backup. The orchestrator restart is on by default.",
        h("div", { class: "switch-card" },
          h("div", { class: "field" }, h("label", { for: "target-profile", text: "Target profile" }), select),
          h("div", { class: "btn-row" }, go))),
      sec("Matrix", "Profiles by roles", `${profiles.length} profiles, ${roles.length} roles. Each cell is provider/model, with effort when set.`,
        h("div", { class: "tw matrix-wrap only-wide" }, h("table", { class: "matrix" }, h("caption", { text: `Source: ${e.host_file || "engines file"}` }), h("thead", null, head), h("tbody", null, body))),
        h("div", { class: "only-narrow" }, h("div", { class: "field" }, h("label", { text: "Profile" }), narrowSel), narrowList)),
      sec("Providers", "Providers and where their keys live", null,
        h("div", { class: "panel-box" },
          provs.map(([name, p]) => h("div", { class: "provider" }, h("b", { text: name }),
            h("div", null,
              p.kind ? h("span", { class: "tag ms", text: p.kind }) : null,
              p.base_url_env ? h("span", { class: "env" }, h("i", { text: "base url env" }), p.base_url_env) : null,
              p.api_key_env ? h("span", { class: "env" }, h("i", { text: "key env" }), p.api_key_env) : null,
              !p.base_url_env && !p.api_key_env ? h("span", { class: "faint", text: "no environment variables" }) : null))),
          h("div", { class: "panel-f" }, ic("lock"), " Only variable names are shown. The value lives in .env and is never read or displayed by this panel.")),
        e.note ? h("p", { class: "faint-s", text: e.note }) : null));
  }

  load(host, () => api.get("/api/engines"), render, { skeletonCount: 4 });
  return () => { if (panel) panel.destroy(); };
}
