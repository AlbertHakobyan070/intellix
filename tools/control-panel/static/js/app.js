/* app.js: hash router, global banners, live indicator, command palette entries, theme cross-fade. Vanilla ES modules. */
import { api } from "./api.js";
import { prefs, status } from "./store.js";
import { h, ic, clock, toast } from "./util.js";
import { problem } from "./kit.js";

const ROUTES = {
  overview: ["Overview", () => import("./views/overview.js")],
  services: ["Services", () => import("./views/services.js")],
  engines: ["Models & engines", () => import("./views/engines.js")],
  knowledge: ["Knowledge", () => import("./views/knowledge.js")],
  paths: ["Paths", () => import("./views/paths.js")],
  deliverables: ["Deliverables", () => import("./views/deliverables.js")],
  settings: ["Settings & toggles", () => import("./views/settings.js")],
  presets: ["Presets", () => import("./views/presets.js")],
  roadmap: ["Roadmap", () => import("./views/roadmap.js")],
};

const viewEl = document.getElementById("view");
const crumbs = document.getElementById("crumbs");
let cleanup = null;
let token = 0;
let firstRoute = true;
let meta = null;

function current() {
  const m = /^#\/([a-z]+)/.exec(location.hash);
  return m && ROUTES[m[1]] ? m[1] : "overview";
}

async function route() {
  const id = current();
  const [title, loader] = ROUTES[id];
  const mine = ++token;
  if (cleanup) { try { cleanup(); } catch (e) { console.error("view cleanup failed", e); } cleanup = null; }
  document.title = `${title} - DSA Operator Panel`;
  crumbs.replaceChildren(
    h("li", null, h("a", { href: "#/overview", text: "DSA" })),
    h("li", null, h("span", { text: "Operator" })),
    h("li", null, h("span", { "aria-current": "page", text: title })));
  document.querySelectorAll("#nav a").forEach((a) => {
    const on = a.dataset.route === id;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  viewEl.replaceChildren();
  try {
    const mod = await loader();
    if (mine !== token) return;
    cleanup = mod.mount(viewEl, { meta }) || null;
    window.UI.init(viewEl);
  } catch (e) {
    console.error(e);
    viewEl.replaceChildren(problem(e, { title: `The ${title} screen failed to load`, onRetry: route }));
  }
  if (!firstRoute) { viewEl.focus({ preventScroll: true }); window.scrollTo(0, 0); }
  firstRoute = false;
}

/* ---- topbar live indicator and global banners ---- */
const live = document.getElementById("live");
const banners = document.getElementById("banners");

function paintLive() {
  let data = "idle", text = "Connecting";
  if (status.error && !status.data) { data = "critical"; text = "Offline"; }
  else if (status.error) { data = "warning"; text = "Stale"; }
  else if (status.data) { data = "good"; text = "Live"; }
  live.replaceChildren(h("span", { class: "status", "data-s": data, text }),
    status.lastOk ? h("span", { class: "when", text: clock(status.lastOk) }) : null);
}

function paintBanners() {
  const out = [];
  if (status.error && !status.data) {
    out.push(problem(status.error, { title: "Cannot load service status", onRetry: () => status.refresh() }));
  } else if (status.error) {
    out.push(problem(status.error, { kind: "warn", title: `Showing status from ${clock(status.lastOk)}; the latest poll failed`, onRetry: () => status.refresh() }));
  } else if (status.data && meta && meta.docker_proxy === "down") {
    out.push(problem({ message: "The Docker socket proxy is down, so container states are unknown. HTTP services are still probed." }, { kind: "warn", title: "Docker proxy is down" }));
  }
  banners.replaceChildren(...out);
}

status.subscribe(() => { paintLive(); paintBanners(); });

/* ---- theme cross-fade (a class lives on <html> only while the change settles) ---- */
let fadeTimer = null;
new MutationObserver(() => {
  if (prefs.motion && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    document.documentElement.classList.add("theme-fade");
    clearTimeout(fadeTimer);
    fadeTimer = setTimeout(() => document.documentElement.classList.remove("theme-fade"), 450);
  }
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

/* ---- command palette ---- */
function registerCommands() {
  const go = (id) => ({ group: "Go to", title: ROUTES[id][0], icon: "arrow-right", run: () => { location.hash = `#/${id}`; } });
  window.UI.registerCommands([
    ...Object.keys(ROUTES).map(go),
    { group: "Actions", title: "Refresh status now", icon: "refresh-cw", run: () => status.refresh().then(() => toast("Status refreshed", { kind: "info" })) },
    { group: "Actions", title: prefs.motion ? "Turn motion off" : "Turn motion on", hint: "Motion", icon: "zap", run: () => { prefs.set({ motion: !prefs.motion }); toast(`Motion is ${prefs.motion ? "on" : "off"}`, { kind: "info" }); } },
    { group: "Actions", title: "Toggle compact density", hint: "Density", icon: "rows-3", run: () => prefs.set({ density: prefs.density === "compact" ? "comfortable" : "compact" }) },
  ]);
}

async function boot() {
  prefs.load();
  registerCommands();
  paintLive();
  status.start();
  addEventListener("hashchange", route);
  route();
  try {
    meta = await api.get("/api/meta");
    const meta_el = document.getElementById("rail-meta");
    meta_el.textContent = `v${meta.version} on port ${meta.port}${meta.build && meta.build.git_commit ? `, build ${String(meta.build.git_commit).slice(0, 7)}` : ""}. Docker proxy ${meta.docker_proxy}.`;
    paintBanners();
  } catch (e) {
    document.getElementById("rail-meta").textContent = "Backend metadata unavailable.";
  }
}

boot();
