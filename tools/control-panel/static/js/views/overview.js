/* Overview: KPI strip, attention items, grouped health matrix (state, 24 h uptime bar, CPU and memory meters), recent actions,
   milestone progress. Status polls on the configured interval; history refreshes each minute; stats every 10 s. */
import { api } from "../api.js";
import { status, cached, staged } from "../store.js";
import { h, ic, countUp, clock, keepFocus, fmtBytes, toMs, agoMs, fmtDateMs } from "../util.js";
import { pageHead, sec, problem, skeleton, stateEl, svcStatus, MILESTONES, setBar, btn, needsAttention, uptimeBar, fmtPct, meter, empty } from "../kit.js";

export const GROUPS = [["bot", "Bot"], ["database", "Database"], ["knowledge", "Knowledge"], ["models", "Models"], ["tests", "Tests"], ["panel", "Panel"], ["other", "Other"]];
export { needsAttention };

export function msProgress(items) {
  const c = { done: 0, live: 0, partial: 0, planned: 0 };
  for (const i of items) c[i.status] = (c[i.status] || 0) + 1;
  const total = items.length;
  const pct = total ? Math.round(((c.done + c.live + 0.5 * c.partial) / total) * 100) : 0;
  return { c, total, pct };
}

/* A milestone's own state from the registry's optional "milestones" list (features.json version 2): [label, status tag]. */
export const MS_STATE = { signed_off: ["signed off", "good"], closed: ["closed", "good"], live: ["live", "good"], building: ["building", "warning"], contract: ["contract", "idle"], planned: ["planned", "idle"] };
export function msInfo(f) { return Object.fromEntries((f.milestones || []).map((m) => [m.id, m])); }
export function msLabel(st) { return (MS_STATE[st] || [String(st).replace(/_/g, " "), "idle"]); }

export function mount(root) {
  let first = true;
  let drawn = false;
  let profile = { loading: true };
  let features = null;
  let hist = null, histErr = null;
  let stats = null, statsErr = null;
  let audit = null, auditErr = null;
  const kpis = h("div", { class: "kpis kpis-6" });
  const strip = h("div", { class: "matrix-groups" });
  const attn = h("div");
  const acts = h("div");
  const ms = h("div", { class: "ms-grid", "aria-busy": "true" }, skeleton(3));

  const view = h("div", { class: "view enter-stagger" },
    pageHead("Operate", "Everything the stack is doing, now", "Status polls on the interval set in Appearance. Locked rows stay visible on purpose: this panel acts only on safe, reversible things.",
      btn("Refresh now", { cls: "btn", icon: "refresh-cw", onclick: () => { status.refresh(); loadStats(); loadHist(); } })),
    sec("Headline", "At a glance", null, kpis),
    sec("Needs a look", "Attention items", "Down or unhealthy services first, then what is locked and why.", attn),
    sec("By group", "Service health", "State is a shape plus a word. The bar is the last 24 hours at one sample a minute: solid is up, hatched is down, dashed is unknown.", strip),
    sec("Audit", "Recent actions", "Every write this panel performed, newest first.", acts),
    sec("Progress", "Milestone progress", "Computed from the feature registry: done and live count fully, partial counts half.", ms));
  root.append(view);

  function kpi(k, valueNode, sub) {
    return h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: k }), h("span", { class: "kpi-v" }, valueNode), h("span", { class: "kpi-s" }, sub));
  }

  function gatewayPct() {
    const g = hist && hist.services.find((x) => x.id === "dsagents-gateway-1");
    return g ? uptimeBar(g.segments, hist.from, hist.to, g.name).pct : null;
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
      const gw = svcs.find((s) => s.id === "dsagents-gateway-1");

      const upN = h("span"), badN = h("span"), stN = h("span");
      const prof = profile.loading ? h("span", { class: "faint", text: "loading" }) : profile.error ? h("span", { class: "faint", text: "unavailable" }) : h("span", { class: "mono", text: profile.active });
      const gp = gatewayPct();
      kpis.replaceChildren(
        kpi("Services up", [upN, h("small", { text: `of ${svcs.length}` })], h("span", { text: "running or up, not unhealthy" })),
        kpi("Need attention", badN, h("span", { text: `${locked.length} locked on purpose` })),
        kpi("Telegram bot", gw ? stateEl(gw) : h("span", { class: "faint", text: "not found" }), h("span", { text: gw && gw.since ? `since ${agoMs(toMs(gw.since))}` : "gateway container" }), ),
        kpi("Bot uptime, 24 h", h("span", { class: "mono", text: histErr ? "n/a" : hist ? fmtPct(gp) : "..." }), histErr ? h("span", { text: histErr.message }) : h("a", { href: "#/activity", text: "Activity" })),
        kpi("Engine profile", prof, profile.error ? h("span", { text: profile.error }) : h("a", { href: "#/engines", text: "Models & engines" })),
        kpi("Staged changes", stN, h("a", { href: "#/staged", text: staged.error ? "unavailable" : "never applied by the panel" })));
      if (first) { countUp(upN, up); countUp(badN, bad.length); countUp(stN, staged.count); } else { upN.textContent = String(up); badN.textContent = String(bad.length); stN.textContent = String(staged.count); }

      attn.replaceChildren(attentionList(bad, locked));
      const byId = new Map(((hist && hist.services) || []).map((x) => [x.id, x]));
      const sMap = new Map(((stats && stats.containers) || []).map((c) => [c.id, c]));
      const sByName = new Map(((stats && stats.containers) || []).map((c) => [c.name, c]));
      const degraded = [];
      if (histErr) degraded.push(problem(histErr, { kind: "warn", title: "Status history is unavailable, so uptime bars are blank", onRetry: loadHist }));
      if (statsErr) degraded.push(problem(statsErr, { kind: "warn", title: "Container resource stats are unavailable", onRetry: loadStats }));
      const groups = GROUPS.map(([g, label]) => {
        const items = svcs.filter((s) => (GROUPS.some(([k]) => k === s.group) ? s.group : "other") === g);
        if (!items.length) return null;
        const badN2 = items.filter(needsAttention).length;
        return h("section", { class: "mg", "aria-label": label },
          h("h3", null, label, h("small", { text: `${items.length} service${items.length === 1 ? "" : "s"}${badN2 ? `, ${badN2} need attention` : ""}` })),
          h("div", { class: "mrow mhead", "aria-hidden": "true" }, h("span", { text: "Service" }), h("span", { text: "State" }), h("span", { text: "Uptime, 24 h" }), h("span", { text: "CPU" }), h("span", { text: "Memory" })),
          items.map((s) => matrixRow(s, info, byId.get(s.id), sMap.get(s.id) || sByName.get(s.name))));
      }).filter(Boolean);
      strip.replaceChildren(...degraded, ...groups);
      first = false;
    });
  }

  function matrixRow(s, info, hs, st) {
    let bar;
    if (hs) {
      const u = uptimeBar(hs.segments, hist.from, hist.to, s.name);
      if (!drawn) u.node.classList.add("draw");
      bar = h("span", { class: "m-up" }, u.node, h("small", { class: "mono", text: fmtPct(u.pct) }));
    } else bar = h("span", { class: "m-up faint-s", text: hist ? "no samples" : histErr ? "n/a" : "..." });
    let cpu = h("span", { class: "m-meter faint-s", text: s.kind === "container" ? (stats ? "no stats" : statsErr ? "n/a" : "...") : "not a container" });
    let mem = h("span", { class: "m-meter faint-s", text: "" });
    if (st) {
      cpu = h("span", { class: "m-meter" }, meter(st.cpu_pct, `${st.cpu_pct.toFixed(1)}%`, `${s.name} CPU`), h("small", { class: "mono", text: `${st.cpu_pct.toFixed(1)}%` }));
      const mp = st.mem_limit > 0 ? (st.mem_bytes / st.mem_limit) * 100 : 0;
      mem = h("span", { class: "m-meter" }, meter(mp, fmtBytes(st.mem_bytes), `${s.name} memory`), h("small", { class: "mono", text: fmtBytes(st.mem_bytes) }));
    } else mem = h("span", { class: "m-meter faint-s", text: cpu.textContent === "not a container" ? "" : cpu.textContent });
    return h("div", { class: "mrow", "data-changed": info && info.changed && info.changed.has(s.id) ? "1" : null },
      h("b", { class: "m-name", text: s.name, title: s.id }), stateEl(s), bar, cpu, mem);
  }

  function attentionList(bad, locked) {
    if (!bad.length && !locked.length) {
      return h("div", { class: "empty" }, ic("circle-check"), h("h3", { text: "Nothing needs attention" }), h("p", { text: "Every probed service is running or up and nothing is locked." }));
    }
    const ul = h("ul", { class: "attn" });
    for (const s of bad) ul.append(h("li", null, stateEl(s), h("div", null, h("b", { class: "mono", text: s.name }), h("p", { text: s.detail || "No detail from the probe." }))));
    for (const s of locked) ul.append(h("li", null, h("span", { class: "lock" }, ic("lock"), "locked"), h("div", null, h("b", { class: "mono", text: s.name }), h("p", { text: s.lock_reason || "Locked." }))));
    return ul;
  }

  function paintActs() {
    if (auditErr) { acts.replaceChildren(problem(auditErr, { kind: "warn", title: "The audit log is unavailable", onRetry: loadAudit })); return; }
    if (!audit) { acts.replaceChildren(skeleton(1)); return; }
    if (!audit.length) { acts.replaceChildren(empty("history", "No actions yet", "Restarts, profile switches, preset changes and staging appear here the moment the panel performs them.")); return; }
    acts.replaceChildren(h("ul", { class: "acts" }, audit.map((a) => h("li", null,
      h("span", { class: "mono faint-s", title: fmtDateMs(toMs(a.at)), text: agoMs(toMs(a.at)) }),
      h("span", { class: "status", "data-s": a.ok ? "good" : "critical", text: a.ok ? "ok" : "failed" }),
      h("span", null, h("b", { class: "mono", text: a.action }), " ", h("span", { class: "faint", text: a.target || "" }), h("small", { text: a.message || "" }))))),
      h("p", { class: "faint-s" }, h("a", { href: "#/activity", text: "Full audit log and uptime history" })));
  }

  function paintMs() {
    if (!features) return;
    ms.removeAttribute("aria-busy");
    const all = features.areas.flatMap((a) => a.items);
    const info = msInfo(features);
    ms.replaceChildren(...MILESTONES.map((m) => {
      const items = all.filter((i) => i.milestone === m);
      if (!items.length) return null;
      const p = msProgress(items);
      const bar = h("div", { class: "bar", role: "img", "aria-label": `${m} ${p.pct} percent` }, h("i"));
      setBar(bar, p.pct);
      return h("div", { class: "ms" }, h("div", { class: "ms-top" }, h("b", { text: m }), h("span", { text: info[m] ? `${msLabel(info[m].state)[0]}, ${p.pct}%` : `${p.pct}%` })), bar,
        h("small", { text: `${p.c.done + p.c.live} done or live, ${p.c.partial} partial, ${p.c.planned} planned` }));
    }).filter(Boolean));
  }

  const noInfo = { changed: new Set() };
  const loadHist = () => api.get("/api/history?hours=24").then((d) => { hist = d; histErr = null; }).catch((e) => { histErr = e; }).finally(() => { paint(noInfo); drawn = !!hist; });
  const loadStats = () => api.get("/api/stats").then((d) => { stats = d; statsErr = null; }).catch((e) => { statsErr = e; }).finally(() => paint(noInfo));
  const loadAudit = () => api.get("/api/audit?limit=6").then((d) => { audit = d.entries || []; auditErr = null; }).catch((e) => { auditErr = e; }).finally(paintActs);

  api.get("/api/engines").then((e) => { profile = { active: e.active_profile }; paint(noInfo); })
    .catch((e) => { profile = { error: e.message }; paint(noInfo); });
  cached("/api/features").then((f) => { features = f; paintMs(); })
    .catch((e) => ms.replaceChildren(problem(e, { title: "Feature registry unavailable" })));
  loadHist(); loadStats(); loadAudit(); paintActs();

  paint(noInfo);
  const off = status.subscribe(paint);
  const offStaged = staged.subscribe(() => paint(noInfo));
  const t1 = setInterval(() => { if (!document.hidden) loadStats(); }, 10000);
  const t2 = setInterval(() => { if (!document.hidden) { loadHist(); loadAudit(); } }, 60000);
  return () => { off(); offStaged(); clearInterval(t1); clearInterval(t2); };
}
