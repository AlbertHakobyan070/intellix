// Gate (docs/contracts/M7.md sections 3.2, 3.3, 4 and M7-5b's acceptance; docs/MINIAPP_APP_FLOW.md F3 and F4;
// docs/CONSOLE_UX_BRIEF.md sections 3 and 5: the plan gate, the question card).
//
// mount(el, {params: {id, gid}, signal}) for #/run/:id/gate/:gid, gid a gate id or a question batch id:
// - GET /api/gates/{gid}: a GateView ("object": "gate") or a QuestionBatchView ("questions"). A refusal is the router's
//   problem panel; the router's skeleton shows while it loads.
// - A hidden gate or batch ("the plan no longer derives it"): "No longer needed: the plan changed", no action, no MainButton.
//   A gate that is not open shows how it was decided; a batch with no open item shows its answers.
// - A gate by its kind (GateView.payload.body, engine/gates.py's bodies): plan (steps, side effects, critic notes, the
//   revision diff, the pre-registration card), approve_l2, approve_l3, confirm_l4 (every object echoed, "Reject if
//   unanswered"), deviation (locked beside proposed), method_choice (the options, the default preselected), report, review,
//   phase; any other kind (argus_plan) shows its body's fields as they are. A field named in `withheld` shows the PC banner.
// - MainButton, the one primary action (setMainButton): Approve plan, Approve action, Confirm, Approve deviation, Choose
//   method, Approve report, Approve, Continue; "Send answers" for a batch; "Send the edit" while a plan is edited. The
//   alternatives are page buttons: Edit, Reject (a dialog, feedback up to 500 characters), Cancel (the edit), and "Use the
//   defaults" (a batch whose every open item has a default), which is the client's SecondaryButton where it has one
//   (setSecondaryButton, Bot API 7.10).
// - The form (M7 section 32.11's UX-4; ADR-0018 1.2). An item with a `field` (QuestionView.field, section 32.3) shows its
//   label, its plain line (or the named note `no_plain_explanation`), its default by its label ("No default: waiting for
//   you." when none), and under a closed **Technical** toggle the technical line, the stored text and the param id. Its
//   control follows the type, all native, one per row: the values as radios with their labels (an enum, a bool's Yes/No,
//   a failed step's three answers), the default selected; a column type with `columns_state` "listed" as a select of the
//   columns (multiple for column_list and list[column_ref]), sending each column's `value` (an alias under redacted);
//   int and float as a number box with min and max; date as a date box; string and column_ref as a text box sent as
//   written, `not_profiled` and `withheld:local_only` with their named note; any other type a text box through typed().
//   A free-typed item whose default is `not_sure` (intake._item) also offers "I don't know: stop the run here". An item
//   with `field` null shows its text, its options or a text box through typed(), as before section 32.
// - "Send answers" sends `values` keyed by each open item's `name`: an option's id, or the control's typed value. typed()
//   is GateActionIn's rule (section 3.3; F2-4): JSON.parse of the trimmed text, kept unless it fails, is or holds a
//   non-finite number, or is an integer outside +-(2^53-1), which is sent as typed. An answer (or a default) that stops the
//   run (`not_sure`, `abort`) asks first: the client's showConfirm (Bot API 6.2), else the page's dialog. From the owner's
//   first change until the answers are sent (or the screen is left or painted anew), the client's closing confirmation
//   is on (Bot API 6.2).
// - Edit (a plan with cookbooks) replaces the plan's body with the same typed fields over each cookbook's params
//   (GET /api/cookbooks/{id}, read once; a refusal is a problem panel with "Try again"): each kept as planned until it is
//   changed, the cookbook's default named. It sends `changes: {params: {<cookbook>: {<param>: value}}}` with the changed
//   ones only (engine/gates.py's edit rule), and the feedback when given.
// - A write: one Idempotency-Key per owner action, reused for that action's retries; the answer is 202 with a command, which
//   is polled (GET /api/commands/{id}) until it is done or rejected, then the gate is read again. A 409 shows its message and
//   reads the gate again, which then shows its new state: decided, hidden, or open with a new tag to decide with (L7; R7-1).
import { ApiError, api, newKey } from "../api.js";
import { clearMainButton, clearSecondaryButton, fmtDuration, fmtTime, fmtUsd, h, namedState, problemPanel, routeHref,
  setMainButton, setSecondaryButton, skeleton, toast } from "./common.js";

const PRIMARY = { plan: "Approve plan", argus_plan: "Approve plan", approve_l2: "Approve action", approve_l3: "Approve action",
  confirm_l4: "Confirm", deviation: "Approve deviation", method_choice: "Choose method", report: "Approve report",
  review: "Approve", phase: "Continue" };
const LABEL = { plan: "Plan gate", argus_plan: "Research plan gate", approve_l2: "Approval (L2)", approve_l3: "Approval (L3, writes)",
  confirm_l4: "Confirmation (L4)", deviation: "Deviation", method_choice: "Method choice", report: "Report", review: "Review",
  phase: "Phase" };
const POLLS = 12;
const POLL_MS = 700;
const NOT_SURE = "not_sure";                                 // M4b-D4's sentinel (agents/intake.py NOT_SURE)
const NOT_SURE_LABEL = "I don't know: stop the run here";    // its label (section 32.2), as gateway/gate_cards.py stores it
const STOPS = new Set([NOT_SURE, "abort"]);                  // the answers that stop the run (section 32.2's option table)
const KEEP = "Keep as planned";

// GateActionIn's typed value (see the header). Nested integers are only checked for being finite: JSON.parse cannot tell
// 1e20 from 100000000000000000000. (ponytail: a bare top-level integer is the case the chat's parser decides.)
const finite = (v) => (typeof v === "number" ? Number.isFinite(v)
  : Array.isArray(v) ? v.every(finite) : v && typeof v === "object" ? Object.values(v).every(finite) : true);

const INTEGERS = /(?<![\d.eE+-])-?\d{16,}(?![\d.eE])/g;       // integer literals that may be past 2^53, anywhere in the text

export function typed(text) {
  const t = text.trim();
  try {
    if ((t.match(INTEGERS) ?? []).some((n) => !Number.isSafeInteger(Number(n)))) return t;
    const v = JSON.parse(t);
    return finite(v) ? v : t;
  } catch {
    return t;
  }
}

// GateActionIn's body: the action first, then its fields.
const act = (action, rest) => ({ action, ...rest });

const show = (v) => (v === null || v === undefined ? "n/a" : typeof v === "object" ? JSON.stringify(v) : String(v));

function callout(kind, kicker, title, ...nodes) {
  const box = h("div", "callout");
  box.dataset.kind = kind;
  const head = h("h4", "", kicker);
  head.append(h("i", "", title));
  box.append(head, ...nodes);
  return box;
}

function list(items, className = "") {
  const ul = h("ul", className);
  for (const item of items) ul.append(h("li", "", item));
  return ul;
}

function facts(rows) {
  const dl = h("dl", "run-facts");
  for (const [term, value, source] of rows) {
    const dd = h("dd", "", value);
    if (source) dd.title = source;
    dl.append(h("dt", "", term), dd);
  }
  return dl;
}

function banner(withheld) {
  const box = h("p", "strip", `Withheld under the data policy: open it on the PC. (${withheld.join(", ")})`);
  box.dataset.name = "pc-banner";
  return box;
}

// ---- the bodies, by kind ---------------------------------------------------------------------------------------------
function planBody(body, withheld) {
  const out = [];
  const eta = body.eta_s == null ? "n/a" : `~${fmtDuration(body.eta_s)}${body.eta_p80_s == null ? "" : `, up to ${fmtDuration(body.eta_p80_s)}`} (rough estimate, ${body.eta_source})`;
  out.push(facts([["Budget", fmtUsd(body.budget_usd), "PlanBody.budget_usd"], ["Time", eta, "PlanBody.eta_s, eta_p80_s, eta_source"],
    ["Critic", body.critic_status ?? "n/a", "PlanBody.critic_status"],
    ...(body.cookbooks.length ? [["Cookbooks", body.cookbooks.join(", "), "PlanBody.cookbooks"]] : [])]));
  const prereg = body.preregistration;
  if (prereg && typeof prereg === "object") {
    const rows = [];
    for (const [key, value] of Object.entries(prereg)) {
      if (key === "hypotheses") continue;
      rows.push([key.replaceAll("_", " "), Array.isArray(value) ? (value.length ? value.join(", ") : "none") : show(value)]);
    }
    const hyp = (prereg.hypotheses || []).map((x) => `${x.id}: ${x.claim} (${x.family}, ${x.sided})`);
    const card = callout("why", "Pre-registration", "Locked when you approve this plan", facts(rows));
    if (hyp.length) card.insertBefore(list(hyp, "gate-list"), card.querySelector("dl"));
    card.dataset.name = "preregistration";
    out.push(card);
  } else if (!withheld.includes("body.preregistration")) {
    out.push(h("p", "meta", "This plan has no pre-registration."));
  }
  out.push(h("h2", "pane-head", "Steps"));
  const steps = h("ol", "gate-steps");
  for (const s of body.steps) {
    const li = h("li");
    li.append(h("span", "run-t", s.title), h("span", "meta num",
      [s.id, s.level, fmtUsd(s.usd), s.eta_s == null ? null : `~${fmtDuration(s.eta_s)}`].filter(Boolean).join(" · ")));
    steps.append(li);
  }
  out.push(steps);
  if (body.side_effects.length) out.push(callout("trap", "Side effects", "This plan acts outside the sandbox", list(body.side_effects)));
  if (body.critic_notes.length) out.push(callout("mech", "Critic", "Notes on this plan", list(body.critic_notes)));
  if (body.diff.length) out.push(h("h2", "pane-head", "Changed since the last revision"), list(body.diff, "gate-diff"));
  return out;
}

function reviewBody(body) {
  const out = [h("h2", "pane-head", "Outputs")];
  const ul = h("ul", "gate-list");
  for (const o of body.outputs ?? []) {
    const li = h("li");
    const link = h("a", "", o.name);
    const alias = o.alias.replace(/^art:\/\//, "");
    link.setAttribute("href", routeHref(["artifact", ...alias.split("/")]));
    li.append(link);
    ul.append(li);
  }
  out.push(body.outputs?.length ? ul : h("p", "meta empty", "No outputs listed"));
  if (body.findings?.length) out.push(callout("trap", "Findings", "Failed checks", list(body.findings)));
  return out;
}

function bodyOf(view) {
  const { body } = view.payload;
  const withheld = view.withheld;
  switch (view.kind) {
    case "plan": return planBody(body, withheld);
    case "approve_l2": return [facts([["Target", body.target], ["Purpose", body.purpose], ["Cost", fmtUsd(body.usd)]])];
    case "approve_l3": return [callout("trap", "Writes", "This will write", list(body.writes.map((w) => [w.target,
      w.rows == null ? null : `${w.rows} rows`, w.files == null ? null : `${w.files} files`].filter((x) => x !== null).join(", ")),
      "gate-list"))];
    case "confirm_l4": return [callout("trap", "Confirm", "This will affect, exactly", list(body.objects, "gate-objects"))];
    case "deviation": {
      const side = (name, value) => { const pre = h("pre", "gate-json", show(value)); pre.setAttribute("aria-label", name); return pre; };
      return [h("h2", "pane-head", "Locked"), side("Locked", body.locked), h("h2", "pane-head", "Proposed"), side("Proposed", body.proposed),
        facts([["Field", body.field], ["Reason", body.reason]])];
    }
    case "method_choice": return [];                                         // the options are the form
    case "report": return [...(body.preview ? [h("p", "gate-preview", body.preview)] : []),
      ...(body.cut_numbers.length ? [callout("trap", "Cut", "Numbers cut for lack of a source", list(body.cut_numbers))] : []),
      ...(body.conflicts.length ? [callout("trap", "Conflicts", "Evidence in conflict", list(body.conflicts))] : [])];
    case "review": return reviewBody(body);
    case "phase": return [facts([["Done", body.summary], ["Next", body.next_phase]])];
    default: return [facts(Object.entries(body).filter(([key]) => key !== "kind").map(([key, value]) => [key, show(value)]))];
  }
}

function defaultLine(view) {
  if (view.kind === "report") return null;                                    // gate_cards: no countdown on a report
  if (view.kind === "confirm_l4") return "Reject if unanswered.";
  if (!view.deadline_at) return "No deadline: this waits for you.";
  const what = view.default_action === "choose_default" ? `choose ${view.payload.body.default_option}` : view.default_action;
  return `Default at ${fmtTime(view.deadline_at)}: ${what}.`;
}

// ---- dialogs -----------------------------------------------------------------------------------------------------------
function ask({ title, lead, fields, confirm, danger, onConfirm }) {
  const dlg = h("dialog", `dlg${danger ? " danger" : ""}`);
  const head = h("div", "dlg-h");
  head.append(h("h2", "", title));
  const body = h("div", "dlg-b");
  body.append(h("p", "", lead), ...fields);
  const foot = h("div", "dlg-f");
  const cancel = h("button", "btn btn-s", "Cancel");
  cancel.type = "button";
  const ok = h("button", `btn ${danger ? "btn-danger" : "btn-a"}`, confirm);
  ok.type = "button";
  foot.append(cancel, ok);
  dlg.append(head, body, foot);
  dlg.setAttribute("aria-label", title);
  cancel.addEventListener("click", () => dlg.close());
  ok.addEventListener("click", () => { if (onConfirm() !== false) dlg.close(); });
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

function field(label, control, hint) {
  const box = h("label", "field");
  box.append(h("span", "field-l", label), control);
  if (hint) box.append(h("span", "hint", hint));
  const err = h("span", "err");
  err.hidden = true;
  box.append(err);
  return box;
}

// ---- the form's parts (see the header) ---------------------------------------------------------------------------------
const titled = (node, source) => { if (source) node.title = source; return node; };   // the value's served field

function range(min, max, int) {
  const words = min !== null && max !== null ? `From ${min} to ${max}` : min !== null ? `At least ${min}` : max !== null
    ? `At most ${max}` : "";
  return [words, int ? "a whole number" : ""].filter(Boolean).join(", ");
}

// One native control: radios for `choices` ({value, label, source}), a select of `columns` (multiple unless column_ref), a
// number, date or text box. `value` is the initial value (undefined: none). The answer's read() is the value to send, or
// undefined while the control is empty or invalid; bad() is true while what is typed is invalid. `changed` runs on a change.
function control({ name, label, type, min = null, max = null, choices = [], columns = null, value, model }, changed) {
  const box = h("div", "gate-control");
  if (choices.length) {
    let chosen = choices.findIndex((c) => c.value === value);
    choices.forEach((c, i) => {
      const row = h("label", "gate-opt");
      const radio = h("input");
      radio.type = "radio";
      radio.name = name;
      radio.value = c.value === undefined ? "" : String(c.value);
      radio.checked = i === chosen;
      radio.addEventListener("change", () => { chosen = i; changed(); });
      row.append(radio, titled(h("span", "", c.label), c.source));
      box.append(row);
    });
    return { node: box, read: () => (chosen < 0 ? undefined : choices[chosen].value), bad: () => false };
  }
  if (columns) {
    const select = h("select", "input");
    select.name = name;
    select.setAttribute("aria-label", label);
    select.multiple = type !== "column_ref";
    const given = new Set([].concat(value ?? []));
    const inputs = new Set(columns.map((c) => c.input)).size;
    if (!select.multiple) {
      const none = h("option", "", "Choose a column");
      none.value = "";
      select.append(none);
    }
    for (const c of columns) {
      const option = h("option", "", `${c.label}${inputs > 1 ? ` (${c.input})` : ""} · ${c.dtype}`);
      option.value = c.value;
      option.title = "FieldView.columns[]: label, input, dtype";
      option.selected = given.has(c.value);
      select.append(option);
    }
    if (select.multiple) select.size = Math.min(columns.length, 8);
    select.addEventListener("change", changed);
    box.append(select);
    if (select.multiple) box.append(h("span", "hint meta", "Pick one or more"));   // an open list box, not a dropdown
    const read = () => {
      if (!select.multiple) return select.value || undefined;
      const picked = [...select.selectedOptions].map((o) => o.value);
      return picked.length ? picked : undefined;
    };
    return { node: box, read, bad: () => false };
  }
  const input = h("input", "input");
  input.name = name;
  input.setAttribute("aria-label", label);
  input.autocomplete = "off";
  const number = type === "int" || type === "float";
  input.type = number ? "number" : type === "date" ? "date" : "text";
  const raw = number || ["date", "string", "column_ref"].includes(type);        // sent as the control holds it, not typed()
  if (number) {
    input.step = type === "int" ? "1" : "any";
    input.inputMode = type === "int" ? "numeric" : "decimal";
    const safe = type === "int" ? Number.MAX_SAFE_INTEGER : null;  // an int past 2^53 would be rounded by Number(): refused
    if ((min ?? safe) !== null) input.min = String(min ?? -safe);
    if ((max ?? safe) !== null) input.max = String(max ?? safe);
  }
  if (value !== undefined) input.value = typeof value === "string" ? value : JSON.stringify(value);
  input.addEventListener("input", () => {
    input.setAttribute("aria-invalid", String(!input.validity.valid));
    changed();
  });
  box.append(input);
  const hint = number ? range(min, max, type === "int") : raw ? "" : "A number, true or false, or text";
  if (hint) box.append(titled(h("span", "hint meta", hint), number ? `${model}.min, max` : null));
  const read = () => {
    const text = input.value.trim();
    if (!text || !input.validity.valid) return undefined;
    return number ? Number(text) : raw ? text : typed(text);
  };
  return { node: box, read, bad: () => !input.validity.valid, input };
}

// The Technical toggle, closed: [text, served field] lines, an empty text left out.
function technical(lines) {
  const box = h("details", "acc gate-tech");
  const summary = h("summary");
  summary.append(h("span", "acc-t", "Technical"));
  const body = h("div", "acc-b");
  for (const [text, source] of lines) if (text) body.append(titled(h("p", "meta", text), source));
  box.append(summary, body);
  return box;
}

// Before an answer that stops the run: the client's showConfirm (Bot API 6.2; its text at most 256 characters), else the
// page's dialog. True to send.
function confirmStop(stops) {
  const text = `Your answer to ${stops.join(" and ")} ends the run: nothing more is spent.`;
  const sdk = window.Telegram?.WebApp;
  if (sdk?.showConfirm && sdk.isVersionAtLeast?.("6.2")) {
    const full = `Stop the run? ${text}`;
    const cut = full.length > 256 ? `${full.slice(0, 255)}…` : full;
    return new Promise((resolve) => sdk.showConfirm(cut, (ok) => resolve(Boolean(ok))));
  }
  return new Promise((resolve) => {
    const dlg = ask({ title: "Stop the run?", lead: text, fields: [], confirm: "Send and stop", danger: true,
      onConfirm: () => resolve(true) });
    dlg.addEventListener("close", () => resolve(false));
  });
}

function closing(on) {                                       // the client's closing confirmation (Bot API 6.2)
  const sdk = window.Telegram?.WebApp;
  if (sdk?.isVersionAtLeast?.("6.2")) (on ? sdk.enableClosingConfirmation : sdk.disableClosingConfirmation)?.call(sdk);
}

function answerText(item, choices) {                         // a settled item's answer, by its label where it has one
  const a = item.answer;
  if (!a || typeof a !== "object" || !("option" in a)) return show(a);
  return a.option === null ? show(a.value) : choices.find((c) => c.value === a.option)?.label ?? a.option;
}

// ---- the screen --------------------------------------------------------------------------------------------------------
export async function mount(el, { params, signal }) {
  const gid = params.gid;
  const path = `/api/gates/${encodeURIComponent(gid)}`;
  let view = await api("GET", path, { signal });
  let note = null;                               // {kind, text}: the last write's outcome, shown until the next action
  let busy = false;
  let primary = () => {};                        // (re)sets the MainButton from the current form
  let attempt = null;                            // {sig, key}: one Idempotency-Key per owner action
  let editing = false;                           // the plan gate's Edit is shown in place of its body
  let cookbooks = null;                          // the plan's CookbookDetail list, read on the first Edit
  let dirty = false;                             // the owner changed the form and has not sent it: closing confirmation on
  const changed = () => {
    if (!dirty) { dirty = true; closing(true); }
    primary();
  };
  const unsent = (on) => { if (dirty !== on) { dirty = on; closing(on); } };
  signal.addEventListener("abort", () => unsent(false), { once: true });
  const page = h("div", "gate-page");
  el.replaceChildren(page);

  const back = (box) => {
    const link = h("a", "gate-back", "Back to the run");
    link.setAttribute("href", routeHref(["run", view.run_id]));
    box.append(link);
  };

  async function reload() {
    editing = false;
    try {
      view = await api("GET", path, { signal });
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      note = { kind: "trap", text: `The gate could not be read again: ${e.message}` };
    }
    paint();
  }

  async function settle(commandId) {
    for (let i = 0; i < POLLS && !signal.aborted; i += 1) {
      const command = await api("GET", `/api/commands/${commandId}`, { signal });
      if (command.status === "done" || command.status === "rejected") {
        const result = command.result;
        if (command.status === "rejected" || (result && !result.ok)) {
          return { kind: "trap", text: `The engine did not apply it: ${result?.message || result?.code || "rejected"}`, final: true };
        }
        return { kind: "info", text: "Decision recorded.", final: true };
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
    return { kind: "mech", text: "Sent. The engine has not applied it yet: refresh this screen in a moment.", final: false };
  }

  // The outcome note lives in its own slot, so a failed send keeps what the owner typed.
  function fillNote() {
    const slot = page.querySelector(".gate-note-slot");
    if (!slot) return;
    if (!note) { slot.replaceChildren(); return; }
    const strip = h("p", "strip", note.text);
    strip.dataset.name = "gate-note";
    strip.setAttribute("role", note.kind === "trap" ? "alert" : "status");
    slot.replaceChildren(strip);
  }

  function lock(on) {                                            // the form stays as typed while a write is under way
    for (const control of page.querySelectorAll("button, input, select, textarea")) control.disabled = on;
    if (!on) for (const box of page.querySelectorAll(".gate-unsure input:checked")) box.dispatchEvent(new Event("change"));
    primary();
  }

  async function send(body) {
    if (busy) return;
    const sig = JSON.stringify(body);
    if (!attempt || attempt.sig !== sig) attempt = { sig, key: newKey() };
    busy = true;
    note = null;
    fillNote();
    lock(true);
    let accepted = null;
    try {
      accepted = await api("POST", path, { body, key: attempt.key, signal });
    } catch (e) {
      if (signal.aborted || e?.status === 401) return;
      if (e instanceof ApiError && e.code === "conflict") {
        attempt = null;                                          // the tag moved: a new action, read again below
        note = { kind: "trap", text: e.message };
        toast(e.message, "trap");
        accepted = false;
      } else {
        note = { kind: "trap", text: `Not sent: ${e.message} Tap again to retry.` };   // same key on the retry
      }
    }
    if (accepted) {
      unsent(false);                                            // sent: nothing is lost by closing now
      try {
        const outcome = await settle(accepted.command_id);
        note = outcome;
        if (!outcome.final) {                                   // still pending: one command per owner action, so stay locked
          fillNote();                                           // (the key is kept); a refresh of the screen reads the gate anew
          return;
        }
        attempt = null;
      } catch (e) {
        if (signal.aborted || e?.status === 401) return;
        note = { kind: "trap", text: `The engine's answer could not be read: ${e.message}` };
      }
    }
    busy = false;
    if (accepted === null) { lock(false); fillNote(); return; }   // not sent: the form stays as it was
    await reload();
  }

  // ---- paint -------------------------------------------------------------------------------------------------------------
  function header(box, kicker, title) {
    back(box);
    box.append(h("p", "gate-kicker meta", kicker), h("h1", "gate-title", title), h("div", "gate-note-slot"));
  }

  function decided(box, status, by, at) {
    const line = `${status}${by ? ` by ${by}` : ""}${at ? `, ${fmtTime(at)}` : ""}`;
    const state = namedState("decided", `Decided: ${line}`);
    box.append(state);
  }

  function paintGate(box) {
    const open = view.status === "open";
    header(box, `${LABEL[view.kind] || view.kind} · opened ${fmtTime(view.created_at)}`, view.payload.title);
    if (view.withheld.length) box.append(banner(view.withheld));
    if (view.hidden) {
      box.append(namedState("hidden", "No longer needed: the plan changed"));
      return;
    }
    const tag = view.payload_sha256;
    if (open && editing) { paintEdit(box, tag); return; }
    box.append(h("p", "gate-prompt", view.payload.prompt), ...bodyOf(view));
    if (!open) { decided(box, view.status, view.decided_by, view.decided_at); return; }
    let chosen = null;
    if (view.kind === "method_choice") {
      const group = h("fieldset", "gate-options");
      group.append(h("legend", "pane-head", "Options"));
      for (const o of view.payload.body.options) {
        const label = h("label", "gate-opt");
        const radio = h("input");
        radio.type = "radio";
        radio.name = "option";
        radio.value = o.id;
        if (o.id === view.payload.body.default_option && chosen === null) { radio.checked = true; chosen = o.id; }
        radio.addEventListener("change", () => { chosen = o.id; primary(); });
        label.append(radio, h("span", "", o.label));
        if (o.why_not) label.append(h("span", "meta", `not chosen automatically: ${o.why_not}`));
        group.append(label);
      }
      box.append(group);
    }
    const line = defaultLine(view);
    if (line) box.append(h("p", "meta gate-default", line));
    const row = h("div", "btn-row");
    if (view.kind === "plan" && view.payload.body.cookbooks.length) {
      const edit = h("button", "btn btn-s", "Edit");
      edit.type = "button";
      edit.addEventListener("click", () => { editing = true; paint(); });
      row.append(edit);
    }
    const reject = h("button", "btn btn-s btn-danger", "Reject");
    reject.type = "button";
    reject.addEventListener("click", () => rejectDialog(tag));
    row.append(reject);
    box.append(row);
    primary = () => setMainButton({
      text: PRIMARY[view.kind] || "Approve", enabled: !busy && (view.kind !== "method_choice" || chosen !== null), signal,
      onClick: () => send(view.kind === "method_choice" ? act("choose", { payload_sha256: tag, option: chosen })
        : act("approve", { payload_sha256: tag })) });
    primary();
  }

  // The plan gate's Edit (see the header): each cookbook's params as typed fields, kept as planned until changed.
  function paintEdit(box, tag) {
    box.append(h("h2", "pane-head", "Edit the plan"), h("p", "meta",
      "Change what should differ: a field left as planned keeps its value. The plan is compiled again and comes back to you "
      + "as a new revision."));
    const slot = h("div", "gate-edit");
    const why = h("fieldset", "gate-q");
    why.dataset.name = "edit-feedback";
    const feedback = h("textarea", "input");
    feedback.rows = 2;
    feedback.maxLength = 500;
    feedback.setAttribute("aria-label", "Why (optional)");
    why.append(h("legend", "gate-q-text", "Why (optional)"), feedback);
    const row = h("div", "btn-row");
    const cancel = h("button", "btn btn-s", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", () => { editing = false; paint(); });
    row.append(cancel);
    box.append(slot, why, row);
    const reads = [];                                            // [cookbook, param, control]
    const changes = () => {
      const params = {};
      for (const [cookbook, name, c] of reads) {
        if (c.bad()) return null;
        const v = c.read();
        if (v !== undefined) (params[cookbook] ??= {})[name] = v;
      }
      return Object.keys(params).length ? params : null;
    };
    primary = () => setMainButton({ text: "Send the edit", enabled: !busy && changes() !== null, signal, onClick: () => {
      const params = changes();
      if (params === null) return undefined;
      const body = act("edit", { payload_sha256: tag, changes: { params } });
      if (feedback.value.trim()) body.feedback = feedback.value.trim();
      return send(body);
    } });
    primary();
    const model = "CookbookDetail.params[]";
    const fill = () => {
      slot.replaceChildren();
      for (const d of cookbooks) {
        if (cookbooks.length > 1) slot.append(titled(h("h3", "pane-head", d.card.title), "CookbookCard.title"));
        for (const p of d.params) {
          const id = `${d.card.cookbook_id}.${p.name}`;
          const label = p.label ?? p.name;
          const set = h("fieldset", "gate-q");
          set.dataset.name = id;
          set.append(titled(h("legend", "gate-q-text", label), `${model}.label`));
          if (p.explain?.plain) set.append(titled(h("p", "gate-plain", p.explain.plain), `${model}.explain.plain`));
          const values = p.type === "bool" ? [{ value: true, label: "Yes" }, { value: false, label: "No" }]
            : p.type === "enum"
              ? (p.values ?? []).map((v) => ({ value: v, label: p.value_labels?.[v] ?? v, source: `${model}.value_labels` }))
              : [];
          const c = control({ name: id, label, type: p.type, min: p.min ?? null, max: p.max ?? null, model, value: undefined,
            choices: values.length ? [{ value: undefined, label: KEEP }, ...values] : [] }, changed);
          if (c.input) c.input.placeholder = KEEP;
          set.append(c.node);
          if ("default" in p) {
            set.append(titled(h("p", "meta gate-default", `Cookbook default: ${p.default === null ? "none" : show(p.default)}`),
              `${model}.default`));
          }
          set.append(technical([[p.explain?.technical, `${model}.explain.technical`], [p.description, `${model}.description`],
            [`Parameter: ${id}`, "CookbookCard.cookbook_id, CookbookDetail.params[].name"]]));
          reads.push([d.card.cookbook_id, p.name, c]);
          slot.append(set);
        }
      }
      window.UI?.init(slot);
      primary();
    };
    const load = async () => {
      if (!cookbooks) {
        skeleton(slot, "text");
        try {
          cookbooks = await Promise.all(view.payload.body.cookbooks.map((id) =>
            api("GET", `/api/cookbooks/${encodeURIComponent(id)}`, { signal })));
        } catch (e) {
          if (signal.aborted || e?.status === 401) return;
          problemPanel(slot, e, { retry: load });
          return;
        }
        if (!slot.isConnected) return;                         // left while loading (Cancel, a new paint): the list is kept
      }
      fill();
    };
    load();
  }

  function rejectDialog(tag) {
    const feedback = h("textarea", "input");
    feedback.rows = 3;
    feedback.maxLength = 500;
    ask({ title: "Reject this?", lead: "The run follows the rejection: it does not go on with what this gate asks.",
      fields: [field("Why (optional)", feedback)], confirm: "Reject", danger: true,
      onConfirm() {
        const body = act("reject", { payload_sha256: tag });
        if (feedback.value.trim()) body.feedback = feedback.value.trim();
        send(body);
        return true;
      } });
  }

  // An item with a field (see the header); its read entry, or null when it is not open.
  function fieldItem(set, item, f) {
    set.append(titled(h("legend", "gate-q-text", f.label), "FieldView.label"));
    if (f.plain) set.append(titled(h("p", "gate-plain", f.plain), "FieldView.plain"));
    else if (f.note) set.append(namedState(f.note, "No plain explanation yet: this parameter comes from a draft cookbook."));
    const choices = f.values.map((v) => ({ value: v.value, label: v.label, source: "FieldView.values[].label" }));
    const tech = technical([[f.technical, "FieldView.technical"], [`Asked as: ${item.text}`, "QuestionView.text"],
      [f.param && `Parameter: ${f.param}`, "FieldView.param"]]);
    if (item.status !== "open") {
      set.append(titled(h("p", "meta", `${item.status}: ${answerText(item, choices)}`), "QuestionView.answer"), tech);
      return null;
    }
    const unsure = !choices.length && f.default === NOT_SURE;     // a free-typed item with no default of its own
    const value = choices.length ? f.default ?? undefined : f.default === null || unsure ? undefined : typed(f.default);
    const c = control({ name: item.name, label: f.label, type: f.type, min: f.min, max: f.max, choices, value, model: "FieldView",
      columns: f.columns_state === "listed" ? f.columns : null }, changed);
    set.append(c.node);
    if (f.columns_state === "not_profiled") {
      set.append(namedState("not_profiled", "Columns not profiled yet: type the column name."));
    }
    if (f.columns_state === "withheld:local_only") {
      set.append(namedState("withheld", "Column names withheld: open it on the PC, or type the name."));
    }
    let read = c.read;
    if (unsure) {
      const row = h("label", "gate-opt gate-unsure");
      const box = h("input");
      box.type = "checkbox";
      box.addEventListener("change", () => {
        for (const x of c.node.querySelectorAll("input, select")) x.disabled = box.checked;
        changed();
      });
      row.append(box, h("span", "", NOT_SURE_LABEL));
      set.append(row);
      read = () => (box.checked ? NOT_SURE : c.read());
    }
    const shown = unsure ? NOT_SURE_LABEL : value !== undefined && !choices.length ? show(value) : f.default_label;   // decoded
    set.append(titled(h("p", "meta gate-default", shown === null ? "No default: waiting for you." : `Default: ${shown}`),
      "FieldView.default_label"));
    if (STOPS.has(f.default) && item.consequence) {
      set.append(titled(h("p", "meta", `If unanswered: ${item.consequence}`), "QuestionView.consequence"));
    }
    set.append(tech);
    return { read, name: f.label, choices };
  }

  function paintBatch(box) {
    header(box, `Questions · ${view.items.length} in this batch`, "Questions for you");
    const shown = view.items.filter((i) => !i.hidden);
    if (!shown.length) {
      box.append(namedState("hidden", "No longer needed: the plan changed"));
      return;
    }
    if (view.deadline_at && view.open) box.append(h("p", "meta gate-default", `Unanswered by ${fmtTime(view.deadline_at)}, the defaults are used.`));
    const reads = [];                                            // {item, read: () => value | undefined, name, choices}
    for (const item of shown) {
      const set = h("fieldset", "gate-q");
      set.dataset.name = item.name;
      box.append(set);
      if (item.field) {
        const entry = fieldItem(set, item, item.field);
        if (entry) reads.push({ item, ...entry });
        continue;
      }
      set.append(h("legend", "gate-q-text", item.text));
      const choices = item.options.map((o) => ({ value: o.id, label: o.label }));
      if (item.status !== "open") {
        set.append(h("p", "meta", `${item.status}: ${show(item.answer)}`));
      } else if (item.options.length) {
        const group = `q-${item.question_id}`;
        let value = item.default_option;
        for (const o of item.options) {
          const label = h("label", "gate-opt");
          const radio = h("input");
          radio.type = "radio";
          radio.name = group;
          radio.value = o.id;
          radio.checked = o.id === value;
          radio.addEventListener("change", () => { value = o.id; changed(); });
          label.append(radio, h("span", "", o.label));
          set.append(label);
        }
        reads.push({ item, read: () => value ?? undefined, name: item.text, choices });
      } else {
        const input = h("input", "input");
        input.type = "text";
        input.name = item.name;
        input.setAttribute("aria-label", item.text);
        input.autocomplete = "off";
        input.addEventListener("input", changed);
        set.append(input, h("span", "hint meta", "A number, true or false, or text"));
        reads.push({ item, read: () => (input.value.trim() ? typed(input.value) : undefined), name: item.text, choices });
      }
      if (item.consequence) set.append(h("p", "meta", `If unanswered: ${item.consequence}`));
    }
    if (!reads.length) {                                         // nothing open: the answers read-only
      box.append(namedState("decided", view.open ? "Nothing here is open." : "Answered or closed."));
      return;
    }
    const values = () => {
      const out = {};
      for (const { item, read } of reads) {
        const v = read();
        if (v === undefined) return null;
        out[item.name] = v;
      }
      return out;
    };
    // "<label>" (<the answer's label>), for each answer that stops the run: "not_sure" even typed (as intake reads it), "abort"
    // only as an offered option (a failed step's); typed into a free param it is just text
    const stops = (pick) => reads.map((r) => [r, pick(r)])
      .filter(([r, v]) => v === NOT_SURE || (STOPS.has(v) && r.choices.some((c) => c.value === v)))
      .map(([r, v]) => `"${r.name}" (${r.choices.find((c) => c.value === v)?.label ?? (v === NOT_SURE ? NOT_SURE_LABEL : v)})`);
    const answer = async () => {
      const v = values();
      if (v === null) return undefined;
      const stopping = stops((r) => v[r.item.name]);
      if (stopping.length && !(await confirmStop(stopping))) return undefined;
      return send(act("answer", { values: v }));
    };
    let defaults = null;
    if (reads.every(({ item }) => item.default_option !== null)) {
      defaults = async () => {
        const stopping = stops((r) => r.item.default_option);
        if (stopping.length && !(await confirmStop(stopping))) return undefined;
        return send(act("answer", { use_defaults: true }));
      };
    }
    const native = defaults !== null && setSecondaryButton({ text: "Use the defaults", onClick: defaults, signal });
    if (defaults && !native) {
      const row = h("div", "btn-row");
      const button = h("button", "btn btn-s", "Use the defaults");
      button.type = "button";
      button.addEventListener("click", defaults);
      row.append(button);
      box.append(row);
    }
    primary = () => {
      setMainButton({ text: "Send answers", enabled: !busy && values() !== null, signal, onClick: answer });
      if (native) setSecondaryButton({ text: "Use the defaults", enabled: !busy, onClick: defaults, signal });
    };
    primary();
  }

  function paint() {
    if (signal.aborted) return;
    primary = () => {};
    unsent(false);                                               // a new paint holds nothing the owner typed
    const box = h("div", "gate-body");
    box.dataset.kind = view.object === "gate" ? view.kind : "questions";
    box.dataset.status = view.object === "gate" ? view.status : (view.open ? "open" : "closed");
    clearMainButton();
    clearSecondaryButton();
    if (view.object === "gate") paintGate(box); else paintBatch(box);
    page.replaceChildren(box);
    fillNote();
    window.UI?.init(box);
  }
  paint();
}
