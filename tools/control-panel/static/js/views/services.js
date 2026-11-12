/* Services: cards per group; restart only where the API says actions includes "restart"; locked rows say why. */
import { api, ApiError } from "../api.js";
import { status } from "../store.js";
import { h, ic, ago, toast, keepFocus } from "../util.js";
import { pageHead, problem, skeleton, stateEl, btn, confirmDialog, empty, needsAttention } from "../kit.js";
import { GROUPS } from "./overview.js";

const restarting = new Set();
const LOG_IDS = new Set(["dsagents-gateway-1", "dsagents-orchestrator-1", "dsa-panel-panel-1"]);

export async function restartService(svc) {
  const warm = svc.id === "noetrix-console";
  const body = h("div", null,
    h("p", { text: warm ? "This asks Noetrix to restart its warm service (the model-loaded process on its management port). Knowledge answers degrade until it is warm again." : `The container ${svc.name} will be restarted by Docker.` }),
    !warm && svc.id === "dsagents-gateway-1" ? h("p", { text: "Telegram messages are not received while the gateway is down. The bot polls again as soon as it is back." }) : null,
    !warm && svc.id === "dsagents-orchestrator-1" ? h("p", { text: "Runs are driven by this worker. A restart is crash-safe: completed calls come back from the journal and are not re-charged." }) : null);
  const r = await confirmDialog({ kicker: "Restart", title: `Restart ${svc.name}?`, body, confirmLabel: "Restart now" });
  if (!r.ok) return false;
  restarting.add(svc.id);
  status.emit({ first: false, changed: new Set() });
  try {
    const res = await api.post(`/api/services/${encodeURIComponent(svc.id)}/restart`, {});
    toast(res.message || "Restart requested", { title: `${svc.name} restarted`, kind: "cost" });
    return true;
  } catch (e) {
    toast(e instanceof ApiError ? `${e.message} (${e.code})` : String(e), { title: `Restart of ${svc.name} failed`, kind: "trap", timeout: 9000 });
    return false;
  } finally {
    restarting.delete(svc.id);
    status.refresh();
  }
}

export function mount(root, ctx) {
  let filter = "all";
  const list = h("div");
  const seg = h("div", { class: "seg seg-s", "data-ui": "seg", role: "group", "aria-label": "Filter services" },
    ...[["all", "All"], ["attention", "Needs attention"], ["locked", "Locked"]].map(([v, l]) => h("button", { type: "button", value: v, "aria-pressed": String(v === filter), text: l })));
  seg.addEventListener("change", (e) => { filter = e.detail.value; paint({ changed: new Set() }); });

  const view = h("div", { class: "view enter-stagger" },
    pageHead("Operate", "Services", "Containers come from the Docker proxy; Noetrix, ARGUS and the free proxy are probed over HTTP. Restart is offered only for the allow-listed, safe ones.",
      btn("Refresh now", { icon: "refresh-cw", onclick: () => status.refresh() })),
    h("div", { class: "filters" }, seg),
    list);
  root.append(view);

  function card(s, changed) {
    const canRestart = (s.actions || []).includes("restart");
    const busy = restarting.has(s.id);
    return h("article", { class: `svc${changed ? " changed" : ""}`, "data-id": s.id },
      h("div", { class: "svc-name" }, ic(s.kind === "container" ? "box" : "globe"), h("b", { text: s.name, title: s.id })),
      h("div", { class: "btn-row" }, stateEl(s),
        LOG_IDS.has(s.id) ? h("a", { class: "btn btn-s btn-ghost", href: `#/logs?c=${encodeURIComponent(s.id)}`, "aria-label": `Open logs of ${s.name}` }, ic("terminal"), "Logs") : null,
        canRestart ?btn(busy ? "Restarting" : "Restart", { cls: "btn btn-s", icon: "rotate-ccw", fk: `restart:${s.id}`, disabled: busy, onclick: () => restartService(s) }) : null),
      s.detail ? h("p", { class: "svc-detail", text: s.detail }) : null,
      h("div", { class: "svc-meta" },
        h("span", { text: s.kind }),
        s.image ? h("span", { text: s.image }) : null,
        s.project ? h("span", { text: `project ${s.project}` }) : null,
        s.since ? h("span", { text: `since ${ago(s.since)}` }) : null),
      s.locked ? h("p", { class: "svc-lock" }, ic("lock"), h("span", null, h("b", { text: "Locked. " }), s.lock_reason || "Locked.")) : null);
  }

  function paint(info) {
    const d = status.data;
    keepFocus(root, () => {
      if (!d) {
        list.replaceChildren(status.error ? problem(status.error, { onRetry: () => status.refresh(), title: "Status is unavailable" }) : skeleton(6));
        return;
      }
      const out = [];
      if (status.error) out.push(problem(status.error, { kind: "warn", title: "Showing the last good status", onRetry: () => status.refresh() }));
      let shown = 0;
      for (const [g, label] of GROUPS) {
        const items = d.services.filter((s) => (GROUPS.some(([k]) => k === s.group) ? s.group : "other") === g)
          .filter((s) => filter === "all" || (filter === "locked" ? s.locked : needsAttention(s)));
        if (!items.length) continue;
        shown += items.length;
        out.push(h("div", { class: "group-title" }, h("b", { text: label }), `${items.length}`),
          h("div", { class: "svc-list" }, items.map((s) => card(s, info && info.changed.has(s.id)))));
      }
      if (!shown) out.push(empty("circle-check", "No services in this filter", filter === "attention" ? "Nothing is down or unhealthy." : filter === "locked" ? "Nothing is locked." : "The status endpoint returned no services."));
      list.replaceChildren(...out);
    });
  }

  paint({ changed: new Set() });
  const off = status.subscribe(paint);
  return () => off();
}
