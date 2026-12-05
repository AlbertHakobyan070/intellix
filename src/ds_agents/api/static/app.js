// The console's shell (docs/contracts/M7.md sections 6.1, 6.3, 6.4, as Revision 12's section 30.3 amends them; ported from
// ARGUS static/app.js at 44f7076: the hash router with its stale-route guard and per-view cleanup, the loading skeleton
// and the theme bridge).
//
// The lab shell's top bar (section 30.3's 6.1 and 6.3; docs/CONSOLE_DESIGN.md section 5): the route's Library entry is
// marked and its name is the bar's title, in the breadcrumbs' place (none on Home); on the building (#/ and #/studio) the
// view switch shows, its ?view= marked ("section" when there is none). The Library button opens the Library (a sheet
// below 980 px, a menu at 980 px or more); a link, a route, Esc or a tap outside it closes it. The stage's height
// (CONSOLE_DESIGN.md section 5.1) is app.css's, from the root's --viewport-h: Telegram.WebApp.viewportStableHeight,
// re-read on viewportChanged, or innerHeight without the SDK, re-read on resize.
//
// Boot, in this order (section 6.1):
//   1. The SDK, before anything changes `location` (it parses the hash at its load): unless the page's host is local,
//      append Telegram's script and await its load. A load that fails shows the problem panel with code "network" and
//      a retry. On the local page no request leaves for another origin, and every module does without the SDK (C3-4).
//   2. With the SDK: ready() and expand().
//   3. auth.signIn(), then normaliseLocation() (section 6.3), then GET /api/me, the appearance, the route.
//
// The router: section 6.3's table. A view module exports `mount(el, {params, query, signal}) -> cleanup | undefined`
// and is imported when its route is first opened; a module that is not there yet (its file answers 404) shows "This
// screen is not available yet". A module that is there and fails to load, or exports no mount, is an error: the
// problem panel with code "client", and the error in the browser's console. Each route takes the next sequence number: a view still loading when a newer route arrives paints into a box
// nobody sees, its signal is aborted and its cleanup runs at once. A new route scrolls to the top; a refresh keeps the
// place.
//
// The local page's stand-ins (R4-1): the browser's back button for BackButton, `prefers-color-scheme` for the client's
// colour scheme, the top bar's Settings link for SettingsButton (it also stays when the client has no SettingsButton),
// and common.js's page button for MainButton.
//
// Another module changes the appearance by dispatching `dsa:appearance` on window with the new Appearance as `detail`.
// <html> carries the applied appearance: data-theme, and data-studio-quality for the studio scene (studio/ui/session.js).
import { ApiError, api } from "./api.js";
import { onExpired, signIn } from "./auth.js";
import { clearMainButton, h, problemPanel, skeleton } from "./views/common.js";

const SDK = "https://telegram.org/js/telegram-web-app.js";    // the one script section 2.3's script-src admits
const LOCAL = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);     // the hostname keeps the brackets
const SDK_WAIT_MS = 15000;
const tg = () => window.Telegram?.WebApp;

// [pattern, views/<module>.js, the parameters' names, the Library's entry ("home": none)]
const ROUTES = [
  [/^\/$/, "home", [], "home"],
  [/^\/new$/, "new", [], "new"],
  [/^\/runs$/, "runs", [], "runs"],
  [/^\/run\/([^/]+)$/, "run", ["id"], "runs"],
  [/^\/run\/([^/]+)\/step\/([^/]+)$/, "step", ["id", "sid"], "runs"],
  [/^\/run\/([^/]+)\/gate\/([^/]+)$/, "gate", ["id", "gid"], "runs"],
  [/^\/artifact\/(.+)$/, "artifact", ["ref"], "runs"],
  [/^\/evidence\/(.+)$/, "evidence", ["ref"], "runs"],
  [/^\/projects$/, "projects", [], "projects"],
  [/^\/project\/([^/]+)$/, "projects", ["slug"], "projects"],
  [/^\/cookbooks$/, "cookbooks", [], "cookbooks"],
  [/^\/cookbook\/([^/]+)$/, "cookbooks", ["id"], "cookbooks"],
  [/^\/engines$/, "engines", [], "engines"],
  [/^\/ops$/, "ops", [], "ops"],
  [/^\/settings$/, "settings", [], "settings"],
  [/^\/studio$/, "home", [], "home"],
  [/^\/studio\/floor\/([^/]+)$/, "home", ["level"], "home"],
  [/^\/studio\/agent\/([^/]+)$/, "home", ["agent"], "home"],
  [/^\/recipes$/, "recipes", [], "recipes"],
  [/^\/recipes\/([^/]+)$/, "recipes", ["id"], "recipes"],
  [/^\/upload$/, "upload", [], "upload"],
];
const ALIAS = /^\/runs\/([^/]+)$/;                             // M2a's link (M7-D11): #/runs/:id is #/run/:id

const view = document.getElementById("view");
const title = document.getElementById("title");
const viewSwitch = document.getElementById("switch");
const library = document.getElementById("library");
const libraryButton = document.getElementById("library-button");
let ready = false;                 // signed in: routes may mount
let stopped = false;               // the session expired: the panel stays, nothing routes
let routeSeq = 0;                  // the latest route
let shown = null;                  // the hash last shown: the same one again is a refresh
let abort = null;                  // the mounted view's signal
let cleanup = null;                // the mounted view's cleanup

// ---- themes (section 6.4) ------------------------------------------------------------------------------------------
let appearance = { mode: "pinned", light: "lab-day", dark: "lab-night", pinned: "lab-night" };   // models.Appearance's defaults: dark (c35)
const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

function applyTheme() {
  const sdk = tg();
  const dark = sdk ? sdk.colorScheme === "dark" : systemDark.matches;
  const theme = appearance.mode === "pinned" && appearance.pinned ? appearance.pinned : dark ? appearance.dark : appearance.light;
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.dataset.studioQuality = appearance.studio_quality || "auto";     // the scene's quality (session.js)
  const ground = getComputedStyle(document.documentElement).getPropertyValue("--ground").trim();
  if (sdk?.isVersionAtLeast?.("6.9") && /^#[0-9a-f]{6}$/i.test(ground)) {
    sdk.setHeaderColor(ground);
    sdk.setBackgroundColor(ground);
  }
}
systemDark.addEventListener("change", applyTheme);
window.addEventListener("dsa:appearance", (e) => { appearance = e.detail; applyTheme(); });

// ---- the stage's height (CONSOLE_DESIGN.md section 5.1) ------------------------------------------------------------
// viewportStableHeight is the height of the last stable state, so reading it on every viewportChanged changes the stage
// only once the state is stable. A client that has not reported one yet (0) gets innerHeight, as the local page does.
function viewport() {
  const height = tg()?.viewportStableHeight || window.innerHeight;
  document.documentElement.style.setProperty("--viewport-h", `${height}px`);
}
window.addEventListener("resize", () => { if (!tg()) viewport(); });

// ---- the Library (section 30.3's 6.1) ------------------------------------------------------------------------------
function showLibrary(open, refocus = false) {
  library.hidden = !open;
  libraryButton.setAttribute("aria-expanded", String(open));
  if (open) library.querySelector("a").focus();
  else if (refocus) libraryButton.focus();
}
libraryButton.addEventListener("click", () => showLibrary(library.hidden));
library.addEventListener("click", (e) => { if (e.target.closest("a")) showLibrary(false); });
library.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  e.stopPropagation();                                           // Esc closes the Library; it is not a view's Esc
  showLibrary(false, true);
});
document.addEventListener("click", (e) => {
  if (!library.hidden && !library.contains(e.target) && !libraryButton.contains(e.target)) showLibrary(false);
});

// ---- the SDK (section 6.1; C3-4) -----------------------------------------------------------------------------------
function loadSdk() {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    const fail = (why) => {
      clearTimeout(timer);
      script.remove();
      reject(new ApiError(0, "network", `Telegram's script ${why}, so the console cannot sign in`));
    };
    const timer = setTimeout(() => fail(`did not load within ${SDK_WAIT_MS / 1000} s`), SDK_WAIT_MS);
    script.addEventListener("error", () => fail("did not load"), { once: true });
    script.addEventListener("load", () => {
      if (!tg()) { fail("loaded but did not start"); return; }
      clearTimeout(timer);
      resolve();
    }, { once: true });
    script.src = SDK;
    document.head.append(script);
  });
}

// ---- deep links (section 6.3) --------------------------------------------------------------------------------------
function normaliseLocation() {
  let route = new URLSearchParams(location.search).get("r");
  if (route === null) {
    const hash = location.hash.replace(/^#/, "");
    const cut = hash.search(/[?&]tgWebApp/);
    route = hash.startsWith("tgWebApp") ? "/" : (cut < 0 ? hash : hash.slice(0, cut)) || "/";
  }
  history.replaceState(null, "", "/#" + route);
}

// ---- the session's end (sections 2.5 and 6.2; C4-2) ----------------------------------------------------------------
onExpired((message) => {
  stopped = true;
  leave();
  const box = h("div", "callout problem");                     // as views/common.js's problem panel; it is the page
  box.dataset.kind = "trap";
  box.dataset.panel = "expired";
  box.setAttribute("role", "alert");
  const head = h("h1", "", "Session");
  head.append(h("i", "", LOCAL ? "Session expired - run `dsa console open` again" : "Session expired - reopen from the menu button"));
  box.append(head, h("p", "", message || ""));
  view.replaceChildren(box);
  view.removeAttribute("aria-busy");
  document.getElementById("who").textContent = "not signed in";
});

// ---- the router ----------------------------------------------------------------------------------------------------
function leave() {
  if (abort) abort.abort();
  abort = null;
  if (cleanup) cleanup();
  cleanup = null;
  clearMainButton();
  showLibrary(false);
}

const goBack = () => { if (history.length > 1) history.back(); else location.hash = "#/"; };

function backButton(visible) {
  const sdk = tg();
  if (!sdk?.BackButton || !sdk.isVersionAtLeast?.("6.1")) return;           // the browser's own back button
  sdk.BackButton.offClick(goBack);
  if (visible) { sdk.BackButton.onClick(goBack); sdk.BackButton.show(); } else sdk.BackButton.hide();
}

function settingsButton() {
  const sdk = tg();
  if (!sdk?.SettingsButton || !sdk.isVersionAtLeast?.("7.0")) return;       // the top bar's link stays
  sdk.SettingsButton.onClick(() => { location.hash = "#/settings"; });
  sdk.SettingsButton.show();
  document.getElementById("settings-link").hidden = true;
}

function mark(nav, path, query) {
  let label = "";
  for (const a of document.querySelectorAll("[data-route]")) {
    const on = a.dataset.route === nav;
    a.classList.toggle("on", on);
    if (on) { a.setAttribute("aria-current", "page"); label = a.textContent.trim(); } else a.removeAttribute("aria-current");
  }
  title.textContent = label;                                     // "home" has no entry: the wordmark stands alone
  const building = path === "/" || path === "/studio";
  const mode = query.get("view") || "section";
  viewSwitch.hidden = !building;
  for (const a of viewSwitch.querySelectorAll("[data-mode]")) {
    if (building && a.dataset.mode === mode) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
}

function parse() {
  const raw = location.hash.replace(/^#/, "") || "/";
  const q = raw.indexOf("?");
  return { path: q < 0 ? raw : raw.slice(0, q), search: q < 0 ? "" : raw.slice(q) };
}

function match(path) {
  for (const [pattern, name, names, nav] of ROUTES) {
    const found = pattern.exec(path);
    if (!found) continue;
    try {
      return { name, nav, params: Object.fromEntries(names.map((key, i) => [key, decodeURIComponent(found[i + 1])])) };
    } catch {
      return null;                                               // a malformed escape: no such screen
    }
  }
  return null;
}

async function route() {
  if (!ready || stopped) return;
  const seq = ++routeSeq;
  const current = () => seq === routeSeq && !stopped;
  leave();
  let { path, search } = parse();
  const alias = ALIAS.exec(path);
  if (alias) {
    path = `/run/${alias[1]}`;
    history.replaceState(null, "", "/#" + path + search);
  }
  if (location.hash !== shown) { window.scrollTo(0, 0); shown = location.hash; }
  const hit = match(path);
  const query = new URLSearchParams(search);
  mark(hit ? hit.nav : null, path, query);
  backButton(path !== "/");
  // Each route paints its own box: a view that answers after a newer route paints a detached box.
  const box = h("div");
  view.replaceChildren(box);
  if (!hit) {
    view.removeAttribute("aria-busy");
    problemPanel(box, new ApiError(0, "not_found", `The console has no screen at ${path}`));
    return;
  }
  skeleton(box, "page");
  view.setAttribute("aria-busy", "true");
  const mine = new AbortController();
  abort = mine;
  let mod;
  try {
    mod = await import(`./views/${hit.name}.js`);
    if (typeof mod.mount !== "function") throw new TypeError(`views/${hit.name}.js exports no mount`);
  } catch (e) {
    if (!current()) return;
    // Is the file there? Only a module no package has added yet (section 6.3) is "not available yet": an explicit
    // state, never a blank page. One that is there and does not load is an error, shown and thrown.
    const file = `/static/views/${hit.name}.js`;
    const head = new AbortController();                          // its own limit, and the route's abort ends it too
    const stop = () => head.abort();
    const timer = setTimeout(stop, 15000);
    mine.signal.addEventListener("abort", stop);
    const status = await fetch(file, { method: "HEAD", signal: head.signal }).then((r) => r.status, () => 0)
      .finally(() => { clearTimeout(timer); mine.signal.removeEventListener("abort", stop); });
    if (!current()) return;
    view.removeAttribute("aria-busy");
    if (status === 404) {
      problemPanel(box, new ApiError(0, "unavailable", "This screen is not available yet"), { retry: route });
      return;
    }
    if (status !== 200) {                                        // not reached (0), or answered with something else
      const said = status === 0 ? "" : ` (${status})`;
      problemPanel(box, new ApiError(0, "network", `GET ${file} did not reach the console's server${said}`), { retry: route });
      return;
    }
    problemPanel(box, new ApiError(0, "client", `views/${hit.name}.js failed to load: ${e.message}`), { retry: route });
    throw e;                                                     // and in the browser's console, with its stack
  }
  if (!current()) return;
  try {
    const done = (await mod.mount(box, { params: hit.params, query, signal: mine.signal })) || null;
    if (!current()) { if (done) done(); return; }
    cleanup = done;
  } catch (e) {
    if (!current()) return;                                      // a newer route, or the expired panel, shows instead
    view.removeAttribute("aria-busy");
    if (e instanceof ApiError) { problemPanel(box, e, { retry: route }); return; }
    problemPanel(box, new ApiError(0, "client", `views/${hit.name}.js failed: ${e.message}`), { retry: route });
    throw e;                                                     // and in the browser's console, with its stack
  }
  view.removeAttribute("aria-busy");
  window.UI.init(box);                                           // the kit's components in the view's markup
}

// ---- boot (section 6.1) --------------------------------------------------------------------------------------------
let sdkStarted = false;

async function boot() {
  skeleton(view, "page");
  view.setAttribute("aria-busy", "true");
  let me;
  try {
    if (!LOCAL && !tg()) await loadSdk();                        // first: nothing has touched `location` yet
    const sdk = tg();
    if (sdk && !sdkStarted) {
      sdkStarted = true;
      sdk.ready?.();
      sdk.expand?.();
      sdk.onEvent?.("themeChanged", applyTheme);
      sdk.onEvent?.("viewportChanged", viewport);
    }
    applyTheme();
    viewport();
    await signIn();
    normaliseLocation();
    me = await api("GET", "/api/me");
  } catch (e) {
    if (stopped) return;                                         // the expired panel shows
    view.removeAttribute("aria-busy");
    document.getElementById("who").textContent = "not signed in";
    if (e instanceof ApiError && e.code === "missing_field" && LOCAL && !tg()) {
      // No fragment and nothing stored (a bookmark, a new tab): only the command's link signs in here (section 2.8).
      problemPanel(view, e, { title: "Run `dsa console open` on this PC to open the console" });
      return;
    }
    if (e instanceof ApiError) { problemPanel(view, e, { retry: boot }); return; }
    problemPanel(view, new ApiError(0, "client", `The console could not start: ${e.message}`), { retry: boot });
    throw e;
  }
  appearance = me.appearance;
  applyTheme();
  document.getElementById("who").textContent = `Intellix ${me.version}${me.local ? ", local session" : ""}`;
  settingsButton();
  ready = true;
  await route();
}

window.addEventListener("hashchange", () => route());
document.getElementById("refresh").addEventListener("click", () => (ready ? route() : undefined));
boot();
