// Runs (docs/contracts/M7.md section 30.3's 6.3, sections 3.3 and 6.2; docs/CONSOLE_DESIGN.md sections 5.1, 5.3 and 6; S1).
//
// mount(el, {query, signal}) for #/runs (?status=&project=&tier=): GET /api/projects (the project filter's choices) and
//   GET /api/runs with the query's filters (RunPage, newest first). "Older runs" asks the next page (before=next_before)
//   and adds it below. A filter is a route (routeHref), so each filtered list is a deep link. A refused read is the
//   router's problem panel (a 401 the expired panel). MainButton: "New request" (CONSOLE_DESIGN.md section 5.3).
//
// runRow(card) -> <li>: a RunCard as a row linked to #/run/:id: its title, status_label as a status badge, the tier, the
//   needs-you count, the ETA band, the effective data policy when it is not cloud_ok, and the meter. Home and Run use it.
// meter(usd, reserved, cap, source) -> element: the spend bar, the reserved part hatched after the spent one, and the
//   amounts; `source` (its title) names the served fields (CONSOLE_DESIGN.md section 6).
// statusBadge(card) -> element: a RunCard's status_label as a status badge (colour on the shape and edge, text in ink).
// eta(p50, p80) -> "~6–9 min" or null.
import { api } from "../api.js";
import { fmtUsd, h, problemPanel, routeHref, setMainButton } from "./common.js";

const TONE = { completed: "good", failed: "critical", cancelled: "idle", awaiting_gate: "warning", paused: "serious",
  paused_quota: "serious" };                                     // every other status is a run that moves: "good"
const FILTERS = [["status", "Status", ["active", "completed", "failed", "cancelled"]], ["tier", "Tier", ["T0", "T1", "T2", "T3"]]];

export function eta(p50, p80) {
  return p50 == null ? null : `~${Math.round(p50 / 60)}–${Math.round((p80 ?? p50) / 60)} min`;
}

export function meter(usd, reserved, cap, source) {
  const box = h("span", "run-meter");
  box.title = source;
  const bar = h("span", "bar");
  const spent = h("i");
  const held = h("i", "held");
  const part = (x) => (cap > 0 ? Math.min(100, (100 * Math.max(0, x)) / cap) : 0);
  spent.style.setProperty("--p", `${part(usd)}%`);
  held.style.setProperty("--p", `${Math.min(part(reserved), 100 - part(usd))}%`);
  bar.append(spent, held);
  const text = `${fmtUsd(usd)}${reserved > 0 ? ` + ${fmtUsd(reserved)} reserved` : ""}${cap > 0 ? ` / ${fmtUsd(cap)}` : ""}`;
  box.append(bar, h("span", "num", text));
  return box;
}

export function statusBadge(card) {
  const badge = h("span", "status status-badge", card.status_label);
  badge.dataset.s = TONE[card.status] ?? "good";
  badge.title = "RunCard.status_label";
  return badge;
}

export function runRow(card) {
  const row = h("li");
  const link = h("a", "run-row");
  link.setAttribute("href", routeHref(["run", card.run_id]));
  const facts = h("span", "run-m meta");
  const parts = [card.tier];
  const fields = ["RunCard.tier"];
  if (card.needs_you > 0) { parts.push(`needs you ${card.needs_you}`); fields.push("RunCard.needs_you"); }
  const band = eta(card.eta_p50_s, card.eta_p80_s);
  if (band) { parts.push(band); fields.push("RunCard.eta_p50_s–eta_p80_s"); }
  const shown = h("span", "num", parts.join(" · "));
  shown.title = fields.join(" · ");
  facts.append(shown, " ");
  if (card.data_policy !== "cloud_ok") {
    const policy = h("span", "chip policy", card.data_policy.replace("_", " "));
    policy.title = "RunCard.data_policy";
    facts.append(policy, " ");
  }
  facts.append(meter(card.usd, card.reserved_usd, card.cap_usd, "RunCard.usd + RunCard.reserved_usd / RunCard.cap_usd"));
  const status = statusBadge(card);
  status.classList.add("run-st");
  link.append(h("span", "run-t", card.title), facts, status);
  row.append(link);
  return row;
}

export async function mount(el, { query, signal }) {
  setMainButton({ text: "New request", onClick() { location.hash = "#/new"; }, signal });
  const chosen = {};
  for (const key of ["status", "project", "tier"]) if (query.get(key)) chosen[key] = query.get(key);
  const ask = (before) => {
    const q = new URLSearchParams(chosen);
    if (before) q.set("before", before);
    return api("GET", `/api/runs?${q}`, { signal });
  };
  const [projects, first] = await Promise.all([api("GET", "/api/projects", { signal }), ask(null)]);

  const form = h("form", "run-filters");
  form.setAttribute("aria-label", "Filters");
  const choices = [...FILTERS];
  choices.splice(1, 0, ["project", "Project", projects.projects.map((p) => [p.project_id, p.title])]);
  for (const [key, label, values] of choices) {
    const field = h("label", "", label);
    const select = h("select", "input");
    select.name = key;
    select.append(new Option("All", ""));
    for (const value of values) {
      const [id, name] = Array.isArray(value) ? value : [value, value];
      select.append(new Option(name, id, false, chosen[key] === id));
    }
    select.addEventListener("change", () => { location.hash = routeHref(["runs"], picked(form)); });
    field.append(select);
    form.append(field);
  }
  form.addEventListener("submit", (e) => e.preventDefault());

  const list = h("ul", "runlist");
  const note = h("div", "runs-note");
  const older = h("button", "btn btn-s", "Older runs");
  older.type = "button";
  let next = first.next_before;
  const add = (runs) => list.append(...runs.map(runRow));
  const more = async () => {
    older.disabled = true;
    try {
      const page = await ask(next);
      add(page.runs);
      next = page.next_before;
      note.replaceChildren();
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;           // left, or the expired panel shows
      problemPanel(note, e, { retry: more });
    } finally {
      older.disabled = false;
      older.hidden = next === null;
    }
  };
  older.addEventListener("click", more);
  older.hidden = next === null;
  add(first.runs);

  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h2", "", "Runs"));
  const empty = Object.keys(chosen).length ? "No runs match these filters" : "No runs yet";
  page.append(head, form, first.runs.length ? list : h("p", "meta empty", empty), note, older);
  el.replaceChildren(page);
}

// The chosen filters, or null for none (routeHref leaves the query out).
function picked(form) {
  const out = {};
  for (const select of form.querySelectorAll("select")) if (select.value) out[select.name] = select.value;
  return Object.keys(out).length ? out : null;
}
