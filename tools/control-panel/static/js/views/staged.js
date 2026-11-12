/* Staged changes: desired setting values recorded by this panel, with from/to, note and time. Never applied to the system.
   Export as JSON or Markdown to carry them to the place that really changes the setting. */
import { ApiError } from "../api.js";
import { staged, settingsDoc } from "../store.js";
import { h, ic, toast, countUp, agoMs, toMs, fmtDateMs } from "../util.js";
import { pageHead, sec, problem, skeleton, empty, btn, confirmDialog, copy } from "../kit.js";
import { valueNode } from "../setting.js";
import { AREA_SCREEN, CHANGED_BY } from "../screens.js";

const errText = (e) => (e instanceof ApiError ? `${e.message} (${e.code})` : String((e && e.message) || e));
const j = (v) => JSON.stringify(v === undefined ? null : v);

export function toJson(list, inv) {
  return JSON.stringify({
    kind: "dsa-panel-staged-changes", applied: false, exported_at: new Date().toISOString(),
    changes: list.map((c) => ({ key: c.key, label: (inv.get(c.key) || {}).label || null, from: c.from === undefined ? null : c.from, to: c.to, note: c.note || null, staged_at: c.at })),
  }, null, 2);
}

export function toMarkdown(list, inv) {
  const esc = (t) => String(t).replace(/\|/g, "\\|").replace(/\n/g, " ");
  const rows = list.map((c) => {
    const s = inv.get(c.key);
    return `| \`${c.key}\` | ${esc(s ? s.label : "unknown setting")} | \`${esc(j(c.from))}\` | \`${esc(j(c.to))}\` | ${esc(c.note || "")} | ${esc(s ? CHANGED_BY[s.where_changed] || s.where_changed : "")} |`;
  });
  return [`# Desired setting changes (${list.length})`, "", "Recorded by the DS Agents operator panel. Nothing here has been applied.", "",
    "| Key | Setting | From | To | Note | Change it by |", "| --- | --- | --- | --- | --- | --- |", ...rows, ""].join("\n");
}

export function mount(root) {
  let inv = new Map(), invErr = null, first = true;
  const kpis = h("div", { class: "kpis" });
  const body = h("div");
  const actions = h("div", { class: "btn-row" });

  const view = h("div", { class: "view enter-stagger" },
    pageHead("Panel", "Staged changes", "A desired value recorded here is a note to the future. The panel never applies it: the real setting changes by the route named in each row (code, .env, compose, the engines file) once such a route exists.", actions),
    sec("Summary", "What is waiting", null, kpis),
    sec("Diff", "From and to", "Newest first. From is the value the repo stated when you staged the change.", body));
  root.append(view);

  const list = () => [...staged.map.values()].sort((a, b) => toMs(b.at) - toMs(a.at));

  function paintActions() {
    const l = list();
    actions.replaceChildren(
      btn("Copy as JSON", { cls: "btn btn-a", icon: "braces", disabled: !l.length, onclick: () => copy(toJson(l, inv), "Staged changes as JSON") }),
      btn("Copy as Markdown", { icon: "clipboard-check", disabled: !l.length, onclick: () => copy(toMarkdown(l, inv), "Staged changes as Markdown") }),
      btn("Clear all", { cls: "btn btn-danger", icon: "trash-2", disabled: !l.length, onclick: clearAll }));
  }

  async function clearAll() {
    const n = staged.count;
    const r = await confirmDialog({ kicker: "Clear staged changes", title: `Discard all ${n} staged change${n === 1 ? "" : "s"}?`, danger: true, confirmLabel: "Discard all",
      body: h("p", { text: "Only the panel's list is emptied. No real setting changes, because none was ever applied. Copy the export first if you want to keep them." }) });
    if (!r.ok) return;
    try { await staged.clear(); toast("Staged list cleared.", { kind: "cost" }); } catch (e) { toast(errText(e), { title: "Could not clear", kind: "trap", timeout: 8000 }); }
  }

  async function undo(c) {
    try {
      await staged.remove(c.key);
      toast(`Removed ${c.key} from the staged list.`, { kind: "info", action: { label: "Restore", run: () => staged.put(c.key, c.to, c.note || undefined).catch((e) => toast(errText(e), { title: "Restore failed", kind: "trap" })) } });
    } catch (e) { toast(errText(e), { title: "Could not undo", kind: "trap", timeout: 8000 }); }
  }

  function row(c) {
    const s = inv.get(c.key);
    const fake = s || { type: "text", state: "stageable", key: c.key };
    return h("div", { class: "strow", "data-unknown": s ? null : "1" },
      h("div", { class: "st-set" }, h("b", { text: s ? s.label : "Unknown setting" }), h("code", { text: c.key }),
        s ? h("small", { class: "faint-s", text: `Change by: ${CHANGED_BY[s.where_changed] || s.where_changed}` }) : h("small", { class: "faint-s", text: "Not in the inventory any more. Remove it or export it as is." })),
      h("div", { class: "st-from" }, h("span", { class: "label", text: "From" }), h("div", { class: "sr-valbox" }, valueNode(fake, c.from))),
      h("div", { class: "st-to" }, h("span", { class: "label", text: "To" }), h("div", { class: "sr-valbox" }, valueNode(fake, c.to))),
      h("div", { class: "st-note" }, h("span", { class: "label", text: "Note" }), h("span", { class: c.note ? "" : "val-none", text: c.note || "no note" }),
        h("small", { class: "faint-s mono", title: fmtDateMs(toMs(c.at)), text: agoMs(toMs(c.at)) })),
      h("div", { class: "btn-row st-act" },
        s ? h("a", { class: "btn btn-s", href: `#/${AREA_SCREEN[s.area] || "settings"}?s=${encodeURIComponent(c.key)}` }, ic("arrow-right"), "Open") : null,
        h("button", { type: "button", class: "btn btn-s btn-ghost", "data-fk": `undo:${c.key}`, onclick: () => undo(c) }, ic("rotate-ccw"), "Undo")));
  }

  function paint() {
    const l = list();
    paintActions();
    const n = h("span");
    kpis.replaceChildren(
      h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: "Staged" }), h("span", { class: "kpi-v" }, n), h("span", { class: "kpi-s", text: "desired values waiting" })),
      h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: "Applied by the panel" }), h("span", { class: "kpi-v", text: "0" }), h("span", { class: "kpi-s", text: "by design, in this version" })),
      h("div", { class: "kpi" }, h("span", { class: "kpi-k", text: "Oldest" }), h("span", { class: "kpi-v mono", text: l.length ? agoMs(toMs(l[l.length - 1].at)) : "none" }), h("span", { class: "kpi-s", text: "since it was staged" })));
    if (first) countUp(n, l.length); else n.textContent = String(l.length);
    first = false;
    const out = [];
    if (invErr) out.push(problem(invErr, { kind: "warn", title: "The settings inventory is unavailable, so labels and sources are missing" }));
    if (staged.error) out.push(problem(staged.error, { title: "The staged list is unavailable", onRetry: () => staged.load() }));
    else if (!staged.loaded) out.push(skeleton(2));
    else if (!l.length) out.push(empty("git-compare", "Nothing is staged", "On any Configure screen, open a stageable setting and choose Stage a change. The change appears here with a from and to, ready to copy."));
    else out.push(h("div", { class: "stlist" }, l.map(row)));
    body.replaceChildren(...out);
    window.UI.init(body);
  }

  settingsDoc().then((d) => { inv = new Map(d.settings.map((s) => [s.key, s])); invErr = null; }).catch((e) => { invErr = e; }).finally(paint);
  paint();
  const off = staged.subscribe(paint);
  if (!staged.loaded) staged.load();
  return () => off();
}
