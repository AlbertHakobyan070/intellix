// Recipes (docs/contracts/M7.md sections 3.2, 6.5, 10 and 32.11's UX-8; docs/MINIAPP_APP_FLOW.md section 4; ADR-0018 3.2).
//
// mount(el, {params: {id}, query, signal}):
//   #/recipes (?area=&fit=&q=): GET /api/recipes with those filters (a search box, an area and a fit select; each change
//     reads the list again, the search debounced). A row is the recipe's title, its fit, what it is good for, and its
//     typical time and cost (labelled rough, as the recipe's `typical.label` says); it links to #/recipes/:id.
//   #/recipes?data_kind=tabular (the chat's data card button, which adds file=<hex>): the same list filtered by the kind,
//     each row to its recipe's page: a file named by its hash has no upload id, so nothing can be pinned (S3-1).
//   #/recipes?upload=<id>&project=<slug>&data_kind=tabular ("What can I do with it?", from Upload): GET
//     /api/recipes?data_kind= (the recipes whose cookbook takes the file's kind, not_a_fit left out, great first, then by
//     id) and GET /api/uploads/{id} for the file's name. A tap on a row opens #/new with the file and the recipe's cookbook
//     pinned (#/new?cookbook=&upload=&project=&text=<the recipe's title>&recipe=<id>); "Read the recipe" opens its page.
//   #/recipes/:id: GET /api/recipes/{id}: the card, the five sections (render.py's HTML, renderedHtml) and, without a file,
//     a form of the recipe's slots (each prefilled with its example or default; an enum as a select of its values; a
//     required slot left empty keeps the MainButton off, but an attachment slot, whose file is attached on New: an empty
//     one reads "the attached file", and an empty optional slot "not given"). MainButton "Use this recipe": with `upload` in the query it pins
//     as above; else it fills the recipe's `template` ({slot} by the form's values) and opens
//     #/new?text=<filled>&project=<slug> (section 6.5; M7-12's acceptance: every slot filled).
// States: the router's skeleton while the first read loads; "No recipes match" / "No recipe fits this file yet" (empty); a
// refused list read shows the problem panel in the list with "Try again" (error); a file whose upload cannot be read is
// named by its id (degraded); a 401 is the session's expired panel (api.js). No chart: nothing here is plotted.
import { ApiError, api } from "../api.js";
import { h, namedState, problemPanel, renderedHtml, routeHref, setMainButton } from "./common.js";

const FIT = { great: ["good", "Great fit"], with_care: ["warning", "Use with care"], not_a_fit: ["critical", "Not a fit"] };

function badge(fit) {
  const [tone, text] = FIT[fit] || ["warning", fit];
  const b = h("span", "status status-badge", text);
  b.dataset.s = tone;
  b.title = "Recipe.fit";
  return b;
}

// #/new's query with the file and the cookbook pinned (UX-8): the recipe's title is the run's request text, which the owner
// may edit there.
export function pinned(recipe, upload, project) {
  const query = { cookbook: recipe.cookbook, upload, text: recipe.title, recipe: recipe.id };
  if (project) query.project = project;
  return query;
}

// `keep`: the query a recipe's own page keeps (the project, and the file while choosing for one).
function row(entry, pin, keep) {
  const r = entry.recipe;
  const li = h("li");
  const link = h("a", "run-row");
  link.dataset.recipe = r.id;
  if (pin) link.setAttribute("href", routeHref(["new"], pinned(r, pin.upload, pin.project)));
  else link.setAttribute("href", routeHref(["recipes", r.id], keep));
  const facts = h("span", "run-m meta");
  facts.append(badge(r.fit), " ", h("span", "", r.good_for.slice(0, 2).join("; ")), " ",
    h("span", "num", `~${r.typical.eta} · $${r.typical.cost_usd} (${r.typical.label})`));
  link.append(h("span", "run-t", r.title), facts);
  li.append(link);
  if (pin) {
    const more = h("div", "btn-row");
    const about = h("a", "btn btn-s", "Read the recipe");
    about.setAttribute("href", routeHref(["recipes", r.id], keep));
    more.append(about);
    li.append(more);
  }
  return li;
}

async function listScreen(el, query, signal) {
  const upload = query.get("upload");
  const kind = query.get("data_kind");
  const pin = upload && kind ? { upload, project: query.get("project") } : null;
  const kept = [["project", query.get("project")], ["upload", pin ? upload : null]].filter(([, v]) => v);
  const keep = kept.length ? Object.fromEntries(kept) : null;
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", kind ? "What can I do with it?" : "Recipes"));
  page.append(head);
  const list = h("div", "cb-out");
  list.setAttribute("aria-live", "polite");
  let file = null;
  if (kind && !pin) {                                             // the chat's data card button: a file, no upload id
    page.append(h("p", "meta", "Recipes whose method takes this kind of file. To start one with it, attach the file on New "
      + "or send it with a request in the chat."));
  }
  if (pin) {
    const name = h("p", "meta");
    page.append(name);
    try {
      file = await api("GET", `/api/uploads/${encodeURIComponent(upload)}`, { signal });
      name.textContent = `For ${file.file_name}: recipes whose method takes a table. A tap starts a new run with it.`;
    } catch (e) {
      if (signal.aborted || e?.status === 401) throw e;
      name.textContent = `For upload ${upload} (its name could not be read: ${e.message}). A tap starts a new run with it.`;
    }
  }
  const filters = h("div", "run-filters");
  const q = h("input", "input");
  q.type = "search";
  q.setAttribute("aria-label", "Search recipes");
  q.placeholder = "Search";
  q.value = query.get("q") ?? "";
  const qLabel = h("label");
  qLabel.append("Search", q);
  const area = h("select", "input");                                    // the areas the answers held so far (the folders)
  const areas = new Set(query.get("area") ? [query.get("area")] : []);
  const fillAreas = () => area.replaceChildren(new Option("Every area", ""),
    ...[...areas].sort().map((a) => new Option(a, a, false, a === (area.value || query.get("area")))));
  fillAreas();
  const aLabel = h("label");
  aLabel.append("Area", area);
  const fit = h("select", "input");
  fit.append(new Option("Every fit", ""), ...Object.entries(FIT).filter(([k]) => !kind || k !== "not_a_fit")
    .map(([k, [, text]]) => new Option(text, k, false, k === query.get("fit"))));
  const fLabel = h("label");
  fLabel.append("Fit", fit);
  filters.append(qLabel, aLabel, fLabel);
  page.append(filters, list);
  el.replaceChildren(page);

  let seq = 0;
  async function load(first = false) {
    const mine = ++seq;
    const want = new URLSearchParams();
    if (q.value.trim()) want.set("q", q.value.trim());
    if (area.value) want.set("area", area.value);
    if (fit.value) want.set("fit", fit.value);
    if (kind) want.set("data_kind", kind);
    let view;
    try {
      view = await api("GET", `/api/recipes${want.size ? `?${want}` : ""}`, { signal });
    } catch (e) {
      if (first || signal.aborted || e?.status === 401) throw e;           // the first read is the router's panel
      if (mine === seq) problemPanel(list, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: load });
      return;
    }
    if (mine !== seq) return;
    const known = areas.size;
    for (const entry of view.recipes) areas.add(entry.area);
    if (areas.size !== known) fillAreas();
    if (!view.recipes.length) {
      list.replaceChildren(h("p", "meta empty", kind ? "No recipe fits this file yet" : "No recipes match"));
      return;
    }
    const ul = h("ul", "runlist");
    ul.append(...view.recipes.map((entry) => row(entry, pin, keep)));
    list.replaceChildren(ul);
  }
  let timer = 0;
  q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
  area.addEventListener("change", () => load());
  fit.addEventListener("change", () => load());
  signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  await load(true);
}

// The template with each {slot} replaced by its value (a slot the template does not name is left out).
export function filled(template, values) {
  return template.replace(/\{([a-z][a-z0-9_]*)\}/g, (all, name) => (name in values ? String(values[name]) : all));
}

function slotControl(name, slot) {
  const label = slot.required ? name.replaceAll("_", " ") : `${name.replaceAll("_", " ")} (optional)`;
  const box = h("label", "field");
  box.append(h("span", "field-l", label));
  const start = slot.example ?? slot.default;
  let el;
  if (slot.type === "enum") {
    el = h("select", "input");
    el.append(new Option(slot.required ? "Choose" : "Not set", ""));
    for (const v of slot.values) el.append(new Option(String(v), String(v), false, start !== null && String(v) === String(start)));
  } else {
    el = h("input", "input");
    el.type = slot.type === "number" ? "number" : "text";
    if (slot.type === "number") el.step = "any";
    if (slot.type === "attachment") el.placeholder = "the file's name: attach it on the next screen";
    if (start !== null && start !== undefined) el.value = String(start);
  }
  el.name = name;
  el.setAttribute("aria-label", label);
  box.append(el);
  return { box, el, read: () => el.value.trim() };
}

async function detailScreen(el, id, query, signal) {
  const view = await api("GET", `/api/recipes/${encodeURIComponent(id)}`, { signal });
  const r = view.recipe;
  const upload = query.get("upload");
  const project = query.get("project");
  const page = h("div", "runs-page cb-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", r.title));
  const facts = h("p", "meta");
  facts.append(badge(r.fit), ` ${view.area} · ${r.tier} · `, h("span", "mono", r.cookbook),
    ` · ~${r.typical.eta} · $${r.typical.cost_usd} (${r.typical.label})`);
  page.append(head, facts);
  const lists = [["Good for", r.good_for], ["Not for", r.not_for], ["Attach", r.attach], ["You get", r.you_get]];
  for (const [title, items] of lists) {
    if (!items.length) continue;
    page.append(h("h2", "sub", title));
    const ul = h("ul", "gate-list");
    for (const item of items) ul.append(h("li", "", item));
    page.append(ul);
  }
  const controls = [];
  if (!upload) {
    const form = h("div", "cb-form");
    form.append(h("h2", "sub", "Fill the request"),
      h("p", "meta", "The request this recipe writes for you. You can still edit it on the next screen."));
    const fields = h("div", "fields");
    for (const [name, slot] of Object.entries(r.slots)) {
      const c = slotControl(name, slot);
      c.el.addEventListener("input", () => primary());
      c.el.addEventListener("change", () => primary());
      controls.push([name, slot, c]);
      fields.append(c.box);
    }
    form.append(fields);
    page.append(form);
  }
  if (view.body_html) {
    const body = h("div", "art-html cb-body");
    renderedHtml(body, view.body_html);
    page.append(body);
  }
  el.replaceChildren(page);

  const values = () => {
    const out = {};
    for (const [name, slot, c] of controls) {
      const v = c.read();
      if (!v && slot.required && slot.type !== "attachment") return null;     // the file itself is attached on New
      out[name] = v || (slot.type === "attachment" ? "the attached file" : "not given");
    }
    return out;
  };
  function primary() {
    setMainButton({ text: "Use this recipe", enabled: Boolean(upload) || values() !== null, signal, onClick: () => {
      if (upload) { location.hash = routeHref(["new"], pinned(r, upload, project)); return; }
      const v = values();
      if (v === null) return;
      const q = { text: filled(r.template, v) };
      if (project) q.project = project;
      location.hash = routeHref(["new"], q);
    } });
  }
  primary();
}

export async function mount(el, { params, query, signal }) {
  if (params.id) { await detailScreen(el, params.id, query, signal); return; }
  await listScreen(el, query, signal);
}
