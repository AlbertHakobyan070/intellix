// Projects (docs/contracts/M7.md sections 3.2, 3.5, 4, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md section on Projects).
//
// mount(el, {params, signal}):
//   #/projects: GET /api/projects (ProjectList): a row per project linked to #/project/:slug (title, goal, the data policy
//     when it is not cloud_ok, the run count, the last run, "default"). MainButton "New project": a dialog for slug, title,
//     goal and policy, sent as PUT /api/projects/{slug}; creating works from anywhere (a new project holds no data).
//   #/project/:slug: GET /api/projects/{slug} (ProjectDetail) and GET /api/me: the project's facts, its newest runs as run
//     rows, "Edit" (title, goal, data policy) as a secondary button, and MainButton "New run in project" (#/new?project=).
//     The edit sends PUT /api/projects/{slug} {changed fields}. A looser data policy (section 3.5) is offered only when
//     MeOut.local is true and asks first; elsewhere it is not selectable and the dialog says "loosen it in the console on the
//     PC". A `conflict` shows "changed since you looked: reload" and reloads (S3-2).
import { ApiError, api, newKey } from "../api.js";
import { fmtTime, h, problemPanel, routeHref, setMainButton, toast } from "./common.js";
import { runRow } from "./runs.js";
import { ON_THE_PC, POLICY_RANK, RELOAD, ask, commit, field, looser } from "./settings.js";

const POLICIES = Object.keys(POLICY_RANK);
const SLUG = /^[a-z0-9][a-z0-9-]{1,39}$/;
const label = (policy) => policy.replace("_", " ");

function policyChip(policy) {
  const chip = h("span", "chip policy", label(policy));
  chip.title = "ProjectCard.data_policy";
  return chip;
}

function projectRow(p) {
  const row = h("li");
  const link = h("a", "run-row");
  link.setAttribute("href", routeHref(["project", p.project_id]));
  const facts = h("span", "run-m meta");
  const shown = h("span", "num", `${p.runs} run${p.runs === 1 ? "" : "s"} · last ${p.last_run_at ? fmtTime(p.last_run_at) : "never"}`);
  shown.title = "ProjectCard.runs · ProjectCard.last_run_at";
  facts.append(shown);
  if (p.data_policy !== "cloud_ok") facts.append(" ", policyChip(p.data_policy));
  const text = h("span", "run-t", p.title);
  if (p.default) {
    const d = h("span", "chip", "default");
    d.title = "ProjectCard.default";
    text.append(" ", d);
  }
  link.append(text, facts);
  if (p.goal) link.append(h("span", "proj-goal meta", p.goal));
  row.append(link);
  return row;
}

// The dialog both screens use: `fields` are {slug?, title, goal, policy} controls for `slug` (null: a new one).
function projectDialog({ project, local, onSend }) {
  const slug = h("input", "input mono");
  slug.setAttribute("aria-label", "Project id");
  slug.autocomplete = "off";
  const title = h("input", "input");
  title.setAttribute("aria-label", "Title");
  title.maxLength = 120;
  const goal = h("textarea", "input");
  goal.setAttribute("aria-label", "Goal");
  goal.rows = 3;
  goal.maxLength = 2000;
  const policy = h("select", "input");
  policy.setAttribute("aria-label", "Data policy");
  for (const p of POLICIES) {
    const refused = project && looser(project.data_policy, p) && !local;
    const opt = new Option(refused ? `${label(p)} (${ON_THE_PC})` : label(p), p, false, p === (project?.data_policy ?? "cloud_ok"));
    opt.disabled = refused;
    policy.append(opt);
  }
  const fields = [];
  if (!project) fields.push(field("Project id", slug, "a-z, 0-9 and -, 2 to 40 characters; it names the project's folder"));
  else { title.value = project.title; goal.value = project.goal; }
  fields.push(field("Title", title), field("Goal", goal), field("Data policy", policy,
    local ? "A looser policy asks you to confirm." : `A looser policy is refused here: ${ON_THE_PC}.`));
  let attempt = null;                                             // one Idempotency-Key per owner action, reused by its retries
  const dlg = ask({
    title: project ? "Edit project" : "New project",
    lead: project ? project.project_id : "A project holds a goal, a data policy and its runs.",
    fields,
    confirm: "Save",
    async onConfirm() {
      const err = (box, text) => { const e = box.closest(".field").querySelector(".err"); e.textContent = text; e.hidden = !text; return Boolean(text); };
      const bad = [
        !project && err(slug, SLUG.test(slug.value) ? "" : "Use a-z, 0-9 and -, 2 to 40 characters, starting with a letter or digit."),
        err(title, title.value.trim() ? "" : "A title is required."),
      ];
      if (bad.some(Boolean)) return false;
      const body = {};
      if (!project || title.value.trim() !== project.title) body.title = title.value.trim();
      if (!project || goal.value !== project.goal) body.goal = goal.value;
      if (!project || policy.value !== project.data_policy) body.data_policy = policy.value;
      if (!Object.keys(body).length) return true;
      const id = project?.project_id ?? slug.value;
      const sig = JSON.stringify([id, body]);
      if (!attempt || attempt.sig !== sig) attempt = { sig, key: newKey() };
      return onSend(id, body, project && looser(project.data_policy, policy.value), attempt.key, () => { attempt = null; });
    },
  });
  return dlg;
}

async function list(el, signal, redraw) {
  const [view, me] = await Promise.all([api("GET", "/api/projects", { signal }), api("GET", "/api/me", { signal })]);
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Projects"));
  const ul = h("ul", "runlist");
  ul.append(...view.projects.map(projectRow));
  page.append(head, view.projects.length ? ul : h("p", "meta empty", "No projects yet"));
  el.replaceChildren(page);
  setMainButton({
    text: "New project",
    onClick() {
      projectDialog({ project: null, local: me.local, async onSend(slug, body, _l, key, drop) { return write(slug, body, key, drop, signal, redraw); } });
    },
    signal,
  });
}

// One PUT and what it answered; true closes the dialog.
async function write(slug, body, key, drop, signal, redraw) {
  let out;
  try {
    out = await commit("PUT", `/api/projects/${encodeURIComponent(slug)}`, body, key, signal);
  } catch (e) {
    if (signal.aborted || e?.status === 401) return true;
    toast(e.message, "trap");
    return false;
  }
  if (out.kind === "conflict") { drop(); toast(RELOAD, "trap"); await redraw(); return true; }
  if (out.kind !== "done") {
    if (out.kind === "rejected") drop();                           // a rejected command answers a replayed key with itself
    toast(out.text, out.kind === "pending" ? "mech" : "trap");
    return out.kind === "pending";
  }
  toast(out.text, "info");
  await redraw();
  return true;
}

async function detail(el, slug, signal, redraw) {
  const [view, me] = await Promise.all([api("GET", `/api/projects/${encodeURIComponent(slug)}`, { signal }),
    api("GET", "/api/me", { signal })]);
  const p = view.project;
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", p.title));
  const facts = h("p", "meta");
  facts.append(h("span", "mono", p.project_id), " ", policyChip(p.data_policy));
  if (p.default) {
    const d = h("span", "chip", "default");
    d.title = "ProjectCard.default";
    facts.append(" ", d);
  }
  page.append(head, facts);
  if (p.goal) page.append(h("p", "proj-goal", p.goal));
  const folder = h("p", "meta");
  folder.append("Published under ", h("span", "mono", view.published_path), ` · ${p.runs} run${p.runs === 1 ? "" : "s"}`);
  folder.title = "ProjectDetail.published_path · ProjectCard.runs";
  const edit = h("button", "btn btn-s", "Edit");
  edit.type = "button";
  edit.addEventListener("click", () => projectDialog({ project: p, local: me.local, onSend(id, body, loosening, key, drop) {
    if (!loosening) return write(id, body, key, drop, signal, redraw);
    ask({ title: "Loosen the data policy?", lead: `${p.title} goes from ${label(p.data_policy)} to ${label(body.data_policy)}. Runs made after `
      + "this may leave the PC under the looser policy.", confirm: "Loosen and save", danger: true,
    onConfirm() { write(id, body, key, drop, signal, redraw); } });
    return true;
  } }));
  const runs = h("ul", "runlist");
  runs.append(...view.runs.map(runRow));
  const sec = h("h2", "sub", "Newest runs");
  const row = h("div", "btn-row");
  row.append(edit);
  page.append(folder, row, sec,
    view.runs.length ? runs : h("p", "meta empty", "No runs in this project yet"));
  el.replaceChildren(page);
  setMainButton({ text: "New run in project", onClick() { location.hash = routeHref(["new"], { project: p.project_id }); }, signal });
}

export async function mount(el, { params, signal }) {
  const redraw = async () => {
    try {
      await (params.slug ? detail(el, params.slug, signal, redraw) : list(el, signal, redraw));
    } catch (e) {
      if (signal.aborted || !(e instanceof ApiError) || e.status === 401) return;
      problemPanel(el, e, { retry: redraw });
    }
  };
  await (params.slug ? detail(el, params.slug, signal, redraw) : list(el, signal, redraw));
}
