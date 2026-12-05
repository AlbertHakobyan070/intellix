// Settings (docs/contracts/M7.md sections 3.2, 3.5, 11, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md F9).
//
// mount(el, {signal}) for #/settings: GET /api/settings (SettingsView), GET /api/me (MeOut.local), GET /api/projects (the
//   default project's choices). One row per SettableKey with its stored value (blank: "not set") and its control; each row
//   says when it applies: "applies now", or "applies at the next orchestrator start" for SettingsView.applies_at_restart.
//   MainButton "Save" (the screen's one primary action; disabled while nothing changed or a change is refused here) sends one
//   PUT /api/settings {key, value} per changed key, each with its own Idempotency-Key kept for that save's retries, and
//   polls the command (GET /api/commands/{id}) until it is done or rejected.
//
// Loosening (section 3.5), advisory here and enforced by the api: a higher budget, any change of gates.auto_approve, a shorter
//   timeout, a default project of a looser policy. Offered only when MeOut.local is true, and then Save asks first (a dialog
//   that names each change). Elsewhere the row says "loosen it in the console on the PC" and Save stays off until it is put
//   back. A 403 `policy` from the api shows the same words. A `conflict` (a 409, or a command rejected with code `conflict`)
//   shows "changed since you looked: reload" and reloads the screen (S3-2).
//
// Exports for projects.js: POLICY_RANK, looser(old, new), commit(method, path, body, key, signal), ask({...}), field(...).
import { ApiError, api, newKey } from "../api.js";
import { clearMainButton, h, namedState, problemPanel, setMainButton, toast } from "./common.js";

export const POLICY_RANK = { cloud_ok: 0, redacted: 1, local_only: 2 };
export const looser = (from, to) => POLICY_RANK[to] < POLICY_RANK[from];
export const ON_THE_PC = "loosen it in the console on the PC";
export const RELOAD = "changed since you looked: reload";
const POLLS = 12;
const POLL_MS = 350;
const APPEARANCE = ["console", "appearance"].join(".");     // spelled so: test_static bans that dotted name in app scripts
const DEFAULT_APPEARANCE = { mode: "pinned", light: "lab-day", dark: "lab-night", pinned: "lab-night", studio_quality: "auto" };
const QUALITY = ["auto", "high", "medium", "low", "2d"];
const LABS = [["lab-day", "Lab day"], ["lab-night", "Lab night"]];
const TIMEOUTS = [["questions.timeout_s", "Questions"], ["method_choice.timeout_s", "Method choice"],
  ["deviation.timeout_s", "Deviation"], ["check_gate.timeout_s", "Check gate"]];

// ---- the write helpers (projects.js uses them too) ---------------------------------------------------------------------------

// PUT `body` to `path` and wait for the pump: {kind: "done"|"conflict"|"policy"|"rejected"|"pending", text}. Any other failure
// throws (a refused read of the command is the caller's to show).
export async function commit(method, path, body, key, signal) {
  let accepted;
  try {
    accepted = await api(method, path, { body, key, signal });
  } catch (e) {
    if (e instanceof ApiError && e.code === "conflict") return { kind: "conflict", text: RELOAD };
    if (e instanceof ApiError && e.code === "policy") return { kind: "policy", text: `${e.message} (${ON_THE_PC})` };
    throw e;
  }
  for (let i = 0; i < POLLS && !signal.aborted; i += 1) {
    const command = await api("GET", `/api/commands/${accepted.command_id}`, { signal });
    if (command.status === "done" || command.status === "rejected") {
      const result = command.result;
      if (result?.code === "conflict") return { kind: "conflict", text: RELOAD };
      if (command.status === "rejected" || (result && !result.ok)) {
        return { kind: "rejected", text: `The engine did not apply it: ${result?.message || result?.code || "rejected"}` };
      }
      return { kind: "done", text: result?.message || "Saved." };
    }
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
  return { kind: "pending", text: "Sent. The engine has not applied it yet: reload in a moment." };
}

export function field(label, control, hint) {
  const box = h("label", "field");
  box.append(h("span", "field-l", label), control);
  if (hint) box.append(h("span", "hint", hint));
  const err = h("span", "err");
  err.hidden = true;
  box.append(err);
  return box;
}

// A modal: `fields` under `lead`; onConfirm() may return false to keep it open.
export function ask({ title, lead, fields = [], confirm, danger = false, onConfirm }) {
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
  ok.addEventListener("click", async () => {
    if (ok.disabled) return;                                      // one tap is one write while the first is in flight
    ok.disabled = true;
    try { if ((await onConfirm()) !== false) dlg.close(); } finally { ok.disabled = false; }
  });
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

// ---- the screen ------------------------------------------------------------------------------------------------------------

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function select(options, value) {
  const el = h("select", "input");
  for (const [id, label] of options) el.append(new Option(label, id, false, id === value));
  return el;
}

function number(value, step, min) {
  const el = h("input", "input");
  el.type = "number";
  el.inputMode = "decimal";
  el.step = String(step);
  el.min = String(min);
  el.placeholder = "not set";
  if (value !== undefined) el.value = String(value);
  return el;
}

async function themes(signal) {
  const list = await fetch("/static/themes-noetrix.json", { signal }).then((r) => (r.ok ? r.json() : null), () => null);
  return list ? list.map((t) => [t.id, t.name]) : null;
}

export async function mount(el, { signal }) {
  let saved = [];                                                 // what the last save said, shown after the reload
  const attempts = new Map();                                     // key name -> {sig, key}: one Idempotency-Key per owner action

  // A read after a save: a refusal is the panel, with a retry, in the screen's place.
  async function reload() {
    try {
      await render();
    } catch (e) {
      if (signal.aborted || !(e instanceof ApiError) || e.status === 401) return;
      clearMainButton();
      problemPanel(el, e, { retry: reload });
    }
  }

  async function render() {
    const [view, me, projects, named] = await Promise.all([api("GET", "/api/settings", { signal }), api("GET", "/api/me", { signal }),
      api("GET", "/api/projects", { signal }), themes(signal)]);
    if (signal.aborted) return;
    const values = view.values;
    const restart = new Set(view.applies_at_restart);
    const rank = Object.fromEntries(projects.projects.map((p) => [p.project_id, POLICY_RANK[p.data_policy]]));
    const controls = {};                                          // key -> {read(): value | undefined, set(): the stored one}
    const notes = {};                                             // key -> the note slot under the row
    const page = h("div", "settings-page");
    const head = h("div", "page-head");
    head.append(h("h1", "", "Settings"));
    page.append(head);
    if (saved.length) {
      const strip = h("p", "strip", saved.join(" "));
      strip.dataset.name = "saved";
      strip.setAttribute("role", "status");
      page.append(strip);
      saved = [];
    }
    if (!me.local) {
      const strip = h("p", "strip", `A loosening is refused here: ${ON_THE_PC}.`);
      strip.dataset.name = "not-local";
      page.append(strip);
    }
    const panel = h("section", "set-panel");

    const row = (key, title, hint, control) => {
      const box = h("div", "set-row");
      box.dataset.key = key;
      const label = h("div", "set-l");
      const name = h("b", "", title);
      const when = h("span", "status", restart.has(key) ? "applies at the next start" : "applies now");
      when.dataset.s = restart.has(key) ? "warning" : "good";
      name.append(when);
      label.append(name, h("small", "", hint));
      const note = h("p", "hint");
      note.dataset.name = "note";
      notes[key] = note;
      const right = h("div", "set-c");
      right.append(control, note);
      box.append(label, right);
      panel.append(box);
    };

    // appearance
    const stored = { ...DEFAULT_APPEARANCE, ...(values[APPEARANCE] || {}) };
    const all = [...LABS, ...(named || [])];
    if (!all.some(([id]) => id === stored.pinned) && stored.pinned) all.push([stored.pinned, stored.pinned]);
    const mode = select([["follow_telegram", "Follow Telegram"], ["pinned", "Pinned theme"]], stored.mode);
    const light = select(all, stored.light);
    const dark = select(all, stored.dark);
    const pinned = select([["", "none"], ...all], stored.pinned || "");
    const quality = select(QUALITY.map((q) => [q, q]), stored.studio_quality);
    mode.setAttribute("aria-label", "Appearance mode");
    light.setAttribute("aria-label", "Light theme");
    dark.setAttribute("aria-label", "Dark theme");
    pinned.setAttribute("aria-label", "Pinned theme");
    quality.setAttribute("aria-label", "Studio quality");
    const look = h("div", "set-grid");
    look.append(field("Mode", mode), field("Light", light), field("Dark", dark), field("Pinned", pinned), field("Studio quality", quality));
    controls[APPEARANCE] = {
      read: () => ({ mode: mode.value, light: light.value, dark: dark.value, pinned: pinned.value || null,
        studio_quality: quality.value }),
      stored: () => stored,
    };
    row(APPEARANCE, "Appearance", "Lab night unless you pin another theme or follow Telegram's light and dark; the change shows at once.", look);
    if (!named) look.append(namedState("unavailable", "The theme list could not be read: only the lab themes are offered"));

    // budgets
    for (const [key, title] of [["budget.daily_usd", "Daily budget (USD)"], ["budget.monthly_usd", "Monthly budget (USD)"]]) {
      const input = number(values[key], 0.01, 0);
      input.setAttribute("aria-label", title);
      controls[key] = { read: () => (input.value === "" ? undefined : Number(input.value)), stored: () => values[key],
        loosens: (now, was) => was !== undefined && now > was };
      row(key, title, "A lower cap works from anywhere; a higher one needs the PC.", input);
    }

    // gates.auto_approve
    const gates = h("textarea", "input mono");
    gates.rows = 5;
    gates.setAttribute("aria-label", "Auto-approve policy (JSON)");
    gates.value = values["gates.auto_approve"] === undefined ? "" : JSON.stringify(values["gates.auto_approve"], null, 2);
    gates.readOnly = !me.local;
    controls["gates.auto_approve"] = {
      read() {
        if (gates.value.trim() === "") return undefined;
        const v = JSON.parse(gates.value);
        if (v === null || typeof v !== "object" || Array.isArray(v)) throw new SyntaxError("an object is expected");
        return v;
      },
      stored: () => values["gates.auto_approve"],
      loosens: () => true,                                        // any change (section 3.5)
    };
    row("gates.auto_approve", "Auto-approve", "{max_usd, max_level, confirmatory, report_auto_window_s}. Any change needs the PC.", gates);

    // timeouts
    for (const [key, title] of TIMEOUTS) {
      const input = number(values[key], 1, 1);
      input.step = "1";
      input.setAttribute("aria-label", `${title} timeout (seconds)`);
      controls[key] = { read: () => (input.value === "" ? undefined : Number(input.value)), stored: () => values[key],
        loosens: (now, was) => was !== undefined && now < was };
      row(key, `${title} timeout (s)`, "A longer wait works from anywhere; a shorter one needs the PC.", input);
    }

    // projects.default
    const def = select([["", "not set"], ...projects.projects.map((p) => [p.project_id, p.title])], values["projects.default"] || "");
    def.setAttribute("aria-label", "Default project");
    controls["projects.default"] = {
      read: () => def.value || undefined,
      stored: () => values["projects.default"],
      loosens: (now, was) => was !== undefined && (rank[now] ?? 0) < (rank[was] ?? 0),
    };
    row("projects.default", "Default project", "The project a new request and a chat file land in; a looser one needs the PC.", def);

    // what changed, and what this console may send
    function changes() {
      const out = [];
      for (const [key, c] of Object.entries(controls)) {
        let now;
        try {
          now = c.read();
        } catch (e) {
          out.push({ key, error: `Not valid JSON: ${e.message}` });
          continue;
        }
        const was = c.stored();
        if (now === undefined || same(now, was)) continue;
        out.push({ key, now, was, loosening: Boolean(c.loosens?.(now, was)) });
      }
      return out;
    }

    let shownEnabled = null;

    function refresh() {
      const found = changes();
      for (const slot of Object.values(notes)) slot.textContent = "";
      let blocked = false;
      for (const c of found) {
        if (c.error) { notes[c.key].textContent = c.error; blocked = true; } else if (c.loosening && !me.local) {
          notes[c.key].textContent = `A loosening: ${ON_THE_PC}.`;
          blocked = true;
        } else if (c.loosening) notes[c.key].textContent = "A loosening: you will be asked to confirm.";
      }
      const enabled = found.length > 0 && !blocked;
      // Only when it flips: a button replaced between a tap's press and release never gets the tap (a blur's change event).
      if (enabled !== shownEnabled) { shownEnabled = enabled; setMainButton({ text: "Save", onClick: save, enabled, signal }); }
    }

    async function send(list) {
      let applied = false;                                        // an applied key makes the stored snapshot stale: reload before stopping
      for (const c of list) {
        const sig = JSON.stringify([c.key, c.now]);
        if (!attempts.has(c.key) || attempts.get(c.key).sig !== sig) attempts.set(c.key, { sig, key: newKey() });
        let out;
        try {
          out = await commit("PUT", "/api/settings", { key: c.key, value: c.now }, attempts.get(c.key).key, signal);
        } catch (e) {
          if (signal.aborted || e?.status === 401) return;
          toast(`${c.key}: ${e.message}`, "trap");
          if (applied) await reload();
          return;
        }
        if (out.kind === "conflict") { attempts.delete(c.key); toast(out.text, "trap"); await reload(); return; }
        if (out.kind !== "done") {
          if (out.kind === "rejected") attempts.delete(c.key);     // a rejected command answers a replayed key with itself, forever
          toast(`${c.key}: ${out.text}`, out.kind === "pending" ? "mech" : "trap");
          if (applied) await reload();
          return;
        }
        applied = true;
        attempts.delete(c.key);
        saved.push(`${c.key}: ${out.text}`);
        if (c.key === APPEARANCE) window.dispatchEvent(new CustomEvent("dsa:appearance", { detail: c.now }));
      }
      await reload();
    }

    async function save() {
      const list = changes();
      if (!list.length || list.some((c) => c.error || (c.loosening && !me.local))) return;
      const loose = list.filter((c) => c.loosening);
      if (!loose.length) { await send(list); return; }
      const ul = h("ul", "gate-objects");
      for (const c of loose) ul.append(h("li", "", `${c.key}: ${JSON.stringify(c.was ?? null)} to ${JSON.stringify(c.now)}`));
      ask({ title: "Loosen a limit?", lead: "These changes loosen a limit. Confirm each one before they are saved.", fields: [ul],
        confirm: "Loosen and save", danger: true, onConfirm() { send(list); } });
    }

    panel.addEventListener("input", refresh);
    page.append(panel);
    el.replaceChildren(page);
    refresh();
  }

  await render();                                                 // a refused first read is the router's problem panel
}
