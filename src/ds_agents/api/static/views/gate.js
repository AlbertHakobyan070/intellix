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
//   method, Approve report, Approve, Continue; "Send answers" for a batch. The alternatives are page buttons: Edit (a plan
//   with cookbooks: `changes` is {params}, from a JSON object the owner types), Reject (a dialog, feedback up to 500
//   characters), "Use the defaults" (a batch whose every open item has one).
// - "Send answers" sends `values` keyed by each open item's `name`: an item with options sends its option id; a free-text
//   item's typed text goes through typed(), GateActionIn's rule (section 3.3; F2-4): JSON.parse of the trimmed text, kept
//   unless it fails, is or holds a non-finite number, or is an integer outside +-(2^53-1), which is sent as typed.
// - A write: one Idempotency-Key per owner action, reused for that action's retries; the answer is 202 with a command, which
//   is polled (GET /api/commands/{id}) until it is done or rejected, then the gate is read again. A 409 shows its message and
//   reads the gate again, which then shows its new state: decided, hidden, or open with a new tag to decide with (L7; R7-1).
import { ApiError, api, newKey } from "../api.js";
import { clearMainButton, fmtDuration, fmtTime, fmtUsd, h, namedState, routeHref, setMainButton, toast } from "./common.js";

const PRIMARY = { plan: "Approve plan", argus_plan: "Approve plan", approve_l2: "Approve action", approve_l3: "Approve action",
  confirm_l4: "Confirm", deviation: "Approve deviation", method_choice: "Choose method", report: "Approve report",
  review: "Approve", phase: "Continue" };
const LABEL = { plan: "Plan gate", argus_plan: "Research plan gate", approve_l2: "Approval (L2)", approve_l3: "Approval (L3, writes)",
  confirm_l4: "Confirmation (L4)", deviation: "Deviation", method_choice: "Method choice", report: "Report", review: "Review",
  phase: "Phase" };
const POLLS = 12;
const POLL_MS = 700;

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

// ---- the screen --------------------------------------------------------------------------------------------------------
export async function mount(el, { params, signal }) {
  const gid = params.gid;
  const path = `/api/gates/${encodeURIComponent(gid)}`;
  let view = await api("GET", path, { signal });
  let note = null;                               // {kind, text}: the last write's outcome, shown until the next action
  let busy = false;
  let primary = () => {};                        // (re)sets the MainButton from the current form
  let attempt = null;                            // {sig, key}: one Idempotency-Key per owner action
  const page = h("div", "gate-page");
  el.replaceChildren(page);

  const back = (box) => {
    const link = h("a", "gate-back", "Back to the run");
    link.setAttribute("href", routeHref(["run", view.run_id]));
    box.append(link);
  };

  async function reload() {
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
    for (const control of page.querySelectorAll("button, input")) control.disabled = on;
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
    const tag = view.payload_sha256;
    if (view.kind === "plan" && view.payload.body.cookbooks.length) {
      const edit = h("button", "btn btn-s", "Edit");
      edit.type = "button";
      edit.addEventListener("click", () => editDialog(tag));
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

  function editDialog(tag) {
    const params = h("textarea", "input mono");
    params.rows = 5;
    params.placeholder = '{"alpha": 0.01}';
    const feedback = h("textarea", "input");
    feedback.rows = 2;
    feedback.maxLength = 500;
    const first = field("Parameters to change (a JSON object)", params, "Only the cookbooks' parameters of this plan can change.");
    const second = field("Why (optional)", feedback);
    ask({ title: "Edit the plan", lead: "The plan is revised with these parameters and comes back to you as a new revision.",
      fields: [first, second], confirm: "Send the edit",
      onConfirm() {
        const err = first.querySelector(".err");
        let parsed;
        try { parsed = JSON.parse(params.value); } catch { parsed = null; }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || !Object.keys(parsed).length) {
          err.textContent = "Type a JSON object with at least one parameter, such as {\"alpha\": 0.01}.";
          err.hidden = false;
          return false;
        }
        const body = act("edit", { payload_sha256: tag, changes: { params: parsed } });
        if (feedback.value.trim()) body.feedback = feedback.value.trim();
        send(body);
        return true;
      } });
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

  function paintBatch(box) {
    header(box, `Questions · ${view.items.length} in this batch`, "Questions for you");
    const shown = view.items.filter((i) => !i.hidden);
    if (!shown.length) {
      box.append(namedState("hidden", "No longer needed: the plan changed"));
      return;
    }
    if (view.deadline_at && view.open) box.append(h("p", "meta gate-default", `Unanswered by ${fmtTime(view.deadline_at)}, the defaults are used.`));
    const reads = [];                                            // [item, () => value | undefined]
    for (const item of shown) {
      const set = h("fieldset", "gate-q");
      set.dataset.name = item.name;
      set.append(h("legend", "gate-q-text", item.text));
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
          radio.addEventListener("change", () => { value = o.id; primary(); });
          label.append(radio, h("span", "", o.label));
          set.append(label);
        }
        reads.push([item, () => value ?? undefined]);
      } else {
        const input = h("input", "input");
        input.type = "text";
        input.name = item.name;
        input.setAttribute("aria-label", item.text);
        input.autocomplete = "off";
        input.addEventListener("input", () => primary());
        set.append(input, h("span", "hint meta", "A number, true or false, or text"));
        reads.push([item, () => (input.value.trim() ? typed(input.value) : undefined)]);
      }
      if (item.consequence) set.append(h("p", "meta", `If unanswered: ${item.consequence}`));
      box.append(set);
    }
    if (!reads.length) {                                         // nothing open: the answers read-only
      box.append(namedState("decided", view.open ? "Nothing here is open." : "Answered or closed."));
      return;
    }
    const values = () => {
      const out = {};
      for (const [item, read] of reads) {
        const v = read();
        if (v === undefined) return null;
        out[item.name] = v;
      }
      return out;
    };
    if (reads.every(([item]) => item.default_option !== null)) {
      const row = h("div", "btn-row");
      const defaults = h("button", "btn btn-s", "Use the defaults");
      defaults.type = "button";
      defaults.addEventListener("click", () => send(act("answer", { use_defaults: true })));
      row.append(defaults);
      box.append(row);
    }
    primary = () => setMainButton({ text: "Send answers", enabled: !busy && values() !== null, signal,
      onClick: () => { const v = values(); return v === null ? undefined : send(act("answer", { values: v })); } });
    primary();
  }

  function paint() {
    if (signal.aborted) return;
    primary = () => {};
    const box = h("div", "gate-body");
    box.dataset.kind = view.object === "gate" ? view.kind : "questions";
    box.dataset.status = view.object === "gate" ? view.status : (view.open ? "open" : "closed");
    clearMainButton();
    if (view.object === "gate") paintGate(box); else paintBatch(box);
    page.replaceChildren(box);
    fillNote();
    window.UI?.init(box);
  }
  paint();
}
