// Cookbooks (docs/contracts/M7.md sections 3.2, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md: "compile preview with sample
// params"; docs/CONSOLE_UX_BRIEF.md section 8 for the tone).
//
// mount(el, {params, signal}):
//   #/cookbooks: GET /api/cookbooks (CookbookList), grouped by area; a row links to #/cookbook/:id with its title, id,
//     version, status and the lowest tier. A status other than "stable" is a warning badge.
//   #/cookbook/:id: GET /api/cookbooks/{id} (CookbookDetail): the card, the parameters and the steps as the front matter
//     writes them (tables), and the body, which is render.py's HTML (renderedHtml). MainButton "Compile preview": POST
//     /api/cookbooks/{id}/compile_preview {params, tier} with the sample values typed in the form (each parameter's own
//     default is prefilled; a blank one is left out); the answer shows its status, the digest, the steps by layer and the
//     compiler's messages. The preview is pure: it starts no run and writes nothing. No chart: nothing here is plotted.
import { ApiError, api } from "../api.js";
import { h, problemPanel, renderedHtml, routeHref, setMainButton } from "./common.js";

const TIERS = ["T0", "T1", "T2", "T3"];
const OUTCOME = { compiled: ["good", "Compiled"], needs_answers: ["warning", "Needs answers"], needs_choice: ["warning", "Needs a choice"],
  invalid: ["critical", "Invalid"] };
const shown = (v) => (v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

function badge(text, tone) {
  const b = h("span", "status status-badge", text);
  b.dataset.s = tone;
  return b;
}

function table(caption, rows, columns) {
  const wrap = h("div", "tw");
  const t = h("table");
  t.append(h("caption", "", caption));
  const head = h("tr");
  for (const c of columns) head.append(h("th", "", c));
  const thead = h("thead");
  thead.append(head);
  t.append(thead);
  const body = h("tbody");
  for (const r of rows) {
    const tr = h("tr");
    for (const c of columns) {
      const td = h("td", c === "id" || c === "name" ? "mono" : "", shown(r[c]));
      tr.append(td);
    }
    body.append(tr);
  }
  t.append(body);
  wrap.append(t);
  return wrap;
}

function listScreen(el, view) {
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Cookbooks"));
  page.append(head);
  if (!view.cookbooks.length) {
    page.append(h("p", "meta empty", "No cookbooks are mounted"));
    el.replaceChildren(page);
    return;
  }
  const areas = new Map();
  for (const c of view.cookbooks) areas.set(c.area, [...(areas.get(c.area) || []), c]);
  for (const [area, books] of [...areas].sort(([a], [b]) => a.localeCompare(b))) {
    const group = h("section", "cb-area");
    group.dataset.area = area;
    group.append(h("h2", "sub", area));
    const ul = h("ul", "runlist");
    for (const c of books) {
      const li = h("li");
      const link = h("a", "run-row");
      link.setAttribute("href", routeHref(["cookbook", c.cookbook_id]));
      const facts = h("span", "run-m meta");
      const st = badge(c.status, c.status === "stable" ? "good" : "warning");
      st.title = "CookbookCard.status";
      facts.append(h("span", "mono", c.cookbook_id), " ", h("span", "num", `v${c.version} · from ${c.tier_min}`), " ", st);
      link.append(h("span", "run-t", c.title), facts);
      li.append(link);
      ul.append(li);
    }
    group.append(ul);
    page.append(group);
  }
  el.replaceChildren(page);
}

// A parameter's control from its declared type; the value comes back typed, undefined when blank, {error} when wrong.
function control(p) {
  const type = String(p.type ?? "str").toLowerCase();
  const el = type.startsWith("bool") ? h("select", "input") : h("input", "input");
  if (type.startsWith("bool")) {
    for (const [v, t] of [["", "not set"], ["true", "true"], ["false", "false"]]) el.append(new Option(t, v));
    if (typeof p.default === "boolean") el.value = String(p.default);
  } else {
    if (["int", "integer", "float", "number"].includes(type)) { el.type = "number"; el.step = type.startsWith("int") ? "1" : "any"; }
    if (p.default !== undefined && p.default !== null) el.value = shown(p.default);
  }
  el.setAttribute("aria-label", `Parameter ${p.name}`);
  const read = () => {
    if (el.value === "") return undefined;
    if (type.startsWith("bool")) return el.value === "true";
    if (el.type === "number") {
      const n = Number(el.value);
      return Number.isFinite(n) ? n : { error: `${p.name} is not a number` };
    }
    return el.value;
  };
  return { el, read };
}

function result(out) {
  const box = h("section", "cb-result");
  box.dataset.status = out.status;
  const [tone, text] = OUTCOME[out.status] || ["warning", out.status];
  const head = h("div", "meta");
  head.append(badge(text, tone));
  if (out.digest) head.append(" digest ", h("span", "mono", out.digest.slice(0, 12)));
  box.append(head);
  for (const m of out.messages) {
    const strip = h("p", "strip", m);
    strip.dataset.name = "message";
    box.append(strip);
  }
  if (out.steps.length) box.append(table("Steps by layer", [...out.steps].sort((a, b) => a.depth - b.depth),
    ["depth", "step_id", "title", "kind", "side_effect_max"]));
  else box.append(h("p", "meta empty", "The compiler produced no steps"));
  return box;
}

async function detailScreen(el, id, signal) {
  const view = await api("GET", `/api/cookbooks/${encodeURIComponent(id)}`, { signal });
  const c = view.card;
  const page = h("div", "runs-page cb-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", c.title));
  const facts = h("p", "meta");
  facts.append(h("span", "mono", c.cookbook_id), ` · v${c.version} · ${c.area} · from ${c.tier_min} `,
    badge(c.status, c.status === "stable" ? "good" : "warning"));
  page.append(head, facts);

  const form = h("form", "cb-form");
  form.setAttribute("aria-label", "Compile preview");
  form.addEventListener("submit", (e) => e.preventDefault());
  const controls = view.params.map((p) => [p, control(p)]);
  const tier = h("select", "input");
  tier.setAttribute("aria-label", "Tier");
  for (const t of TIERS) tier.append(new Option(t, t, false, t === c.tier_min));
  const fields = h("div", "fields");
  for (const [p, ctl] of controls) {
    const box = h("label", "field");
    box.append(h("span", "field-l", `${p.name}${p.type ? ` (${p.type})` : ""}`), ctl.el);
    fields.append(box);
  }
  const tierBox = h("label", "field");
  tierBox.append(h("span", "field-l", "Tier"), tier);
  fields.append(tierBox);
  const out = h("div", "cb-out");
  out.setAttribute("aria-live", "polite");
  form.append(h("h2", "sub", "Compile preview"), h("p", "meta", "Sample values for the parameters; nothing is started or written."), fields);
  page.append(form, out);

  page.append(view.params.length ? table("Parameters", view.params, ["name", "type", "default"]) : h("p", "meta empty", "No parameters"));
  page.append(view.steps.length ? table("Steps", view.steps, ["id", "kind"]) : h("p", "meta empty", "No steps"));
  if (view.body_html) {
    const body = h("div", "art-html cb-body");
    renderedHtml(body, view.body_html);
    page.append(body);
  }
  el.replaceChildren(page);

  async function compile() {
    const values = {};
    for (const [p, ctl] of controls) {
      const v = ctl.read();
      if (v?.error) { out.replaceChildren(h("p", "strip", v.error)); return; }
      if (v !== undefined) values[p.name] = v;
    }
    try {
      out.replaceChildren(result(await api("POST", `/api/cookbooks/${encodeURIComponent(id)}/compile_preview`,
        { body: { params: values, tier: tier.value }, signal })));
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      problemPanel(out, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: compile });
    }
  }
  setMainButton({ text: "Compile preview", onClick: compile, signal });
}

export async function mount(el, { params, signal }) {
  if (params.id) { await detailScreen(el, params.id, signal); return; }
  listScreen(el, await api("GET", "/api/cookbooks", { signal }));
}
