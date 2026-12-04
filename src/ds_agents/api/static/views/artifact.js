// Artifact (docs/contracts/M7.md sections 3.3, 4, 7.3, 7.4 and M7-5b's acceptance; docs/MINIAPP_APP_FLOW.md F7).
//
// mount(el, {params: {ref}, signal}) for #/artifact/<ref>, ref the artifact's `art://` URI without the scheme
// ({project}/{run}/{step}/{name}, or {project}/sha256/{hex}):
// - GET /api/artifacts/{ref} (ArtifactView): the card (kind, step, size, time, the checks it passed, its published path)
//   and the viewer ArtifactView.viewer names, chosen by the kind alone (section 7, C4-3):
//   table: GET /api/artifacts/{ref}/preview (TablePreview): the data card strip (`flags`, render.data_card's counts: the
//     same words as the chat card, M7 section 32.8), then in a toggle (Rows | Columns) the head rows, a "…" gap line when the
//     tail does not follow the head, and the tail rows, each with its row number; and the columns (type, PII or masked, the
//     column's flags with its gap percent and the checks not run, nulls, unique, quartiles). A masked cell reads "***" and the
//     note says which columns are; a withheld preview says why and keeps the strip and the columns it has;
//   figure: an <img> of the signed `content_url` (an SVG with inline styles included: an image document, so the console's
//     CSP is not asked about its styles); a failed load is a named state with a reload;
//   notebook, report: render.py's `html` through renderedHtml, nothing else. A report with `verify` is tap-to-verify: each
//     claim anchor in its text (`a[data-claim]`) and each row of the claims list opens the verify panel: the claim, its
//     status, and per source the artifact's cell with its output (`value`), the evidence's verbatim `quote`, or the tool
//     call; a claim with no resolved source says so. `untraced` and `banners` show as named strips;
//   json, text: the signed download read as text (textContent), JSON pretty-printed; too large (> 1 MB) is a named state;
//   none: the card and a download, no viewer.
// - A field named in `withheld` shows the PC banner ("Withheld under the data policy: open it on the PC").
// - Actions: Download (the signed URL), Send to chat (POST /api/artifacts/{ref}/send), and a link to the evidence. There is
//   no MainButton: this screen has no primary decision (MINIAPP_APP_FLOW.md section 5).
import { ApiError, api, newKey } from "../api.js";
import { fmtTime, h, namedState, problemPanel, renderedHtml, routeHref, skeleton, toast } from "./common.js";

// A signed URL is the api's own: this origin's /api/artifacts/ path, never another origin or scheme.
const signed = (url) => typeof url === "string" && url.startsWith("/api/artifacts/");
// The one door a value takes to a `src` or an `href` here (the static scan allows only this call): a signed URL or a throw.
function signedUrl(url) {
  if (!signed(url)) throw new Error("not a signed artifact url");
  return url;
}
const MAX_TEXT = 1_000_000;
const STATUS_TONE = { traced: "good", supported: "good", partial: "warning", unjudged: "warning", untraced: "critical",
  unsupported: "critical", unresolved: "critical" };

const apiPath = (ref) => `/api/artifacts/${ref.split("/").map(encodeURIComponent).join("/")}`;
const size = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
const cell = (v) => (v === null || v === undefined ? "n/a" : String(v));
// render.data_card's flag labels (docs/contracts/M4b.md Revision 30 item 2) and the chat line's parts, from `flags` only
const FLAG_LABEL = { personal_data: "looks like personal data (masked)", all_missing: "empty", mostly_missing: "mostly empty",
  gaps: "has gaps", constant: "one value only", one_value_with_gaps: "one value, the rest empty (may be a yes/no flag)",
  all_distinct: "every value is different (may be an ID)", many_levels: "many distinct values", time_column: "time column",
  repeated_entities: "repeated entities" };
const BUCKET_WORDS = [["dates", "date", "dates"], ["numbers", "number", "numbers"], ["text", "text", "text"],
  ["yes_no", "yes/no", "yes/no"], ["other", "other", "other"]];
const CHAT_FLAGS = [["personal_data", "looks like personal data (masked)", "look like personal data (masked)"],
  ["all_missing", "empty", "empty"], ["constant", "one value only", "one value only"],
  ["all_distinct", "every value is different (may be an ID)", "every value is different (may be an ID)"],
  ["time_column", "time column", "time column"]];
const MASKED_NOTE = "Columns the scanner flagged in the profile sample or in the rows shown are ***.";

// a gap percent as the card shows it: <1 for 0, >99 for 100 when the column is not empty
const pct = (p, empty) => (p === 0 ? "<1" : p === 100 && !empty ? ">99" : String(p));

function cardLine(f) {
  const parts = [`${f.n_rows.toLocaleString("en-US")} rows × ${f.n_columns} columns`];
  const kinds = BUCKET_WORDS.filter(([b]) => f.buckets[b]).map(([b, one, many]) => `${f.buckets[b]} ${f.buckets[b] === 1 ? one : many}`);
  if (kinds.length) parts.push(kinds.join(", "));
  const k = f.counts.gaps;
  const emptyWorst = f.columns.some((c) => c.gaps_pct === 100 && c.flags.all_missing === "true");
  if (f.n_rows === 0) parts.push("No rows");
  else parts.push(k ? `${k} ${k === 1 ? "column has" : "columns have"} gaps (worst ${pct(f.worst_gap_pct, emptyWorst)} %)` : "no gaps");
  for (const [flag, one, many] of CHAT_FLAGS) {
    const n = f.counts[flag];
    if (n) parts.push(n === 1 ? `1 column ${one}` : `${n} columns ${many}`);
  }
  if (f.not_computed.length) parts.push("some checks not run for this file");
  return parts.join(" · ");
}

function cardStrip(f) {
  const strip = h("p", "strip", cardLine(f));
  strip.dataset.name = "data-card";
  return strip;
}

function banner(withheld) {
  const box = h("p", "strip", `Withheld under the data policy: open it on the PC. (${withheld.join(", ")})`);
  box.dataset.name = "pc-banner";
  return box;
}

function tone(text, status) {
  const badge = h("span", "status status-badge", text);
  badge.dataset.s = STATUS_TONE[status] ?? "idle";
  return badge;
}

async function readText(url, signal) {
  let r;
  try {
    r = await fetch(url, { signal });
  } catch (e) {
    if (signal.aborted) throw e;
    throw new ApiError(0, "network", `The file did not reach the console's server (${e.message})`);
  }
  if (r.ok) return r.text();
  const code = r.status === 403 ? "policy" : r.status === 404 ? "not_found" : r.status === 401 ? "expired" : "network";
  throw new ApiError(r.status, code, `The file was refused (HTTP ${r.status})`);
}

// ---- the table viewer -------------------------------------------------------------------------------------------------
function tableViewer(box, view, signal) {
  const ref = view.card.ref;
  const load = async () => {
    skeleton(box, "text");
    let p;
    try {
      p = await api("GET", `${apiPath(ref)}/preview`, { signal });
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      problemPanel(box, e instanceof ApiError ? e : new ApiError(0, "client", e.message), { retry: load });
      return;
    }
    if (signal.aborted) return;
    paint(p);
  };
  const paint = (p) => {
    if (p.withheld) {
      const why = { redacted: "Rows are not shown under this project's data policy.", local_only: "This table is local_only.",
        not_profiled: "This table has no profile yet, so it has no preview.", no_preview: "No preview was written for this table.",
        before_lock: "Rows are hidden until the plan is approved, so the choices stay blind." }[p.withheld]
        ?? `No viewer for ${p.withheld}.`;
      const out = [namedState("withheld", why)];
      if (p.withheld === "redacted" || p.withheld === "local_only") out.unshift(banner([`rows (${p.withheld})`]));
      if (p.flags) out.push(cardStrip(p.flags));
      if (p.columns.length) out.push(columns(p));
      box.replaceChildren(...out);
      return;
    }
    const rows = rowsTable(p);
    const cols = columns(p);
    const seg = h("div", "seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Table view");
    const show = (which) => {
      rows.hidden = which !== "rows";
      cols.hidden = which !== "columns";
      for (const b of seg.children) b.setAttribute("aria-pressed", String(b.value === which));
    };
    for (const [value, label] of [["rows", "Rows"], ["columns", "Columns"]]) {
      const b = h("button", "", label);
      b.type = "button";
      b.value = value;
      b.addEventListener("click", () => show(value));
      seg.append(b);
    }
    const shown = p.head.length + p.tail.length;
    box.replaceChildren(...(p.flags ? [cardStrip(p.flags)] : []), seg, rows, cols);
    if (shown && p.columns.some((c) => c.masked)) {
      const note = h("p", "meta", MASKED_NOTE);
      note.dataset.name = "masked-note";
      box.append(note);
    }
    show(shown ? "rows" : "columns");
  };
  load();
}

function rowsTable(p) {
  const wrap = h("div", "tw dense");
  const shown = p.head.length + p.tail.length;
  if (!shown) { wrap.replaceChildren(h("p", "meta empty", "No rows to show")); return wrap; }
  const table = h("table");
  const head = h("tr");
  head.append(Object.assign(h("th", "n", "#"), { scope: "col" }));
  for (const c of p.columns) head.append(Object.assign(h("th", "", c.name), { scope: "col" }));
  const body = h("tbody");
  const line = (row) => {
    const tr = h("tr");
    tr.append(Object.assign(h("th", "n meta", row.n), { scope: "row" }));
    for (const v of row.cells) tr.append(h("td", v === null ? "meta" : "", v === null ? "null" : v));
    body.append(tr);
  };
  p.head.forEach(line);
  const last = p.head.length ? p.head[p.head.length - 1].n : 0;
  if (p.tail.length && p.tail[0].n > last + 1) {
    const gap = h("tr", "gap");
    gap.append(Object.assign(h("td", "meta", "…"), { colSpan: p.columns.length + 1 }));
    body.append(gap);
  }
  p.tail.forEach(line);
  const caption = h("caption", "", `${shown} of ${p.n_rows ?? "an unknown number of"} rows`);
  table.append(caption, h("thead"), body);
  table.tHead.append(head);
  wrap.append(table);
  return wrap;
}

const OUTCOME_NOTE = "These columns hold the values being compared, one per group. They are summarised in the run's result rather "
  + "than profiled here, so the test is chosen before the outcome is seen.";

function columns(p) {
  const wrap = h("div", "tw dense");
  if (!p.columns.length) { wrap.replaceChildren(h("p", "meta empty", "No column profile")); return wrap; }
  const table = h("table");
  const head = h("tr");
  for (const name of ["Column", "Type", "Flags", "Nulls", "Unique", "q25", "median", "q75", "mean", "std", "min", "max"]) {
    head.append(Object.assign(h("th", name.length > 4 && name !== "Column" && name !== "Flags" ? "n" : "", name), { scope: "col" }));
  }
  const body = h("tbody");
  const card = new Map((p.flags?.columns ?? []).map((c) => [c.name, c]));
  const outcome = new Set(p.outcome_columns ?? []);
  for (const c of p.columns) {
    if (outcome.has(c.name)) {                      // the values compared: only name, type and nulls (no stats, no "not checked")
      const marks = [c.pii ? "PII" : null, c.masked ? "masked" : null].filter(Boolean).join(", ");
      const tr = h("tr");
      tr.append(h("td", "", c.name), h("td", "", c.dtype), h("td", "", marks || "-"), h("td", "n", cell(c.n_null)));
      body.append(tr);
      continue;
    }
    const n = c.numeric || {};
    const f = card.get(c.name);
    const marks = [c.pii ? "PII" : null, c.masked ? "masked" : null];
    if (f) {
      const on = Object.keys(FLAG_LABEL).filter((k) => f.flags[k] === "true" && k !== "personal_data");
      marks.push(...on.map((k) => (k === "gaps" ? `has gaps (${pct(f.gaps_pct, f.flags.all_missing === "true")} %)` : FLAG_LABEL[k])));
      const off = Object.keys(FLAG_LABEL).filter((k) => f.flags[k] === "not_computed");
      if (off.length) marks.push(`not checked for this file: ${off.map((k) => FLAG_LABEL[k]).join(", ")}`);
    }
    const flags = marks.filter(Boolean).join(", ");
    const tr = h("tr");
    tr.append(h("td", "", c.name), h("td", "", c.dtype), h("td", "", flags || "-"));
    for (const v of [c.n_null, c.n_unique, n.q25, n.q50, n.q75, n.mean, n.std, n.min, n.max]) tr.append(h("td", "n", cell(v)));
    body.append(tr);
  }
  table.append(h("thead"), body);
  table.tHead.append(head);
  wrap.append(table);
  if (outcome.size) {
    const note = h("p", "meta", OUTCOME_NOTE);
    note.dataset.name = "outcome-note";
    wrap.append(note);
  }
  return wrap;
}

// ---- the report's tap-to-verify ---------------------------------------------------------------------------------------
function sourceLine(source, runId) {
  const li = h("li", "verify-source");
  if (source.sha256 === null) { li.append(h("span", "", "Source unresolved: no stored artifact backs this.")); return li; }
  if (source.kind === "artifact") {
    const alias = source.ref.replace(/^art:\/\//, "");
    const link = h("a", "", alias);
    link.setAttribute("href", routeHref(["artifact", ...alias.split("/")]));
    li.append(h("span", "meta", `Cell ${source.locator} of `), link);
    li.append(source.value === null ? h("span", "meta", " (not computed)") : Object.assign(h("pre", "gate-json", JSON.stringify(source.value)),
      { title: "The cell's output" }));
  } else if (source.kind === "evidence") {
    li.append(h("span", "meta", `Evidence ${source.sha256.slice(0, 12)}, ${source.locator}`));
    li.append(source.quote === null ? h("span", "meta", " (no quote kept)") : h("blockquote", "evidence-quote", source.quote));
  } else {
    const link = h("a", "", `step ${source.step_id}, call ${source.call_seq}`);
    if (source.step_id) link.setAttribute("href", routeHref(["run", runId, "step", source.step_id]));
    li.append(h("span", "meta", "Tool result of "), link, h("span", "meta", ` (${source.locator}); a number a tool printed, not a cell`));
  }
  return li;
}

function claimPanel(claim, runId) {
  const box = h("section", "callout verify-panel");
  box.dataset.kind = claim.sources.some((s) => s.sha256 !== null) && !["untraced", "unsupported", "unresolved"].includes(claim.status) ? "why" : "trap";
  box.dataset.claim = claim.id;
  box.tabIndex = -1;
  const head = h("h4", "", `Claim ${claim.id}`);
  head.append(h("i", "", claim.text));
  const meta = h("p", "meta", `${claim.kind}${claim.value === null ? "" : ` · value ${claim.value}`}`);
  meta.append(" ", tone(claim.status, claim.status));
  box.append(head, meta);
  if (claim.sources.length) { const ul = h("ul", "gate-list"); for (const s of claim.sources) ul.append(sourceLine(s, runId)); box.append(ul); }
  else box.append(h("p", "", "This claim names no source."));
  return box;
}

function reportVerify(wrap, htmlBox, verify, runId) {
  const out = h("section", "art-verify");
  const slot = h("div", "verify-slot");
  slot.setAttribute("aria-live", "polite");
  const open = (id) => {
    const claim = verify.claims.find((c) => c.id === id);
    if (!claim) return;
    const panel = claimPanel(claim, runId);
    slot.replaceChildren(panel);
    panel.scrollIntoView({ block: "nearest" });
    panel.focus({ preventScroll: true });
  };
  for (const name of verify.banners) { const s = h("p", "strip", `Degraded: ${name}`); s.dataset.name = name; out.append(s); }
  if (verify.untraced.length) {
    out.append(h("p", "strip", `Numbers with no traced source: ${verify.untraced.join(", ")}`));
    out.lastChild.dataset.name = "untraced";
  }
  out.append(h("h2", "pane-head", "Claims, tap to verify"), slot);
  if (!verify.claims.length) out.append(h("p", "meta empty", "This report states no claims."));
  const ul = h("ul", "claim-list");
  for (const claim of verify.claims) {
    const li = h("li");
    const b = h("button", "claim-row");
    b.type = "button";
    b.dataset.claim = claim.id;
    b.append(h("span", "claim-id num", claim.id), h("span", "claim-text", claim.text), tone(claim.status, claim.status));
    b.addEventListener("click", () => open(claim.id));
    li.append(b);
    ul.append(li);
  }
  out.append(ul);
  htmlBox.addEventListener("click", (e) => {
    const a = e.target.closest?.("a[data-claim]");
    if (!a) return;
    e.preventDefault();                                          // "#claim-<id>" is no route
    open(a.dataset.claim);
  });
  wrap.append(out);
}

// ---- the viewers ----------------------------------------------------------------------------------------------------------
function reloadState(box, code, text) {
  const row = h("div", "btn-row");
  const again = h("button", "btn btn-s", "Reload");
  again.type = "button";
  again.addEventListener("click", () => location.reload());                // a reload reads the ArtifactView again: a fresh link
  row.append(again);
  box.replaceChildren(namedState(code, text), row);
}

function figure(box, view, signal) {
  if (!signed(view.content_url)) { box.replaceChildren(namedState("no_content", "No picture to show for this figure")); return; }
  const img = h("img", "art-figure");
  img.alt = `Figure ${view.card.name}, from step ${view.card.step}`;
  img.addEventListener("error", () => {
    if (!signal.aborted) reloadState(box, "figure_failed", "The figure could not be loaded: its link may have expired");
  });
  img.src = signedUrl(view.content_url);
  box.replaceChildren(img);
}

async function textViewer(box, view, signal) {
  if (!signed(view.download_url)) { box.replaceChildren(namedState("no_content", "No file to show")); return; }
  if (view.card.size_bytes > MAX_TEXT) {
    box.replaceChildren(namedState("too_large", `Too large to show here (${size(view.card.size_bytes)}): download it`));
    return;
  }
  skeleton(box, "text");
  let text;
  try {
    text = await readText(view.download_url, signal);
  } catch (e) {
    if (signal.aborted) return;
    if (e?.status === 401) reloadState(box, "link_expired", "The file's link has expired: reload");
    else problemPanel(box, e, { retry: () => textViewer(box, view, signal) });
    return;
  }
  if (signal.aborted) return;
  if (view.viewer === "json") { try { text = JSON.stringify(JSON.parse(text), null, 2); } catch { /* shown as it is */ } }
  const pre = h("pre", "art-text", text);
  pre.tabIndex = 0;
  box.replaceChildren(pre);
}

export async function mount(el, { params, signal }) {
  const ref = params.ref;
  const view = await api("GET", apiPath(ref), { signal });
  const { card } = view;
  const page = h("div", "art-page");
  const back = h("a", "gate-back", "Back to the run");
  back.setAttribute("href", routeHref(["run", card.run_id]));
  const facts = [card.kind, card.media_type, size(card.size_bytes), `step ${card.step}`, fmtTime(card.created_at)];
  page.append(back, h("p", "gate-kicker meta", facts.join(" · ")), h("h1", "gate-title", card.name));
  if (card.published_path) page.append(h("p", "meta", `Published: ${card.published_path}`));
  if (card.checks_passed.length) {
    const row = h("p", "art-checks");
    for (const id of card.checks_passed) row.append(h("span", "chip", `✓ ${id}`));
    page.append(row);
  }
  if (view.withheld.length) page.append(banner(view.withheld));

  const body = h("div", "art-viewer");
  page.append(body);
  const html = view.html;
  if (view.viewer === "table") tableViewer(body, view, signal);
  else if (view.viewer === "figure") figure(body, view, signal);
  else if (view.viewer === "notebook" || view.viewer === "report") {
    if (html === null) body.replaceChildren(namedState("withheld", "The rendered document is withheld"));
    else {
      const doc = h("div", "art-html");
      renderedHtml(doc, html);
      body.append(doc);
      if (view.viewer === "report" && view.verify) reportVerify(page, doc, view.verify, card.run_id);
    }
  } else if (view.viewer === "json" || view.viewer === "text") textViewer(body, view, signal);
  else body.replaceChildren(namedState("no_viewer", "There is no viewer for this kind: download it"));

  const actions = h("div", "btn-row");
  if (signed(view.download_url)) {
    const dl = h("a", "btn btn-s", "Download");
    dl.setAttribute("href", signedUrl(view.download_url));
    dl.setAttribute("download", card.name);
    actions.append(dl);
  }
  if (!view.withheld.length) {
    const send = h("button", "btn btn-s", "Send to chat");
    send.type = "button";
    let key = null;
    send.addEventListener("click", async () => {
      key ??= newKey();                                          // the same key for a retry of this tap
      send.disabled = true;
      try {
        const accepted = await api("POST", `${apiPath(card.ref)}/send`, { key, signal });
        key = null;
        toast(`Sent to the chat (command ${accepted.command_id})`, "info");
      } catch (e) {
        if (!signal.aborted && e?.status !== 401) toast(e.message, "trap");
      } finally {
        send.disabled = false;
      }
    });
    actions.append(send);
  }
  const evidence = h("a", "btn btn-s", "Evidence");
  evidence.setAttribute("href", routeHref(["evidence", ...card.ref.split("/")]));
  actions.append(evidence);
  page.append(actions);
  el.replaceChildren(page);
}
