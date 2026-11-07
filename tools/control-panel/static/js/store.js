/* store.js: UI preferences (saved in this browser), the status poller, and one-shot cached loads.
   Polling is the v0.1 live mechanism (no SSE). A failed poll keeps the last good data and exposes the error. */
import { api, ApiError } from "./api.js";

const KEY = "dsa-panel-ui";
const REFRESH_CHOICES = [2, 5, 10, 30, 60];

const FONT_CHOICES = ["sm", "md", "lg"];

export const prefs = {
  motion: true,
  density: "comfortable",
  refresh_s: 5,
  font: "md",
  load() {
    try {
      const p = JSON.parse(localStorage.getItem(KEY) || "{}");
      if (typeof p.motion === "boolean") this.motion = p.motion;
      if (p.density === "compact" || p.density === "comfortable") this.density = p.density;
      if (REFRESH_CHOICES.includes(p.refresh_s)) this.refresh_s = p.refresh_s;
      if (FONT_CHOICES.includes(p.font)) this.font = p.font;
    } catch { /* unreadable saved prefs: keep defaults */ }
    this.apply();
  },
  apply() {
    document.documentElement.dataset.motion = this.motion ? "on" : "off";
    document.documentElement.dataset.density = this.density;
    document.documentElement.dataset.font = this.font;
  },
  set(patch) {
    if ("motion" in patch) this.motion = patch.motion === true || patch.motion === "on";
    if ("density" in patch && (patch.density === "compact" || patch.density === "comfortable")) this.density = patch.density;
    if ("refresh_s" in patch && REFRESH_CHOICES.includes(Number(patch.refresh_s))) this.refresh_s = Number(patch.refresh_s);
    if ("font" in patch && FONT_CHOICES.includes(patch.font)) this.font = patch.font;
    try { localStorage.setItem(KEY, JSON.stringify({ motion: this.motion, density: this.density, refresh_s: this.refresh_s, font: this.font })); } catch { /* not persisted */ }
    this.apply();
    status.reschedule();
  },
  REFRESH_CHOICES,
  FONT_CHOICES,
};

const fingerprint = (s) => `${s.state}|${s.health}|${s.detail}|${s.locked}|${(s.actions || []).join(",")}`;

export const status = {
  data: null,        // last good /api/status payload
  error: null,       // ApiError of the latest failed poll, or null
  lastOk: null,      // Date of the last good poll
  loading: true,
  listeners: new Set(),
  timer: null,
  inflight: null,
  subscribe(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); },
  emit(info) { this.listeners.forEach((f) => f(info)); },
  async refresh() {
    if (this.inflight) return this.inflight;
    this.inflight = (async () => {
      const first = this.data === null;
      let changed = new Set();
      try {
        const next = await api.get("/api/status");
        if (!next || !Array.isArray(next.services)) throw new ApiError({ status: 200, code: "bad_shape", message: "GET /api/status returned no services array." });
        if (this.data) {
          const prev = new Map(this.data.services.map((s) => [s.id, fingerprint(s)]));
          for (const s of next.services) if (prev.has(s.id) && prev.get(s.id) !== fingerprint(s)) changed.add(s.id);
        }
        this.data = next;
        this.error = null;
        this.lastOk = new Date();
      } catch (e) {
        this.error = e instanceof ApiError ? e : new ApiError({ status: 0, code: "client_error", message: String(e && e.message || e) });
      } finally {
        this.loading = false;
        this.inflight = null;
      }
      this.emit({ first, changed });
    })();
    return this.inflight;
  },
  start() {
    this.refresh();
    this.reschedule();
    document.addEventListener("visibilitychange", () => { if (!document.hidden) this.refresh(); });
  },
  reschedule() {
    clearInterval(this.timer);
    this.timer = setInterval(() => { if (!document.hidden) this.refresh(); }, prefs.refresh_s * 1000);
  },
  /* true when the last good data is older than three intervals (or never arrived) */
  stale() {
    return !this.lastOk || Date.now() - this.lastOk.getTime() > prefs.refresh_s * 3000 + 1500;
  },
};

/* One-shot cached GETs for slow-changing documents (registry). */
const cache = new Map();
export function cached(path) {
  if (!cache.has(path)) {
    const p = api.get(path);
    p.catch(() => cache.delete(path)); // a failure must not be cached; the caller still sees the rejection
    cache.set(path, p);
  }
  return cache.get(path);
}
export const dropCache = (path) => cache.delete(path);

/* Staged changes: desired setting values recorded by the panel and never applied to the system (v0.2).
   The server is the source of truth; every write is followed by a reload so the list always matches /api/staged. */
export const staged = {
  map: new Map(),      // key -> {key, from, to, note, at}
  loaded: false,
  error: null,
  listeners: new Set(),
  subscribe(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); },
  emit(info) { this.listeners.forEach((f) => f(info || {})); },
  get count() { return this.map.size; },
  async load() {
    try {
      const d = await api.get("/api/staged");
      if (!d || !Array.isArray(d.changes)) throw new ApiError({ status: 200, code: "bad_shape", message: "GET /api/staged returned no changes array." });
      this.map = new Map(d.changes.map((c) => [c.key, c]));
      this.error = null;
      this.loaded = true;
      this.emit({});
    } catch (e) {
      this.error = e instanceof ApiError ? e : new ApiError({ status: 0, code: "client_error", message: String((e && e.message) || e) });
      this.emit({ error: true });
    }
  },
  async put(key, to, note) {
    const body = { to };
    if (note) body.note = note;
    await api.put(`/api/staged/${encodeURIComponent(key)}`, body);
    await this.load();
    if (this.error) throw this.error;
    this.emit({ touched: [key], pulse: key });
  },
  async remove(key) {
    await api.del(`/api/staged/${encodeURIComponent(key)}`);
    await this.load();
    if (this.error) throw this.error;
    this.emit({ touched: [key], pulse: key });
  },
  async clear() {
    await api.del("/api/staged");
    await this.load();
    if (this.error) throw this.error;
  },
};

/* The settings inventory (GET /api/settings): static between panel restarts, so cached; a failure is never cached. */
export const settingsDoc = () => cached("/api/settings");
