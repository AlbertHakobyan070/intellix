// Ops (docs/contracts/M7.md sections 3.2, 3.3, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md F9).
//
// mount(el, {signal}) for #/ops: GET /api/ops (OpsView), read again every 15 s while the screen is open (a failed re-read keeps
//   the last answer and shows a strip that says so; the first read is the router's problem panel). Stat tiles (no chart: a
//   count is a number, CONSOLE_UX_BRIEF.md section 6): active runs, running steps, commands waiting and their oldest age, the
//   outbox's pending and failed rows and its oldest age. The health list gives each service and probe with a state badge
//   (a shape and a word, never colour alone: up, down, absent) and its age. A service that is down, an outbox with failed
//   rows, and each `live_polling:<reason>=<n>` counter in a detail are named degradation strips on top. No MainButton.
import { api } from "../api.js";
import { fmtDuration, fmtTime, h, namedState } from "./common.js";

const REFRESH_MS = 15000;
const TONE = { up: "good", down: "critical", absent: "idle" };
const age = (s) => (s === null ? "none" : fmtDuration(s));

function tile(key, value, sub, field) {
  const box = h("div", "kpi");
  const v = h("div", "kpi-v", value);
  v.title = field;
  box.append(h("div", "kpi-k", key), v);
  if (sub) box.append(h("div", "kpi-s", sub));
  return box;
}

function strip(text, name) {
  const s = h("p", "strip", text);
  s.dataset.name = name;
  return s;
}

function paint(view, stale) {
  const page = h("div", "runs-page ops-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Ops"));
  page.append(head);
  if (stale) page.append(strip(`The last refresh failed (${stale}); this is the answer of ${fmtTime(view.at)}.`, "stale"));
  for (const item of view.health.filter((i) => i.state === "down")) {
    page.append(strip(`${item.name} is down${item.detail ? `: ${item.detail}` : ""}`, "down"));
  }
  if (view.outbox_failed > 0) page.append(strip(`${view.outbox_failed} outbox row${view.outbox_failed === 1 ? "" : "s"} failed`, "outbox"));
  for (const item of view.health) {
    for (const part of item.detail.split(",").filter((d) => d.startsWith("live_polling:"))) {
      const [reason, n] = part.slice("live_polling:".length).split("=");
      page.append(strip(`Live updates fell back to polling (${reason}: ${n})`, "polling"));
    }
  }
  const tiles = h("div", "kpis");
  tiles.append(
    tile("Active runs", String(view.runs_active), "", "OpsView.runs_active"),
    tile("Running steps", String(view.steps_running), "", "OpsView.steps_running"),
    tile("Commands waiting", String(view.commands_new), `oldest ${age(view.commands_oldest_s)}`, "OpsView.commands_new, commands_oldest_s"),
    tile("Outbox pending", String(view.outbox_pending), `oldest ${age(view.outbox_oldest_s)}`, "OpsView.outbox_pending, outbox_oldest_s"),
    tile("Outbox failed", String(view.outbox_failed), "", "OpsView.outbox_failed"));
  page.append(tiles, h("p", "meta", `As of ${fmtTime(view.at)}`));
  if (!view.health.length) {
    page.append(namedState("empty", "No service has reported its health yet"));
    return page;
  }
  const list = h("ul", "health");
  list.setAttribute("aria-label", "Health");
  for (const i of view.health) {
    const li = h("li");
    li.dataset.name = i.name;
    const state = h("span", "status status-badge", i.state);
    state.dataset.s = TONE[i.state];
    const meta = [i.age_s === null ? "age n/a" : `age ${fmtDuration(i.age_s)}`, i.detail].filter(Boolean).join(" · ");
    li.append(h("span", "mono health-n", i.name), state, h("span", "meta health-m", meta));
    list.append(li);
  }
  page.append(h("h2", "sub", "Health"), list);
  return page;
}

export async function mount(el, { signal }) {
  let view = await api("GET", "/api/ops", { signal });
  el.replaceChildren(paint(view, null));
  const timer = setInterval(async () => {
    try {
      view = await api("GET", "/api/ops", { signal });
      el.replaceChildren(paint(view, null));
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      el.replaceChildren(paint(view, e.message));
    }
  }, REFRESH_MS);
  return () => clearInterval(timer);
}
