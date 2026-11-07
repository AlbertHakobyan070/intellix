/* Overview: health strip by group, active profile, milestone progress (from the registry), attention items. */
import { api } from "../api.js";
import { status, cached } from "../store.js";
import { h, ic, countUp, clock, keepFocus } from "../util.js";
import { pageHead, sec, problem, skeleton, stateEl, svcStatus, MILESTONES, setBar, btn } from "../kit.js";

export const GROUPS = [["bot", "Bot"], ["database", "Database"], ["knowledge", "Knowledge"], ["models", "Models"], ["tests", "Tests"], ["panel", "Panel"], ["other", "Other"]];

function needsAttention(s) {
  return ["down", "exited", "restarting", "unknown"].includes(s.state) || ["unhealthy", "starting"].includes(s.health);
}

export function msProgress(items) {
  const c = { done: 0, live: 0, partial: 0, planned: 0 };
  for (const i of items) c[i.status] = (c[i.status] || 0) + 1;
  const total = items.length;
  const pct = total ? Math.round(((c.done + c.live + 0.5 * c.partial) / total) * 100) : 0;
  return { c, total, pct };
}

export function mount(root, ctx) {
  let first = true;
  const kpis = h("div", { class: "kpis" });
  const strip = h("div", { class: "strip" });
  const attn = h("div");
  const ms = h("div", { class: "ms-grid", "aria-busy": "true" }, skeleton(3));
  let profile = { loading: true };
  let features = null;

  const view = h("div", { class: "view enter-stagger" },
    pageHead("Station 01", "Everything the stack is doing, now", "Status polls on the interval set in Settings. Locked rows are visible on purpose: v0.1 acts only on safe, reversible things.",
      btn("Refresh now", { cls: "btn", icon: "refresh-cw", onclick: () => status.refresh() })),
    sec("Headline", "At a glance", null, kpis),
    sec("Needs a look", "Attention items", "Down or unhealthy services first, then what is locked and why.", attn),
    sec("By group", "Service health", "State is always a shape plus a word; colour is secondary.", strip),
    sec("Progress", "Milestone progress", "Computed from the feature registry: done and live count fully, partial counts half.", ms));
  root.append(view);

  function kpi(k, valueNode, sub) {
    return h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: k }), h("span", { class: "kpi-v" }, valueNode), h("span", { class: "kpi-s" }, sub));
  }

  function paint(info) {
    const d = status.data;
    keepFocus(root, () => {
      if (!d) {
        kpis.replaceChildren(skeleton(1));
        strip.replaceChildren(skeleton(3));
        attn.replaceChildren(status.error ? problem(status.error, { onRetry: () => status.refresh(), title: "Status is unavailable" }) : skeleton(1));
        return;
      }
      const svcs = d.services;
      const up = svcs.filter((s) => svcStatus(s).data === "good").length;
      const bad = svcs.filter(needsAttention);
      const locked = svcs.filter((s) => s.locked);

      const upN = h("span"), badN = h("span");
      const prof = profile.loading ? h("span", { class: "faint", text: "loading" }) : profile.error ? h("span", { class: "faint", text: "unavailable" }) : h("span", { class: "mono", text: profile.active });
      kpis.replaceChildren(
        kpi("Services up", [upN, h("small", { text: `of ${svcs.length}` })], h("span", { text: "running or up, not unhealthy" })),
        kpi("Need attention", badN, h("span", { text: `${locked.length} locked on purpose` })),
        kpi("Active engine profile", prof, profile.error ? h("span", { text: profile.error }) : h("a", { href: "#/engines", text: "Models & engines" })),
        kpi("Last refresh", h("span", { class: "mono", text: d.at ? clock(new Date(d.at)) : clock(status.lastOk) }), h("span", { text: status.error ? "latest poll failed" : "polling" })));
      if (first) { countUp(upN, up); countUp(badN, bad.length); } else { upN.textContent = String(up); badN.textContent = String(bad.length); }

      attn.replaceChildren(attentionList(bad, locked));
      strip.replaceChildren(...GROUPS.map(([g, label]) => {
        const items = svcs.filter((s) => (GROUPS.some(([k]) => k === s.group) ? s.group : "other") === g);
        if (!items.length) return null;
        return h("div", { class: "strip-group" }, h("h3", { text: label }),
          h("ul", null, items.map((s) => h("li", { "data-changed": info && info.changed.has(s.id) ? "1" : null }, h("b", { text: s.name }), stateEl(s)))));
      }).filter(Boolean));
      first = false;
    });
  }

  function attentionList(bad, locked) {
    if (!bad.length && !locked.length) {
      return h("div", { class: "empty" }, ic("circle-check"), h("h3", { text: "Nothing needs attention" }), h("p", { text: "Every probed service is running or up and nothing is locked." }));
    }
    const ul = h("ul", { class: "attn" });
    for (const s of bad) ul.append(h("li", null, stateEl(s), h("div", null, h("b", { class: "mono", text: s.name }), h("p", { text: s.detail || "No detail from the probe." }))));
    for (const s of locked) ul.append(h("li", null, h("span", { class: "lock" }, ic("lock"), "locked"), h("div", null, h("b", { class: "mono", text: s.name }), h("p", { text: s.lock_reason || "Locked in v0.1." }))));
    return ul;
  }

  function paintMs() {
    if (!features) return;
    ms.removeAttribute("aria-busy");
    const all = features.areas.flatMap((a) => a.items);
    ms.replaceChildren(...MILESTONES.map((m) => {
      const items = all.filter((i) => i.milestone === m);
      if (!items.length) return null;
      const p = msProgress(items);
      const bar = h("div", { class: "bar", role: "img", "aria-label": `${m} ${p.pct} percent` }, h("i"));
      setBar(bar, p.pct);
      return h("div", { class: "ms" }, h("div", { class: "ms-top" }, h("b", { text: m }), h("span", { text: `${p.pct}%` })), bar,
        h("small", { text: `${p.c.done + p.c.live} done or live, ${p.c.partial} partial, ${p.c.planned} planned` }));
    }).filter(Boolean));
  }

  api.get("/api/engines").then((e) => { profile = { active: e.active_profile }; paint({ changed: new Set() }); })
    .catch((e) => { profile = { error: e.message }; paint({ changed: new Set() }); });
  cached("/api/features").then((f) => { features = f; paintMs(); })
    .catch((e) => ms.replaceChildren(problem(e, { title: "Feature registry unavailable" })));

  paint({ changed: new Set() });
  const off = status.subscribe(paint);
  return () => off();
}
