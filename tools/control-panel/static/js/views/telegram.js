/* Telegram bot: container state and connection facts, environment variable NAMES, every command (live or planned), then the grouped
   settings of the bot, intake and tiers, question cards, and gates. Values appear only where the repo states them, each with its source. */
import { api } from "../api.js";
import { status, staged } from "../store.js";
import { h, ic, ago } from "../util.js";
import { pageHead, load, stateEl, stateChip, copy, empty } from "../kit.js";
import { configPanel } from "../cfg.js";
import { valueNode } from "../setting.js";

const AREAS = ["telegram", "intake", "questions", "gates"];

function statusBlock(d) {
  const byKey = new Map(d.settings.map((s) => [s.key, s]));
  const val = (k, fallback) => { const s = byKey.get(k); return s ? valueNode(s, s.current_value) : h("span", { class: "val-none", text: fallback }); };
  const envName = (re) => { const e = d.env_names.find((x) => re.test(x.name)); return e ? h("code", { text: e.name }) : h("span", { class: "val-none", text: "not reported" }); };
  const box = h("div");
  const dl = h("dl", { class: "k-rows wide-dl" });
  const stagedN = h("dd");
  function paint() {
    const svc = status.data && status.data.services.find((s) => s.id === "dsagents-gateway-1");
    const c = d.bot_container || {};
    const view = svc || c;
    const keys = [...byKey.keys()].filter((k) => k.startsWith("telegram.") || k.startsWith("intake.") || k.startsWith("questions.") || k.startsWith("gates."));
    const n = keys.filter((k) => staged.map.has(k)).length;
    stagedN.replaceChildren(n ? h("a", { href: "#/staged", text: `${n} staged for this bot` }) : h("span", { class: "val-none", text: "none staged" }));
    dl.replaceChildren(
      h("dt", { text: "Gateway container" }), h("dd", null, view && view.state ? stateEl(view) : h("span", { class: "val-none", text: "state unknown" }), " ",
        view && view.since ? h("small", { class: "faint-s", text: `since ${ago(view.since)}` }) : (view && view.detail ? h("small", { class: "faint-s", text: view.detail }) : null)),
      h("dt", { text: "Update delivery" }), h("dd", null, val("telegram.mode", "not stated")),
      h("dt", { text: "Access" }), h("dd", null, val("telegram.access_mode", "not stated")),
      h("dt", { text: "Private chats only" }), h("dd", null, val("telegram.private_only", "not stated")),
      h("dt", { text: "Token variable" }), h("dd", null, envName(/BOT_TOKEN/), " ", h("small", { class: "faint-s", text: "name only" })),
      h("dt", { text: "Allowed user variable" }), h("dd", null, envName(/ALLOWED_USER/), " ", h("small", { class: "faint-s", text: "name only" })),
      h("dt", { text: "Staged changes" }), stagedN);
  }
  paint();
  box.append(dl, d.note ? h("p", { class: "faint-s", text: d.note }) : null,
    h("div", { class: "btn-row" }, h("a", { class: "btn btn-s", href: "#/logs?c=dsagents-gateway-1" }, ic("terminal"), "Open the bot's logs"), h("a", { class: "btn btn-s", href: "#/services" }, ic("server"), "Restart from Services")));
  return { node: box, repaint: paint };
}

function envBlock(d) {
  const rows = d.env_names.map((e) => ({
    e, el: h("div", { class: "cmdrow envrow" },
      h("span", { class: "cmd-n" }, h("code", { text: e.name }), h("button", { type: "button", class: "ib", "aria-label": `Copy name ${e.name}`, "data-tip": "Copy name", onclick: () => copy(e.name, "Variable name") }, ic("copy"))),
      h("span", { class: "cmd-d", text: `Used by ${e.used_by}` }),
      h("span", { class: "cmd-t" }, h("span", { class: "tag", "data-kind": e.secret ? "trap" : "mech", text: e.secret ? "secret, name only" : "not secret" })),
      e.note ? h("span", { class: "cmd-h", text: e.note }) : null),
  }));
  const node = rows.length ? h("div", { class: "cmdlist" }, rows.map((r) => r.el)) : empty("key-round", "No Telegram variable names reported", "The backend returned an empty env_names list.");
  return { node, total: rows.length, filter: (q, st) => { if (st !== "all") { rows.forEach((r) => { r.el.hidden = true; }); return 0; } let n = 0; for (const r of rows) { const ok = !q || `${r.e.name} ${r.e.used_by} ${r.e.note || ""}`.toLowerCase().includes(q); r.el.hidden = !ok; if (ok) n++; } return rows.length ? n : 1; } };
}

function commandsBlock(d) {
  const menu = (d.settings.find((s) => s.key === "telegram.bot_commands_menu") || {}).current_value;
  const rows = d.commands.map((c) => ({
    c, el: h("div", { class: "cmdrow", "data-st": c.state },
      h("span", { class: "cmd-n" }, h("code", { text: c.command })),
      h("span", { class: "cmd-d", text: c.description }),
      h("span", { class: "cmd-t" }, stateChip(c.state), c.tier && c.tier !== "none" ? h("span", { class: "tag ms", text: `tier ${c.tier}` }) : null, c.milestone ? h("span", { class: "tag ms", text: c.milestone }) : null),
      h("span", { class: "cmd-h", text: c.handler || "no handler yet" })),
  }));
  const strip = Array.isArray(menu) ? h("p", { class: "cmd-menu" }, h("span", { class: "label", text: "In the Telegram menu" }), menu.map((m) => h("code", { text: `/${m}` }))) : null;
  const list = h("div", { class: "cmdlist" }, h("div", { class: "cmdrow cmdhead", "aria-hidden": "true" }, h("span", { text: "Command" }), h("span", { text: "What it does" }), h("span", { text: "State" }), h("span", { text: "Handler" })), rows.map((r) => r.el));
  return { node: h("div", null, strip, list), total: rows.length, filter: (q, st) => {
    let n = 0;
    for (const r of rows) { const ok = (st === "all" || st === r.c.state) && (!q || `${r.c.command} ${r.c.description} ${r.c.handler} ${r.c.tier}`.toLowerCase().includes(q)); r.el.hidden = !ok; if (ok) n++; }
    return n;
  } };
}

export function mount(root, ctx) {
  const host = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Configure", "Telegram bot", "Everything about the bot, in groups: connection, commands, intake and tiers, question cards, gates, message formatting, notifications, rate limits, files and the Mini App. A value shows only where the repo states it, with its source; the rest can be staged or is planned."),
    host));

  let panel = null, off = null;
  function render(d) {
    const sb = statusBlock(d);
    off = status.subscribe(sb.repaint);
    const offS = staged.subscribe(sb.repaint);
    const prevOff = off;
    off = () => { prevOff(); offS(); };
    const cmds = commandsBlock(d), env = envBlock(d);
    panel = configPanel({
      settings: d.settings, areas: AREAS, params: ctx.params, label: "settings",
      extras: [
        { id: "status", kicker: "Bot", title: "Status and connection", why: "Live state of the gateway container and the connection facts the repo states. Token and allowed-user values are never shown.", node: sb.node },
        { id: "commands", kicker: "Bot", title: "Commands", why: "Every command the bot knows: live ones answer today, planned ones wait for their milestone.", node: cmds.node, filter: cmds.filter },
        { id: "env", kicker: "Bot", title: "Environment variable names", why: "Which variables the bot reads. The value of each stays in .env; this panel never reads it.", node: env.node, filter: env.filter },
      ],
    });
    return panel.node;
  }

  load(host, () => api.get("/api/telegram"), render, { skeletonCount: 4 });
  return () => { if (off) off(); if (panel) panel.destroy(); };
}
