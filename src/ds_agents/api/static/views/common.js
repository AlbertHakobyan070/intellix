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
