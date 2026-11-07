/* Knowledge: Noetrix (API + console health, safe info, warm-service restart), ARGUS, and the planned settings. */
import { api } from "../api.js";
import { status, cached } from "../store.js";
import { h, ic } from "../util.js";
import { pageHead, sec, load, problem, btn, healthStatus, copy } from "../kit.js";
import { settingRow } from "./settingrow.js";
import { restartService } from "./services.js";

function infoRows(info) {
  const rows = Object.entries(info || {});
  if (!rows.length) return h("p", { class: "faint-s", text: "The service returned no extra fields." });
  return h("dl", { class: "k-rows" }, rows.flatMap(([k, v]) => [h("dt", { text: k }),
    h("dd", { text: v !== null && typeof v === "object" ? JSON.stringify(v).slice(0, 240) : String(v) })]));
}

function healthLine(label, value) {
  const v = healthStatus(value);
  return [h("dt", { text: label }), h("dd", null, h("span", { class: "status", "data-s": v.data, text: v.label }))];
}

function urlLine(label, url) {
  return [h("dt", { text: label }), h("dd", null, url ? [url, " ", h("button", { type: "button", class: "ib", "aria-label": `Copy ${label}`, "data-tip": "Copy", onclick: () => copy(url, label) }, ic("copy"))] : "not configured")];
}

export function mount(root) {
  const host = h("div");
  const plannedHost = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Station 04", "Knowledge", "Noetrix is the owner's vault and the knowledge spine; ARGUS is the cited web-research bot. Probes are GET-only from this panel."),
    host,
    sec("Planned", "Knowledge settings still to come", "Disabled until M6 wires the router, the evidence model and the ARGUS client.", plannedHost)));

  function render(k) {
    const n = k.noetrix || {}, a = k.argus || {};
    const nSvc = () => (status.data ? status.data.services.find((s) => s.id === "noetrix-console") : null);
    const restartBtn = btn("Restart warm service", { cls: "btn btn-s", icon: "rotate-ccw", fk: "restart-noetrix", onclick: async () => {
      const svc = nSvc() || { id: "noetrix-console", name: "Noetrix warm service" };
      if (await restartService(svc)) load(host, () => api.get("/api/knowledge"), render, { skeletonCount: 2 });
    } });
    return h("div", { class: "k-grid" },
      h("article", { class: "k-card" },
        h("h3", null, ic("brain"), "Noetrix"),
        h("dl", { class: "k-rows" }, urlLine("API", n.api_url), healthLine("API health", n.api_health), urlLine("Console", n.console_url), healthLine("Console health", n.console_health)),
        h("div", null, h("span", { class: "label", text: "Reported info" }), infoRows(n.info)),
        h("div", { class: "btn-row" }, restartBtn),
        h("p", { class: "faint-s", text: "Restart sends POST /api/service/restart to the Noetrix console and is the only write this panel makes to Noetrix." })),
      h("article", { class: "k-card" },
        h("h3", null, ic("telescope"), "ARGUS"),
        h("dl", { class: "k-rows" }, urlLine("URL", a.url), healthLine("Health", a.health)),
        h("div", null, h("span", { class: "label", text: "Reported info" }), infoRows(a.info)),
        h("p", { class: "faint-s", text: "ARGUS is probed only. The service link (token, relay mode, auto-approve flags) arrives with M6." })));
  }

  load(host, () => api.get("/api/knowledge"), render, { skeletonCount: 2 });
  cached("/api/features").then((f) => {
    const area = f.areas.find((x) => x.id === "knowledge");
    const items = (area ? area.items : []).filter((i) => i.setting);
    plannedHost.replaceChildren(h("div", { class: "set-panel" }, items.map((i) => settingRow(i, "k"))));
  }).catch((e) => plannedHost.replaceChildren(problem(e, { title: "Feature registry unavailable" })));
  return () => {};
}
