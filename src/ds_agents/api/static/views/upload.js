// Upload (docs/contracts/M7.md sections 3.2, 6.5, 7.1 and 32.11's UX-8; ADR-0018 3.2: "What can I do with it?").
//
// The client of section 7.1, exported for New (which imports this module dynamically, section 6.5; the contract names
// static/upload.js, this package owns views/upload.js, so the client lives here):
//   uploadFile(file, {projectId, request, staged, onProgress, signal}) -> {uploadId, commandId}: POST /api/uploads with one
//     newKey() per file, reused for the create's retries; each chunk PUT in order with a 120 s timeout; on a network error,
//     a timeout or a 409 it re-reads GET /api/uploads/{id} and goes on from `received` (at most 5 tries in a row); the
//     sha256 is declared for a file of at most 64 MiB (crypto.subtle in one buffer); then POST .../finish. `staged: true`
//     (New's attachments) makes the ingest store the file with no data card run, its request following in New's run (M7
//     section 32's note of 2026-11-26); it is never sent with `request`.
//   waitCommand(id, {signal}) -> CommandView: GET /api/commands/{id} every 2 s until `done` or `rejected`.
//   isTable(name): the name's suffix is one the api types as a table (.csv, .tsv, .parquet: DROP_MEDIA_TYPES), so intake
//     binds it as dataset.tabular or table.parquet; the console's `data_kind` for it is "tabular" (section 32.11).
//
// mount(el, {query: {project}, signal}) for #/upload: a project (the picker preselects `project`, else the default one), a
// file and an optional request ("with a request, it starts a run"). MainButton "Upload"; the progress is text; the picker
// is off while a file is sent, and the links name the project the file was sent to. When the
// ingest is done: its message, a link to the run it made (the data card run of a table, or the request's run), and for a
// table "What can I do with it?" (#/recipes?upload=&project=&data_kind=tabular). States: the router's skeleton while the
// projects load; "No projects yet" (empty); a refused upload or a rejected ingest shows its problem panel and the form stays
// (error); a 401 is the session's expired panel (api.js).
import { ApiError, api, newKey } from "../api.js";
import { h, namedState, problemPanel, routeHref, setMainButton } from "./common.js";

const CHUNK_TIMEOUT_MS = 120000;
const HASH_MAX = 64 * 1024 * 1024;
const TRIES = 5;
const POLL_MS = 2000;
export const isTable = (name) => /\.(csv|tsv|parquet)$/i.test(name);

const sleep = (ms, signal) => new Promise((resolve) => {
  const t = setTimeout(resolve, ms);
  signal?.addEventListener("abort", () => { clearTimeout(t); resolve(); }, { once: true });
});

async function sha256(file) {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// A failure the loop may retry by re-reading the upload: the network, a timeout, or a 409 (another offset).
const retryable = (e) => e instanceof ApiError && (e.code === "network" || e.status === 409);

export async function uploadFile(file, { projectId, request, staged = false, onProgress, signal } = {}) {
  const body = { file_name: file.name, size_bytes: file.size };
  if (file.size <= HASH_MAX) body.sha256 = await sha256(file);
  if (projectId) body.project_id = projectId;
  if (request) body.request = request;
  if (staged) body.staged = true;
  const key = newKey();
  let out = null;
  for (let tries = 1; out === null; tries += 1) {
    try {
      out = await api("POST", "/api/uploads", { body, key, signal });
    } catch (e) {
      if (!(e instanceof ApiError && e.code === "network") || tries >= TRIES || signal?.aborted) throw e;
    }
  }
  const path = `/api/uploads/${encodeURIComponent(out.upload_id)}`;
  let offset = out.received;
  let misses = 0;
  while (offset < file.size) {
    onProgress?.(offset, file.size);
    const end = Math.min(offset + out.chunk_bytes, file.size);
    try {
      const now = await api("PUT", `${path}/chunk?offset=${offset}`, { body: file.slice(offset, end), signal,
        timeoutMs: CHUNK_TIMEOUT_MS });
      offset = now.received;
      misses = 0;
    } catch (e) {
      misses += 1;
      if (!retryable(e) || misses >= TRIES || signal?.aborted) throw e;
      offset = (await api("GET", path, { signal })).received;
    }
  }
  onProgress?.(file.size, file.size);
  const accepted = await api("POST", `${path}/finish`, { signal });
  return { uploadId: out.upload_id, commandId: accepted.command_id };
}

export async function waitCommand(id, { signal } = {}) {
  for (;;) {
    const command = await api("GET", `/api/commands/${encodeURIComponent(id)}`, { signal });
    if (command.status === "done" || command.status === "rejected") return command;
    await sleep(POLL_MS, signal);
    if (signal?.aborted) throw new DOMException("left", "AbortError");
  }
}

// The command's own words: a rejected ingest, or a done one that did not apply.
export function commandProblem(command) {
  const r = command.result;
  if (command.status === "done" && r?.ok) return null;
  return new ApiError(0, r?.code === "conflict" ? "conflict" : "bad_request", r?.message || `the command was ${command.status}`);
}

const mb = (n) => `${(n / 1048576).toFixed(n < 10485760 ? 1 : 0)} MB`;

function projectPicker(projects, wanted) {
  const label = h("label");
  label.append("Project");
  const select = h("select", "input");
  select.name = "project";
  const chosen = projects.find((p) => p.project_id === wanted) ?? projects.find((p) => p.default) ?? projects[0];
  for (const p of projects) {
    const o = h("option", "", `${p.title} (${p.project_id}) · ${p.data_policy}`);
    o.value = p.project_id;
    o.selected = p === chosen;
    select.append(o);
  }
  label.append(select);
  return { label, select };
}

export async function mount(el, { query, signal }) {
  const { projects } = await api("GET", "/api/projects", { signal });
  const page = h("div", "runs-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Upload"));
  page.append(head, h("p", "meta", "A table you send without a request is profiled: its data card follows. With a request, "
    + "the crew starts on it."));
  el.replaceChildren(page);
  if (!projects.length) {
    page.append(namedState("empty", "No projects yet: create one in Projects first."));
    return;
  }
  const form = h("div", "run-filters");
  const picker = projectPicker(projects, query.get("project"));
  const fileLabel = h("label");
  fileLabel.append("File");
  const input = h("input", "input");
  input.type = "file";
  input.name = "file";
  fileLabel.append(input);
  form.append(picker.label, fileLabel);
  const ask = h("fieldset", "gate-q");
  ask.append(h("legend", "gate-q-text", "Request (optional)"));
  const request = h("textarea", "input");
  request.rows = 2;
  request.maxLength = 1024;
  request.setAttribute("aria-label", "Request (optional)");
  ask.append(request);
  const status = h("div", "cb-out");
  status.setAttribute("aria-live", "polite");
  const asked = h("div", "gate-body");                            // the kit's fieldset reset applies inside .gate-body
  asked.append(ask);
  page.append(form, asked, status);
  let busy = false;
  const primary = () => setMainButton({ text: "Upload", enabled: !busy && input.files.length === 1, signal, onClick: send });
  input.addEventListener("change", primary);

  async function send() {
    const file = input.files[0];
    if (!file || busy) return;
    const projectId = picker.select.value;                        // the file's project, whatever the picker says later
    busy = true;
    picker.select.disabled = true;
    primary();
    const progress = h("p", "meta num", `Sending ${file.name}…`);
    status.replaceChildren(progress);
    try {
      const done = await uploadFile(file, { projectId, request: request.value.trim() || undefined, signal,
        onProgress: (sent, size) => { progress.textContent = `Sent ${mb(sent)} of ${mb(size)}`; } });
      progress.textContent = "Stored. Waiting for the crew to take it in…";
      const command = await waitCommand(done.commandId, { signal });
      const problem = commandProblem(command);
      if (problem) { problemPanel(status, problem); return; }
      shown(file, done.uploadId, projectId, command);
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      problemPanel(status, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: send });
    } finally {
      busy = false;
      picker.select.disabled = false;
      if (!signal.aborted) primary();
    }
  }

  function shown(file, uploadId, projectId, command) {
    const box = h("section", "cb-result");
    box.dataset.name = "uploaded";
    box.append(h("p", "strip", command.result.message));
    const row = h("div", "btn-row");
    if (command.run_id || command.result.run_id) {
      const run = h("a", "btn btn-s", "Open its run");
      run.setAttribute("href", routeHref(["run", command.run_id || command.result.run_id]));
      row.append(run);
    }
    if (isTable(file.name)) {
      const what = h("a", "btn btn-s", "What can I do with it?");
      what.setAttribute("href", routeHref(["recipes"], { upload: uploadId, project: projectId, data_kind: "tabular" }));
      row.append(what);
    }
    box.append(row);
    status.replaceChildren(box);
  }
  primary();
}
