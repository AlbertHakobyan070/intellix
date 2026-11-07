/* app.js: hash router (#/screen?param=x), grouped rail with live badges, global banners, live indicator, write-token chip,
   command palette (screens, actions, and every inventory setting as a query-only scope), theme cross-fade. Vanilla ES modules. */
import { api, hasToken } from "./api.js";
import { prefs, status, staged, settingsDoc } from "./store.js";
import { h, ic, clock, toast } from "./util.js";
import { problem, needsAttention } from "./kit.js";
import { NAV, SCREEN_TITLE, AREA_SCREEN } from "./screens.js";

const V = (name) => () => import(`./views/${name}.js`);
const ROUTES = {
  overview: V("overview"), services: V("services"), logs: V("logs"), activity: V("activity"),
  telegram: V("telegram"), engines: V("engines"), knowledge: V("knowledge"), money: V("money"), privacy: V("privacy"), paths: V("paths"),
  deliverables: V("deliverables"), roadmap: V("roadmap"),
  staged: V("staged"), presets: V("presets"), settings: V("settings"), appearance: V("appearance"),
};
const SECTION_OF = Object.fromEntries(NAV.flatMap((n) => n.items.map(([id]) => [id, n.section])));

const viewEl = document.getElementById("view");
const crumbs = document.getElementById("crumbs");
let cleanup = null;
let token = 0;
let firstRoute = true;
let meta = null;

function parse() {
  const m = /^#\/([a-z]+)(?:\?(.*))?$/.exec(location.hash);
  const id = m && ROUTES[m[1]] ? m[1] : "overview";
  return { id, params: new URLSearchParams((m && m[2]) || "") };
}

/* ---- rail: sections, links, badges ---- */
const nav = document.getElementById("nav");
const badges = {};
(function buildRail() {
  for (const { section, items } of NAV) {
    nav.append(h("li", { role: "presentation" }, h("span", { class: "grp", text: section })));
    for (const [id, title, icon] of items) {
      const badge = h("b", { class: "nav-badge", hidden: true });
      badges[id] = badge;
      nav.append(h("li", null, h("a", { href: `#/${id}`, "data-route": id }, h("span", null, h("span", { class: "nav-t" }, ic(icon), title, badge)))));
    }
  }
})();

function setBadge(id, n, kind) {
  const b = badges[id];
  if (!b) return;
  const prev = b.textContent;
  b.hidden = !n;
  b.dataset.kind = kind;
  b.textContent = n ? String(n) : "";
  b.setAttribute("aria-label", `${n} ${kind === "warn" ? "need attention" : "staged"}`);
  if (n && prev !== String(n) && prev !== "" && prefs.motion) { b.classList.remove("bump"); void b.offsetWidth; b.classList.add("bump"); }
}

function paintBadges() {
  setBadge("services", status.data ? status.data.services.filter(needsAttention).length : 0, "warn");
  setBadge("staged", staged.count, "accent");
}

async function route() {
  const { id, params } = parse();
  const title = SCREEN_TITLE[id];
  const mine = ++token;
  if (cleanup) { try { cleanup(); } catch (e) { console.error("view cleanup failed", e); } cleanup = null; }
  document.title = `${title} - DSA Operator Panel`;
  crumbs.replaceChildren(
    h("li", null, h("a", { href: "#/overview", text: "DSA" })),
    h("li", null, h("span", { text: SECTION_OF[id] })),
    h("li", null, h("span", { "aria-current": "page", text: title })));
  document.querySelectorAll("#nav a").forEach((a) => {
    const on = a.dataset.route === id;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  viewEl.replaceChildren();
  try {
    const mod = await ROUTES[id]();
    if (mine !== token) return;
    cleanup = mod.mount(viewEl, { meta, params }) || null;
    window.UI.init(viewEl);
  } catch (e) {
    console.error(e);
    viewEl.replaceChildren(problem(e, { title: `The ${title} screen failed to load`, onRetry: route }));
  }
  if (!firstRoute) { viewEl.focus({ preventScroll: true }); if (!params.get("s")) window.scrollTo(0, 0); }
  firstRoute = false;
}

/* ---- topbar live indicator, write chip and global banners ---- */
const live = document.getElementById("live");
const writes = document.getElementById("writes");
const banners = document.getElementById("banners");

function paintLive() {
  let data = "idle", text = "Connecting";
  if (status.error && !status.data) { data = "critical"; text = "Offline"; }
  else if (status.error) { data = "warning"; text = "Stale"; }
  else if (status.data) { data = "good"; text = "Live"; }
  live.replaceChildren(h("span", { class: "status", "data-s": data, text }),
    status.lastOk ? h("span", { class: "when", text: clock(status.lastOk) }) : null);
}

function paintWrites() {
  const on = hasToken();
  writes.replaceChildren(h("span", { class: "wchip", "data-on": on ? "1" : "0", "data-tip": on ? "This window holds the write token: restarts, profile switches and staging are available." : "No write token in this window: read-only. Open the panel from the desktop shortcut to act." },
    ic(on ? "key-round" : "eye"), h("span", { class: "wt", text: on ? "Writes on" : "Read-only" })));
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

status.subscribe(() => { paintLive(); paintBanners(); paintBadges(); });
staged.subscribe(paintBadges);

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
  const go = ([id, title, icon]) => ({ group: "Go to", title, hint: SECTION_OF[id], icon, run: () => { location.hash = `#/${id}`; } });
  window.UI.registerCommands([
    ...NAV.flatMap((n) => n.items.map(go)),
    { group: "Actions", title: "Refresh status now", icon: "refresh-cw", run: () => status.refresh().then(() => toast("Status refreshed", { kind: "info" })) },
    { group: "Actions", title: prefs.motion ? "Turn motion off" : "Turn motion on", hint: "Motion", icon: "zap", run: () => { prefs.set({ motion: !prefs.motion }); toast(`Motion is ${prefs.motion ? "on" : "off"}`, { kind: "info" }); } },
    { group: "Actions", title: "Toggle compact density", hint: "Density", icon: "rows-3", run: () => prefs.set({ density: prefs.density === "compact" ? "comfortable" : "compact" }) },
  ]);
}

/* every inventory setting is reachable by name: Ctrl+K, type part of a label or key, Enter */
settingsDoc().then((d) => {
  window.UI.registerCommands(d.settings.map((s) => ({
    group: "Setting", scoped: true, title: s.label, hint: s.key, icon: "sliders-horizontal",
    run: () => { location.hash = `#/${AREA_SCREEN[s.area] || "settings"}?s=${encodeURIComponent(s.key)}`; },
  })));
}).catch((e) => console.error("settings inventory unavailable for the palette", e));

async function boot() {
  prefs.load();
  registerCommands();
  paintLive();
  paintWrites();
  paintBadges();
  status.start();
  staged.load();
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
