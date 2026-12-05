// What every view shares (docs/contracts/M7.md sections 6.2, 6.1, 1.4; ported from ARGUS static/views/common.js at
// 44f7076: the problem panel, MainButton and the formats; ARGUS built its panels as HTML strings, these are built as
// nodes).
//
// The DOM rule (section 1.4): text from data reaches the page through `textContent` only, which h() does. HTML comes only
// from render.py, and enters through renderedHtml() alone; tests/api/test_static.py holds every app script to that.
//
//   h(tag, className, text): a new element.
//   problemPanel(el, apiError, {retry, title}): replaces el's content with the explicit panel: what failed, by its code
//     (section 2.6, or the client's "network": the Connection panel), the server's own message, and a "Try again"
//     button when `retry` is given. `title` replaces the code's own title (app.js's, for the local page's sign-in). Its
//     head is the page's h1 when `el` is the view or app.js's route box in it, else an h2 under the page's h1.
//   skeleton(el, kind): replaces el's content with a loading placeholder; kind is "page", "list" or "text".
//   setMainButton({text, onClick, enabled = true, signal}) / clearMainButton(): the screen's one primary action. A view
//     passes its mount `signal`: once that is aborted (the view was left) the call sets nothing, and a button it set
//     leaves when it aborts, so a view that finishes loading late never puts its action on another screen. With the SDK it
//     is the client's MainButton (setText, onClick, offClick, show, hide, enable, disable) and the page shows no button
//     of its own (CONSOLE_UX_BRIEF.md:104). Without `window.Telegram?.WebApp` (the local page, R4-1) it is one page
//     button, `#main-action`, that honours `enabled`. A second tap while onClick still runs is ignored.
//   setSecondaryButton({text, onClick, enabled = true, signal}) -> boolean / clearSecondaryButton(): the screen's one
//     alternative action, "where available" (CONSOLE_UX_BRIEF.md:39): with the SDK at Bot API 7.10 or later it is the
//     client's SecondaryButton, by setMainButton's rules (the signal, a second tap ignored), and the answer is true. Else
//     nothing is set and the answer is false: the view shows that action as a page button of its own.
//   toast(text, kind) -> element: a short notice in the kit's toast region; kind is the kit's "info", "cost", "trap", "why"
//     or "mech". It returns the notice, which leaves by itself after 4.6 s.
//   namedState(code, text) -> element: a named state in place of a panel (section 30.3's 6.5), its code in data-code.
//   laterPanel(el, load, start, signal) -> Promise<cleanup | null>: a panel of a module another package adds (section
//     30.3's 6.5): load() imports it; when that fails, el shows the named state "This panel is not available yet" and the
//     answer is null; else start(module) mounts it and its cleanup is the answer. A module that is there and fails to
//     start rejects: that is an error, not a missing panel.
//   fmtUsd(x), fmtDuration(s), fmtTime(iso): display formats; a missing value reads "n/a".
//   renderedHtml(el, html): puts HTML that render.py produced into el. Never call it with anything else.
//   routeHref(parts, query = null): the one way a view links or navigates to a route built from data (section 30.6):
//     "#/" + each part percent-encoded, joined by "/", plus "?" + URLSearchParams(query) when a query is given. The router
//     decodes each parameter back unchanged (app.js's match()), so a value holding "/", "#", "?" or ".." stays one value.
//     Use it only as setAttribute("href", routeHref(...)) or location.hash = routeHref(...).
//   artLink(ref, locator = "") -> <a>: a stored artifact's link with a readable label, its art:// path as the title.
//   control({name, label, type, min, max, choices, columns, value, model, columnsModel}, changed) -> {node, read, bad,
//     input}: section 32.3's one native control for a param, shared by gate.js (questions, plan Edit) and new.js
//     (pinned params); typed(text): GateActionIn's typed value of a text box. Each is described where it is defined.

export function h(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

// code -> [kicker, title]
const PROBLEMS = {
  network: ["Connection", "The console cannot reach its server"],
  expired: ["Session", "Session expired"],
  missing_field: ["Sign-in", "Open the console from the bot's menu button"],
  hash_mismatch: ["Sign-in", "This sign-in could not be verified"],
  wrong_user: ["Sign-in", "This console belongs to someone else"],
  policy: ["Data policy", "The data policy does not allow this"],
  bad_request: ["Request", "The server refused what the console sent"],
  not_found: ["Not found", "Nothing here"],
  conflict: ["Conflict", "This has changed or was already decided"],
  busy: ["Busy", "Too many at once"],
  budget: ["Budget", "The budget does not allow this"],
  unavailable: ["Unavailable", "Not available"],
  internal: ["Server", "The server hit an error"],
  client: ["Console", "The console's own code failed"],         // app.js's, for an error that is not the api's
};

export function problemPanel(el, apiError, { retry, title: given } = {}) {
  const code = apiError.code || "internal";
  const [kicker, own] = PROBLEMS[code] || ["Error", code];
  const title = given || own;
  const box = h("div", "callout problem");                     // a div: role=alert is not allowed on an aside
  box.dataset.kind = "trap";
  box.dataset.panel = "problem";
  box.dataset.code = code;
  box.setAttribute("role", "alert");
  // the page's h1 when the panel is the page (the view, or app.js's route box in it), else an h2 under the page's h1
  const head = h(el.id === "view" || el.parentElement?.id === "view" ? "h1" : "h2", "", kicker);
  head.append(h("i", "", title));
  box.append(head, h("p", "", apiError.message), h("p", "meta", apiError.status ? `${code}, HTTP ${apiError.status}` : code));
  if (retry) {
    const row = h("div", "btn-row");
    const again = h("button", "btn btn-s", "Try again");
    again.type = "button";
    again.addEventListener("click", () => retry());
    row.append(again);
    box.append(row);
  }
  el.replaceChildren(box);
  return box;
}

function skeletonRows(n) {
  const sec = h("section", "sec skel-sec");
  for (let i = 0; i < n; i += 1) {
    const row = h("div", "skel-row");
    row.append(h("span", "skel w80"), h("span", "skel w40"));
    sec.append(row);
  }
  return sec;
}

export function skeleton(el, kind) {
  if (kind === "text") {
    el.replaceChildren(h("span", "skel w80"), h("span", "skel w60"), h("span", "skel w40"));
  } else if (kind === "list") {
    el.replaceChildren(skeletonRows(5));
  } else if (kind === "page") {
    const head = h("div", "page-head");
    const lines = h("div", "skel-head");
    lines.append(h("span", "skel w40"), h("span", "skel h"), h("span", "skel w60"));
    head.append(lines);
    el.replaceChildren(head, skeletonRows(5));
  } else {
    throw new RangeError(`skeleton: no kind "${kind}"`);
  }
}

let main = null;                               // {run, button}: the action now shown

export function setMainButton({ text, onClick, enabled = true, signal }) {
  if (signal?.aborted) return;                 // the view was left: its action belongs to no screen
  clearMainButton();
  let busy = false;
  const run = async () => {
    if (busy) return;
    busy = true;
    try {
      await onClick();
    } finally {
      busy = false;
    }
  };
  const sdk = window.Telegram?.WebApp;
  if (sdk) {
    const mb = sdk.MainButton;
    mb.setText(text);
    mb.onClick(run);
    if (enabled) mb.enable(); else mb.disable();
    mb.show();
    main = { run, button: null };
  } else {
    const button = h("button", "btn btn-a main-action", text);
    button.type = "button";
    button.id = "main-action";
    button.disabled = !enabled;
    button.addEventListener("click", run);
    (document.getElementById("main") || document.body).append(button);
    main = { run, button };
  }
  const mine = main;
  signal?.addEventListener("abort", () => { if (main === mine) clearMainButton(); }, { once: true });
}

export function clearMainButton() {
  if (!main) return;
  const mb = window.Telegram?.WebApp?.MainButton;
  if (main.button) main.button.remove();
  else if (mb) { mb.offClick(main.run); mb.hide(); }
  main = null;
}

let second = null;                             // {run, button}: the SecondaryButton's action now shown

export function setSecondaryButton({ text, onClick, enabled = true, signal }) {
  const sdk = window.Telegram?.WebApp;
  if (signal?.aborted || !sdk?.SecondaryButton || !sdk.isVersionAtLeast?.("7.10")) return false;
  clearSecondaryButton();
  let busy = false;
  const run = async () => {
    if (busy) return;
    busy = true;
    try {
      await onClick();
    } finally {
      busy = false;
    }
  };
  const sb = sdk.SecondaryButton;
  sb.setText(text);
  sb.onClick(run);
  if (enabled) sb.enable(); else sb.disable();
  sb.show();
  const mine = { run, button: sb };
  second = mine;
  signal?.addEventListener("abort", () => { if (second === mine) clearSecondaryButton(); }, { once: true });
  return true;
}

export function clearSecondaryButton() {
  if (!second) return;
  second.button.offClick(second.run);
  second.button.hide();
  second = null;
}

export function toast(text, kind = "info") {
  let region = document.querySelector(".toasts");             // the kit's region, shared with its own toasts
  if (!region) {
    region = h("section", "toasts");
    region.setAttribute("aria-label", "Notifications");
    region.setAttribute("aria-live", "polite");
    document.body.append(region);
  }
  const box = h("div", "toast");
  box.dataset.kind = kind;
  box.setAttribute("role", kind === "trap" ? "alert" : "status");
  const body = h("div");
  body.append(h("p", "", text));
  const close = h("button", "toast-x", "×");
  close.type = "button";
  close.setAttribute("aria-label", "Dismiss notification");
  close.addEventListener("click", () => box.remove());
  box.append(body, close);
  region.append(box);
  setTimeout(() => box.remove(), 4600);
  return box;
}

export function namedState(code, text) {
  const box = h("p", "named-state", text);
  box.dataset.code = code;
  return box;
}

export async function laterPanel(el, load, start, signal) {
  let mod;
  try {
    mod = await load();
  } catch {
    if (!signal?.aborted) el.replaceChildren(namedState("unavailable", "This panel is not available yet"));
    return null;
  }
  if (signal?.aborted) return null;
  return (await start(mod)) || null;
}

const missing = (x) => x === null || x === undefined || x === "" || Number.isNaN(Number(x));

export function fmtUsd(x) {
  if (missing(x)) return "n/a";
  const v = Number(x);
  return v > 0 && v < 0.01 ? "<$0.01" : `$${v.toFixed(2)}`;
}

export function fmtDuration(s) {
  if (missing(s)) return "n/a";
  const t = Math.max(0, Math.round(Number(s)));
  const two = (n) => String(n).padStart(2, "0");
  if (t < 60) return `${t} s`;
  if (t < 3600) return `${Math.floor(t / 60)} min ${two(t % 60)} s`;
  return `${Math.floor(t / 3600)} h ${two(Math.floor((t % 3600) / 60))} min`;
}

export function fmtTime(iso) {
  if (!iso) return "n/a";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// The one place HTML enters the page: `html` is render.py's output, sanitised on the server (section 1.4).
export function renderedHtml(el, html) {
  el.innerHTML = html;
}

export function routeHref(parts, query = null) {
  const path = "#/" + parts.map((part) => encodeURIComponent(part)).join("/");
  return query === null ? path : `${path}?${new URLSearchParams(query)}`;
}

// A stored artifact's link as people read it (c35): "Notebook · analyst test step · cell 1" for
// art://{project}/{run}/{step}/{name} at locator "[1]", "Stored file 1a2b3c4d5e6f" for {project}/sha256/{hex}. The href
// is the artifact's route as before; the full art:// path (and the locator) is the title: the tooltip and the
// accessible description. A locator that is a number ("[1]", "cell-3", "/1") reads "cell N"; a JSON pointer its keys.
const words = (s) => s.replace(/[._]+/g, " ").trim();
export function artLink(ref, locator = "") {
  const parts = ref.replace(/^art:\/\//, "").split("/");
  const label = parts[1] === "sha256" ? [`Stored file ${(parts[2] ?? "").slice(0, 12)}`]
    : [words(parts.at(-1)).replace(/^./, (c) => c.toUpperCase()), ...(parts.length > 3 ? [`${words(parts[2])} step`] : [])];
  if (locator) {
    const n = /^\W*(?:cell\W*)?(\d+)\W*$/i.exec(locator);
    label.push(n ? `cell ${n[1]}` : locator.replace(/^\//, "").replaceAll("/", " › "));
  }
  const link = h("a", "", label.join(" · "));
  link.setAttribute("href", routeHref(["artifact", ...parts]));
  link.title = `art://${parts.join("/")}${locator ? ` at ${locator}` : ""}`;
  return link;
}

// ---- the form's one control (gate.js's questions and plan Edit, new.js's pinned params; section 32.3) ------------------

// GateActionIn's typed value (section 3.3; F2-4): JSON.parse of the trimmed text, kept unless it fails, is or holds a
// non-finite number, or is an integer outside +-(2^53-1), which is the text as typed. Nested integers are only checked for
// being finite: JSON.parse cannot tell 1e20 from 100000000000000000000. (ponytail: a bare top-level integer is the case the
// chat's parser decides.)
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

function range(min, max, int) {
  const words = min !== null && max !== null ? `From ${min} to ${max}` : min !== null ? `At least ${min}` : max !== null
    ? `At most ${max}` : "";
  return [words, int ? "a whole number" : ""].filter(Boolean).join(", ");
}

const LISTS = new Set(["column_list", "list[column_ref]"]);   // engine/questions.py's column types that take a list

// One native control: radios for `choices` ({value, label, source}), a select of `columns` (ColumnChoice; multiple unless
// column_ref; its options titled `<columnsModel>.columns[]`, in the order sent; an option whose value is not its label, a
// flagged column's alias under redacted, reads "<value> · <dtype> · <label>", so two hidden columns never read alike and
// what differs shows first on a phone: F4 of the owner's session, 2026-11-26), a number, date or text box (a column list
// typed by hand is names separated by commas). `value` is the initial value (undefined: none). The answer's read() is the
// value to send, or undefined while the control is empty or invalid; bad() is true while what is typed is invalid;
// `changed` runs on a change.
export function control({ name, label, type, min = null, max = null, choices = [], columns = null, value, model,
  columnsModel = "FieldView" }, changed) {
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
      const text = h("span", "", c.label);
      if (c.source) text.title = c.source;
      row.append(radio, text);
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
      const alias = c.value !== c.label;                                           // the alias first, the shared hint last
      const from = inputs > 1 ? ` (${c.input})` : "";
      const option = h("option", "", `${c.value}${from} · ${c.dtype}${alias ? ` · ${c.label}` : ""}`);
      option.value = c.value;
      option.title = `${columnsModel}.columns[]: ${alias ? "value, input, dtype, label" : "label, input, dtype"}`;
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
  const list = LISTS.has(type);
  input.type = number ? "number" : type === "date" ? "date" : "text";
  const raw = number || ["date", "string", "column_ref"].includes(type);        // sent as the control holds it, not typed()
  if (number) {
    input.step = type === "int" ? "1" : "any";
    input.inputMode = type === "int" ? "numeric" : "decimal";
    const safe = type === "int" ? Number.MAX_SAFE_INTEGER : null;  // an int past 2^53 would be rounded by Number(): refused
    if ((min ?? safe) !== null) input.min = String(min ?? -safe);
    if ((max ?? safe) !== null) input.max = String(max ?? safe);
  }
  if (value !== undefined) {
    input.value = list && Array.isArray(value) ? value.join(", ") : typeof value === "string" ? value : JSON.stringify(value);
  }
  input.addEventListener("input", () => {
    input.setAttribute("aria-invalid", String(!input.validity.valid));
    changed();
  });
  box.append(input);
  const hint = number ? range(min, max, type === "int") : list ? "Column names, separated by commas" : raw ? ""
    : "A number, true or false, or text";
  if (hint) {
    const line = h("span", "hint meta", hint);
    if (number) line.title = `${model}.min, max`;
    box.append(line);
  }
  const read = () => {
    const text = input.value.trim();
    if (!text || !input.validity.valid) return undefined;
    if (list) {
      const names = text.split(",").map((s) => s.trim()).filter(Boolean);
      return names.length ? names : undefined;
    }
    return number ? Number(text) : raw ? text : typed(text);
  };
  return { node: box, read, bad: () => !input.validity.valid, input };
}
