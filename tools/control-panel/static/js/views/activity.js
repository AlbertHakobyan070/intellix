/* Activity: per-service uptime bars (24 h or 7 d) from the panel's own status history, the incident list derived from it,
   and the audit log of every write action this panel performed. */
import { api } from "../api.js";
import { h, toMs, fmtDateMs, fmtDur } from "../util.js";
import { pageHead, sec, load, segment, empty, uptimeBar, fmtPct, problem, skeleton } from "../kit.js";
import { GROUPS } from "./overview.js";

export function mount(root) {
  let hours = 24;
  const histHost = h("div");
  const auditHost = h("div");
  const view = h("div", { class: "view enter-stagger" },
    pageHead("Operate", "Activity", "How long each service was up, from a sample every minute kept for seven days, and every action this panel took on the stack.",
      segment([["24", "24 hours"], ["168", "7 days"]], String(hours), (v) => { hours = Number(v); loadHist(); }, "History window")),
    sec("Uptime", "Service uptime", "Solid is up, hatched is down, dashed is unknown (the panel was not sampling). Percent is up time over known time.", histHost),
    sec("Incidents", "Outages in this window", "Each hatched stretch above, newest first.", h("div", { id: "incidents" })),
    sec("Audit", "Panel actions", "Appended for every POST or DELETE the panel performs, including failures. Newest first.", auditHost));
  root.append(view);
  const incHost = view.querySelector("#incidents");

  function axis(from, to) {
    const n = hours <= 24 ? 4 : 7;
    const span = toMs(to) - toMs(from);
    const ticks = [];
    for (let i = 0; i <= n; i++) {
      const t = toMs(from) + (span * i) / n;
      const lab = i === n ? "now" : hours <= 24 ? fmtDateMs(t).slice(11) : fmtDateMs(t).slice(5, 10);
      const el = h("span", { text: lab });
      el.style.setProperty("--x", `${(i / n) * 100}%`);
      ticks.push(el);
    }
    return h("div", { class: "axis", "aria-hidden": "true" }, ticks);
  }

  function render(d) {
    const svcs = d.services || [];
    const withData = svcs.filter((s) => s.segments && s.segments.length);
    if (!withData.length) {
      incHost.replaceChildren(empty("history", "No outages recorded", "No history yet."));
      return empty("history", "No history samples yet", "The panel samples /api/status every minute into a capped file. Come back after a few minutes; nothing is estimated in the meantime.");
    }
    const rows = [];
    const incidents = [];
    for (const [g, label] of GROUPS) {
      const items = svcs.filter((s) => (GROUPS.some(([k]) => k === s.group) ? s.group : "other") === g);
      if (!items.length) continue;
      rows.push(h("div", { class: "group-title" }, h("b", { text: label }), `${items.length}`));
      for (const s of items) {
        const u = uptimeBar(s.segments, d.from, d.to, s.name);
        u.node.classList.add("draw");
        for (const seg of s.segments || []) {
          if (seg.state !== "down") continue;
          const a = Math.max(toMs(d.from), toMs(seg.from)), b = Math.min(toMs(d.to), toMs(seg.to));
          if (b > a) incidents.push({ name: s.name, a, b });
        }
        rows.push(h("div", { class: "uprow" },
          h("b", { class: "m-name", text: s.name, title: s.id }),
          h("div", { class: "up-bar" }, u.node),
          h("span", { class: "up-pct mono", text: fmtPct(u.pct) }),
          h("span", { class: "up-out faint-s", text: u.outages ? `${u.outages} outage${u.outages === 1 ? "" : "s"}` : "no outage" })));
      }
    }
    incHost.replaceChildren(incidentList(incidents));
    return h("div", { class: "uptable" },
      h("div", { class: "uprow uphead", "aria-hidden": "true" }, h("span"), axis(d.from, d.to), h("span"), h("span")),
      rows,
      h("p", { class: "faint-s", text: `Window: ${fmtDateMs(toMs(d.from))} to ${fmtDateMs(toMs(d.to))}, one sample every ${d.step_s || 60} s.` }));
  }

  function incidentList(list) {
    if (!list.length) return empty("circle-check", "No outage in this window", "Every sampled service stayed up, or was unknown. Unknown time is shown dashed and is not counted as down.");
    list.sort((x, y) => y.b - x.b);
    return h("div", { class: "tw dense" }, h("table", null,
      h("thead", null, h("tr", null, ...["Service", "From", "To", "Lasted"].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, list.map((i) => h("tr", null, h("td", { class: "mono", text: i.name }), h("td", { class: "mono", text: fmtDateMs(i.a) }), h("td", { class: "mono", text: fmtDateMs(i.b) }), h("td", { class: "mono", text: fmtDur(i.b - i.a) }))))));
  }

  function loadHist() {
    incHost.replaceChildren(skeleton(1));
    load(histHost, () => api.get(`/api/history?hours=${hours}`), render, { skeletonCount: 4 });
  }

  /* audit log */
  let entries = [], okOnly = "all", aq = "";
  const body = h("div");
  function paintAudit() {
    const list = entries.filter((a) => (okOnly === "all" || (okOnly === "failed" ? !a.ok : a.ok)) && (!aq || `${a.action} ${a.target} ${a.message}`.toLowerCase().includes(aq)));
    body.replaceChildren(list.length ? h("div", { class: "tw dense audit-tw" }, h("table", null,
      h("thead", null, h("tr", null, ...["When", "Result", "Action", "Target", "Message"].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, list.map((a) => h("tr", null,
        h("td", { class: "mono nowrap", title: fmtDateMs(toMs(a.at)), text: `${fmtDateMs(toMs(a.at))}` }),
        h("td", null, h("span", { class: "status", "data-s": a.ok ? "good" : "critical", text: a.ok ? "ok" : "failed" })),
        h("td", { class: "mono", text: a.action }), h("td", { class: "mono", text: a.target || "" }), h("td", { text: a.message || "" })))),
      h("caption", { text: `${list.length} of ${entries.length} entries` })))
      : empty("history", entries.length ? "No entry matches" : "No actions recorded yet", entries.length ? "Clear the filter." : "Restarts, profile switches, presets and staging appear here once the panel performs them."));
  }
  const aSearch = h("input", { type: "search", class: "input", placeholder: "Filter the audit log", "aria-label": "Filter the audit log" });
  aSearch.addEventListener("input", () => { aq = aSearch.value.trim().toLowerCase(); paintAudit(); });
  auditHost.append(h("div", { class: "filters" }, segment([["all", "All"], ["ok", "OK"], ["failed", "Failed"]], okOnly, (v) => { okOnly = v; paintAudit(); }, "Filter by result"), aSearch), body);
  function loadAudit() {
    body.replaceChildren(skeleton(2));
    api.get("/api/audit?limit=200").then((d) => { entries = d.entries || []; paintAudit(); })
      .catch((e) => body.replaceChildren(problem(e, { title: "The audit log is unavailable", onRetry: loadAudit })));
  }

  loadHist();
  loadAudit();
  return () => {};
}
