// New (docs/contracts/M7.md sections 3.2, 6.3, 6.5, 32.3, 32.6, 32.7 and 32.11's UX-8; docs/MINIAPP_APP_FLOW.md F2;
// ADR-0018 3.2-3.4).
//
// mount(el, {query, signal}) for #/new (?text=&project=, and for a pinned recipe ?cookbook=&upload=&recipe=):
// - Reads GET /api/projects (the picker preselects `project`, else the ProjectCard whose `default` is true), and when pinned
//   GET /api/cookbooks/{cookbook} and GET /api/uploads/{upload}. A refusal is the router's problem panel.
// - The request text (prefilled from `text`; 1..4096 characters) and, unpinned, an optional tier and attachments: a
//   file is loaded with import("./upload.js") on the first attach (section 6.5); when that import fails New drops the
//   attachment, disables attaching and shows "Attachments are not available yet", and still starts runs without files.
//   As the owner types (debounced), POST /api/requests/dry_run gives the tier, the best cookbook, the tier's budget cap,
//   the ETA and the data policy; a refused dry run is named ("No estimate: ...") and blocks nothing.
// - Pinned (a recipe tap; section 32.6): the cookbook's params as section 32.3's controls (label, plain line or the named
//   note, the default selected and named, a closed Technical toggle with the technical line, the description and the param
//   id): an enum's values and a bool's Yes/No as radios, int and float as number boxes with min and max, date as a date box,
//   a column type as a text box (comma-separated for a list) with the named state "Columns are not listed here yet": New
//   never reads GET /api/artifacts/<ref>/preview, which serves rows and records `data.rows_viewed` under cloud_ok (section
//   32.9), and the api has no rows-free columns read yet (UX-8's review, the lead's blocker). Only a value that
//   differs from the default is sent; a required one left empty is asked by the run (its question card). The tier is T1.
//   The project is the upload's. The preview (POST /api/cookbooks/{id}/compile_preview with the upload; debounced on each
//   change) shows the outcome, the steps by title, the compile-time method choices (the pick, its rule, why not the others,
//   its source) and each late choice ("Chosen after the run profiles your data, by <table>" with the rows that can still
//   match, none picked), with the dry run's cap, ETA and data policy. A refused preview is its problem panel with a retry.
// - MainButton "Start", the screen's one write: each attached file goes up with uploadFile(file, {projectId, staged: true})
//   (no request: a caption would start a run of its own, section 7.2; staged: no data card run, section 32's note of
//   2026-11-26) and its ingest is awaited (GET /api/commands/{id} every 2 s; a rejected one shows its message and sends no
//   run); then POST /api/runs (StartRunIn: text, project_id, tier, uploads, and pinned cookbook and params) with one
//   Idempotency-Key per Start, a 409 retried with the same key; its start_run command is awaited and #/run/<id> opens.
//   With a file attached and no project chosen Start stays off. A file already sent is not sent again by a retried Start.
// - States: the router's skeleton while the first reads load; "No projects yet" (empty, files need one); the named
//   degradations above; a refused write is the problem panel under the form, which keeps what the owner typed (error); a
//   401 is the session's expired panel (api.js). No chart: nothing here is plotted.
import { ApiError, api, newKey } from "../api.js";
import { fmtDuration, fmtUsd, h, namedState, problemPanel, routeHref, setMainButton, skeleton } from "./common.js";

const DRY_MS = 600;
const PREVIEW_MS = 500;
const POLL_MS = 2000;
const CONFLICT_TRIES = 5;
const COLUMN_TYPES = new Set(["column_ref", "column_list", "list[column_ref]"]);      // engine/questions.py COLUMN_TYPES
const OUTCOME = { compiled: ["good", "Compiled"], needs_answers: ["warning", "Needs answers"],
  needs_choice: ["warning", "Needs a choice"], invalid: ["critical", "Cannot run"] };

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
const show = (v) => (v === null || v === undefined ? "none" : typeof v === "object" ? JSON.stringify(v) : String(v));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const size = (n) => (n < 1048576 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1)} MB`);
const titled = (node, source) => { if (source) node.title = source; return node; };   // the value's served field

function badge(text, tone) {
  const b = h("span", "status status-badge", text);
  b.dataset.s = tone;
  return b;
}

function labelled(text, control) {
  const label = h("label");
  label.append(text, control);
  return label;
}

function range(min, max) {
  return min != null && max != null ? `From ${min} to ${max}` : min != null ? `At least ${min}` : max != null ? `At most ${max}` : "";
}

// One native control for a cookbook param (section 32.3's kinds); read() is the value, undefined while empty or invalid.
function control(p, id, changed) {
  const box = h("div", "gate-control");
  const label = p.label ?? p.name;
  const start = p.default ?? undefined;
  const choices = p.type === "bool" ? [{ value: true, label: "Yes" }, { value: false, label: "No" }]
    : p.type === "enum" ? (p.values ?? []).map((v) => ({ value: v, label: p.value_labels?.[v] ?? String(v) })) : [];
  if (choices.length) {
    let chosen = choices.findIndex((c) => same(c.value, start));
    choices.forEach((c, i) => {
      const row = h("label", "gate-opt");
      const radio = h("input");
      radio.type = "radio";
      radio.name = id;
      radio.checked = i === chosen;
      radio.addEventListener("change", () => { chosen = i; changed(); });
      row.append(radio, titled(h("span", "", c.label), p.value_labels ? "CookbookDetail.params[].value_labels" : null));
      box.append(row);
    });
    return { node: box, read: () => (chosen < 0 ? undefined : choices[chosen].value), bad: () => false };
  }
  const input = h("input", "input");
  input.name = id;
  input.setAttribute("aria-label", label);
  input.autocomplete = "off";
  const number = p.type === "int" || p.type === "float";
  input.type = number ? "number" : p.type === "date" ? "date" : "text";
  if (number) {
    input.step = p.type === "int" ? "1" : "any";
    if (p.min != null) input.min = String(p.min);
    if (p.max != null) input.max = String(p.max);
  }
  const list = p.type === "column_list" || p.type === "list[column_ref]";
  if (start !== undefined) input.value = Array.isArray(start) ? start.join(", ") : typeof start === "object" ? JSON.stringify(start) : String(start);
  input.addEventListener("input", () => { input.setAttribute("aria-invalid", String(!input.validity.valid)); changed(); });
  box.append(input);
  const hint = number ? range(p.min, p.max) : list ? "Column names, separated by commas" : "";
  if (hint) box.append(h("span", "hint meta", hint));
  const read = () => {
    const text = input.value.trim();
    if (!text || !input.validity.valid) return undefined;
    if (number) return Number(text);
    if (list) return text.split(",").map((s) => s.trim()).filter(Boolean);
    if (p.type === "json") { try { return JSON.parse(text); } catch { return text; } }
    return text;
  };
  return { node: box, read, bad: () => !input.validity.valid };
}

function technical(lines) {
  const box = h("details", "acc gate-tech");
  const summary = h("summary");
  summary.append(h("span", "acc-t", "Technical"));
  const body = h("div", "acc-b");
  for (const [text, source] of lines) if (text) body.append(titled(h("p", "meta", text), source));
  box.append(summary, body);
  return box;
}

function pick(selected) {                                       // a MethodChoice's or a row's chosen output, by its name
  const out = selected["out.test"] ?? Object.entries(selected).find(([k]) => k.startsWith("out."))?.[1];
  return out ?? Object.values(selected)[0] ?? "";
}

function previewBox(out) {
  const box = h("section", "cb-result gate-body");
  box.dataset.status = out.status;
  const [tone, text] = OUTCOME[out.status] || ["warning", out.status];
  const head = h("p", "meta");
  head.append(titled(badge(text, tone), "CompilePreviewOut.status"));
  box.append(head);
  for (const m of out.messages) {
    if (m.startsWith("cookbook_unbindable:")) {
      const c = h("div", "callout");
      c.dataset.kind = "trap";
      c.dataset.name = "unbindable";
      const t = h("h4", "", "This recipe");
      t.append(h("i", "", "cannot use the file you chose"));
      c.append(t, h("p", "", m.slice("cookbook_unbindable:".length).trim()));
      box.append(c);
    } else {
      box.append(titled(h("p", "strip", m), "CompilePreviewOut.messages"));
    }
  }
  if (out.steps.length) {
    box.append(h("h3", "pane-head", "Steps"));
    const ol = h("ol", "gate-steps");
    for (const s of out.steps) {
      const li = h("li");
      li.append(titled(h("span", "run-t", s.title), "CompilePreviewOut.steps[].title"),
        h("span", "meta num", [s.step_id, s.agent].filter(Boolean).join(" · ")));
      ol.append(li);
    }
    box.append(ol);
  }
  if (out.choices.length) {
    box.append(h("h3", "pane-head", "Methods chosen now"));
    const ul = h("ul", "gate-list");
    for (const c of out.choices) {
      const li = h("li");
      li.dataset.name = c.choice_id;
      li.append(titled(h("span", "", `${pick(c.selected)}, by ${c.table} (rule ${c.rule_id})`), "MethodChoice.selected, table, rule_id"));
      if (c.why_not) li.append(titled(h("p", "meta", `Why not the others: ${c.why_not}`), "MethodChoice.why_not"));
      if (c.source) li.append(titled(h("p", "meta", `Source: ${c.source}`), "MethodChoice.source"));
      ul.append(li);
    }
    box.append(ul);
  }
  for (const late of out.late_choices) {
    const sec = h("div");
    sec.dataset.name = `${late.step_id}:${late.table}`;
    sec.append(titled(h("h3", "pane-head", `Chosen after the run profiles your data, by ${late.table}`), "LateChoice.table"));
    const ul = h("ul", "gate-list");
    for (const row of late.candidates) {
      const li = h("li");
      li.append(h("span", "", `${pick(row)} (rule ${row.rule_id})`));
      if (row.why_not) li.append(h("p", "meta", row.why_not));
      ul.append(li);
    }
    sec.append(ul);
    box.append(sec);
  }
  return box;
}

function estimateLine(d) {
  const eta = d.estimate.eta_p50_s == null ? "no estimate yet"
    : `~${fmtDuration(d.estimate.eta_p50_s)}${d.estimate.eta_p80_s == null ? "" : `, at the latest ~${fmtDuration(d.estimate.eta_p80_s)}`}`
      + ` (rough estimate, ${d.estimate.eta_source})`;
  const dl = h("dl", "run-facts");
  const rows = [["Tier", `${d.tier}${d.confidence == null ? "" : ` (rules, confidence ${d.confidence.toFixed(2)})`}`, "DryRunOut.tier"],
    ["Cookbook", d.cookbooks[0] ?? "none matched yet", "DryRunOut.cookbooks"],
    ["Budget cap", `${fmtUsd(d.estimate.cap_usd)} (the ${d.tier} run's cap, not a cost estimate)`, "DryRunOut.estimate.cap_usd"],
    ["Time", eta, "DryRunOut.estimate.eta_p50_s, eta_p80_s"], ["Data policy", d.data_policy, "DryRunOut.data_policy"]];
  for (const [term, value, source] of rows) dl.append(h("dt", "", term), titled(h("dd", "", value), source));
  dl.dataset.name = "estimate";
  return dl;
}

export async function mount(el, { query, signal }) {
  const cookbookId = query.get("cookbook");
  const uploadId = cookbookId ? query.get("upload") : null;
  const [{ projects }, book, file] = await Promise.all([
    api("GET", "/api/projects", { signal }),
    cookbookId ? api("GET", `/api/cookbooks/${encodeURIComponent(cookbookId)}`, { signal }) : null,
    uploadId ? api("GET", `/api/uploads/${encodeURIComponent(uploadId)}`, { signal }) : null]);
  const pinned = book !== null;
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "New request"));
  page.append(head);
  if (pinned) {
    page.append(titled(h("p", "meta", `Recipe method: ${book.card.title} (${book.card.cookbook_id}, v${book.card.version}). `
      + "The crew follows it without classifying your request."), "CookbookDetail.card"));
  }

  // ---- the request, the project, the tier ----------------------------------------------------------------------------------
  const ask = h("fieldset", "gate-q");
  const text = h("textarea", "input");
  text.rows = 3;
  text.maxLength = 4096;
  text.setAttribute("aria-label", "What should the crew do?");
  text.value = query.get("text") ?? "";
  ask.append(h("legend", "gate-q-text", "What should the crew do?"), text);
  const filters = h("div", "run-filters");
  const project = h("select", "input");
  project.name = "project";
  const wanted = query.get("project");
  const chosen = projects.find((p) => p.project_id === wanted) ?? projects.find((p) => p.default);
  if (!chosen) project.append(new Option("Choose a project", ""));
  for (const p of projects) project.append(new Option(`${p.title} (${p.project_id}) · ${p.data_policy}`, p.project_id, false, p === chosen));
  if (uploadId) project.disabled = true;                          // the attached file lives in its project
  filters.append(labelled("Project", project));
  let tier = null;
  if (!pinned) {
    tier = h("select", "input");
    tier.name = "tier";
    tier.append(new Option("Let the crew decide", ""), ...["T1", "T2", "T3"].map((t) => new Option(t, t)));
    filters.append(labelled("Tier", tier));
  }
  const asked = h("div", "gate-body");                            // the kit's fieldset reset applies inside .gate-body
  asked.append(ask);
  page.append(asked, filters);
  if (!projects.length) page.append(namedState("empty", "No projects yet: a run goes into the default project; files need one."));
  if (uploadId && !chosen) page.append(namedState("project", "The file's project is not in the list: open it from Upload again."));

  // ---- attachments -------------------------------------------------------------------------------------------------------
  let uploader = null;                                            // views/upload.js, once loaded
  const files = [];                                               // [File]
  const sent = new Map();                                         // File -> upload id: a retried Start does not resend it
  const attach = h("div", "cb-form");
  const fileList = h("ul", "gate-list");
  if (file) {
    attach.append(h("h2", "sub", "File"), titled(h("p", "meta", `${file.file_name} · ${size(file.size_bytes)}`),
      "UploadOut.file_name, size_bytes"));
  } else if (!pinned) {
    const input = h("input", "input");
    input.type = "file";
    input.multiple = true;
    input.setAttribute("aria-label", "Attach files");
    input.addEventListener("change", async () => {
      const chosenFiles = [...input.files];
      input.value = "";
      if (!uploader) {
        try {
          uploader = await import("./upload.js");
          if (typeof uploader.uploadFile !== "function") throw new TypeError("views/upload.js exports no uploadFile");
        } catch {
          uploader = null;
          input.disabled = true;
          attach.append(namedState("unavailable", "Attachments are not available yet"));
          return;
        }
      }
      const room = 20 - files.length;                             // StartRunIn.uploads: at most 20
      files.push(...chosenFiles.slice(0, room));
      attach.querySelector("[data-code=too_many]")?.remove();
      if (chosenFiles.length > room) {
        attach.append(namedState("too_many", `A run takes at most 20 files: ${chosenFiles.length - room} not attached.`));
      }
      paintFiles();
      changed();
    });
    attach.append(labelled("Attach files", input), fileList);
  }
  page.append(attach);
  function paintFiles() {
    fileList.replaceChildren(...files.map((f, i) => {
      const li = h("li");
      li.append(h("span", "", `${f.name} · ${size(f.size)}`));
      const drop = h("button", "btn btn-s", "Remove");
      drop.type = "button";
      drop.setAttribute("aria-label", `Remove ${f.name}`);
      drop.addEventListener("click", () => { files.splice(i, 1); paintFiles(); changed(); });
      li.append(" ", drop);
      return li;
    }));
  }

  // ---- the pinned cookbook's params --------------------------------------------------------------------------------------
  const reads = [];                                               // [param, control]
  const form = h("div", "gate-body");
  form.dataset.name = "params";
  if (pinned && book.params.length) {
    form.append(h("h2", "sub", "Settings"), h("p", "meta",
      "Each is set to its default. Change what should differ; one left empty that the method needs is asked when the run starts."));
    const model = "CookbookDetail.params[]";
    for (const p of book.params) {
      const id = `${book.card.cookbook_id}.${p.name}`;
      const set = h("fieldset", "gate-q");
      set.dataset.name = p.name;
      set.append(titled(h("legend", "gate-q-text", `${p.label ?? p.name}${p.required ? "" : " (optional)"}`), `${model}.label`));
      if (p.explain?.plain) set.append(titled(h("p", "gate-plain", p.explain.plain), `${model}.explain.plain`));
      else set.append(namedState("no_plain_explanation", "No plain explanation yet: this setting comes from a draft method."));
      const c = control(p, id, changed);
      set.append(c.node);
      if (COLUMN_TYPES.has(p.type)) {                             // no rows-free columns read yet (see the header)
        set.append(namedState("columns_unlisted",
          "Columns are not listed here yet: type the column name as the file's data card shows it."));
      }
      const def = p.default === undefined || p.default === null ? "No default: the run asks you if it is needed."
        : `Default: ${p.type === "bool" ? (p.default ? "Yes" : "No") : p.value_labels?.[p.default] ?? show(p.default)}`;
      set.append(titled(h("p", "meta gate-default", def), `${model}.default`));
      set.append(technical([[p.explain?.technical, `${model}.explain.technical`], [p.description, `${model}.description`],
        [`Parameter: ${id}`, "CookbookCard.cookbook_id, CookbookDetail.params[].name"]]));
      reads.push([p, c]);
      form.append(set);
    }
    page.append(form);
  }
  const params = () => {                                          // what differs from the defaults; null while one is invalid
    const out = {};
    for (const [p, c] of reads) {
      if (c.bad()) return null;
      const v = c.read();
      if (v !== undefined && !same(v, p.default ?? null)) out[p.name] = v;
    }
    return out;
  };

  // ---- the estimate and the preview --------------------------------------------------------------------------------------
  const estimateSlot = h("div", "cb-out");
  estimateSlot.dataset.name = "estimate-slot";
  const previewSlot = h("div", "cb-out");
  previewSlot.setAttribute("aria-live", "polite");
  const statusSlot = h("div", "cb-out");
  statusSlot.setAttribute("aria-live", "polite");
  if (pinned) page.append(h("h2", "sub", "Before you start"), previewSlot);
  page.append(estimateSlot, statusSlot);
  el.replaceChildren(page);

  let dryTimer = 0;
  let drySeq = 0;
  async function dryRun() {
    const mine = ++drySeq;
    const body = { text: text.value.trim() || (pinned ? book.card.title : ""), attachments: files.length + (file ? 1 : 0) };
    if (project.value) body.project_id = project.value;
    if (pinned) body.cookbook = book.card.cookbook_id;
    if (!body.text) { estimateSlot.replaceChildren(); return; }
    let node;
    try {
      node = estimateLine(await api("POST", "/api/requests/dry_run", { body, signal }));
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      node = namedState("no_estimate", `No estimate: ${e.message}`);
    }
    if (mine === drySeq) estimateSlot.replaceChildren(node);
  }
  let previewTimer = 0;
  let previewSeq = 0;
  async function preview() {
    const mine = ++previewSeq;
    const values = params();
    if (values === null) return;
    const body = { params: values, tier: "T1" };
    if (project.value) body.project_id = project.value;
    if (uploadId) body.uploads = [uploadId];
    skeleton(previewSlot, "text");
    let out;
    try {
      out = await api("POST", `/api/cookbooks/${encodeURIComponent(book.card.cookbook_id)}/compile_preview`, { body, signal });
    } catch (e) {
      if (signal.aborted || e?.status === 401 || mine !== previewSeq) return;
      problemPanel(previewSlot, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: preview });
      return;
    }
    if (mine === previewSeq) previewSlot.replaceChildren(previewBox(out));
  }

  // ---- Start ---------------------------------------------------------------------------------------------------------------
  let busy = false;
  let attempt = null;                                             // {sig, key}: one Idempotency-Key per Start, kept for retries
  const ready = () => {
    const t = text.value.trim();
    return !busy && t.length >= 1 && t.length <= 4096 && params() !== null && (!(files.length || uploadId) || project.value !== "");
  };
  const primary = () => setMainButton({ text: "Start", enabled: ready(), signal, onClick: start });
  function changed() {
    primary();
    clearTimeout(dryTimer);
    dryTimer = setTimeout(dryRun, DRY_MS);
    if (pinned) { clearTimeout(previewTimer); previewTimer = setTimeout(preview, PREVIEW_MS); }
  }
  text.addEventListener("input", changed);
  project.addEventListener("change", changed);
  signal.addEventListener("abort", () => { clearTimeout(dryTimer); clearTimeout(previewTimer); }, { once: true });

  async function settled(commandId) {
    for (;;) {
      const command = await api("GET", `/api/commands/${encodeURIComponent(commandId)}`, { signal });
      if (command.status === "done" || command.status === "rejected") return command;
      await sleep(POLL_MS);
      if (signal.aborted) throw new DOMException("left", "AbortError");
    }
  }
  const refused = (command) => (command.status === "done" && command.result?.ok ? null
    : new ApiError(0, command.result?.code === "conflict" ? "conflict" : "bad_request",
      command.result?.message || `the command was ${command.status}`));

  async function start() {
    if (!ready()) return;
    busy = true;
    primary();
    const note = h("p", "meta num");
    statusSlot.replaceChildren(note);
    try {
      const uploads = uploadId ? [uploadId] : [];
      for (const f of files) {
        if (!sent.has(f)) {
          note.textContent = `Sending ${f.name}…`;
          const done = await uploader.uploadFile(f, { projectId: project.value, staged: true, signal,
            onProgress: (at, size) => { note.textContent = `Sending ${f.name}: ${Math.round((100 * at) / Math.max(size, 1))} %`; } });
          note.textContent = `Waiting for ${f.name} to be stored…`;
          const problem = refused(await settled(done.commandId));
          if (problem) { problemPanel(statusSlot, problem); return; }
          sent.set(f, done.uploadId);
        }
        uploads.push(sent.get(f));
      }
      const body = { text: text.value.trim() };
      if (project.value) body.project_id = project.value;
      if (tier?.value) body.tier = tier.value;
      if (uploads.length) body.uploads = uploads;
      if (pinned) { body.cookbook = book.card.cookbook_id; body.params = params(); }
      const sig = JSON.stringify(body);
      if (!attempt || attempt.sig !== sig) attempt = { sig, key: newKey() };
      note.textContent = "Starting the run…";
      let accepted = null;
      for (let tries = 1; accepted === null; tries += 1) {
        try {
          accepted = await api("POST", "/api/runs", { body, key: attempt.key, signal });
        } catch (e) {
          if (!(e instanceof ApiError && e.code === "conflict") || tries >= CONFLICT_TRIES) throw e;
          await sleep(POLL_MS);                                   // an ingest not done yet: the same key again (section 3.4)
        }
      }
      const problem = refused(await settled(accepted.command_id));
      if (problem) { problemPanel(statusSlot, problem); return; }
      attempt = null;
      location.hash = routeHref(["run", accepted.run_id]);
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      problemPanel(statusSlot, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: start });
    } finally {
      busy = false;
      if (!signal.aborted) primary();
    }
  }

  primary();
  dryRun();
  if (pinned) preview();
}
