/* Paths: every folder, volume, file and URL the stack uses, with copy buttons. Cloud entries are planned. */
import { api } from "../api.js";
import { h, ic } from "../util.js";
import { pageHead, sec, load, msTag, copy, empty } from "../kit.js";
import { configPanel } from "../cfg.js";
import { settingsDoc } from "../store.js";

const EXISTS = { true: ["good", "exists"], false: ["critical", "missing"], null: ["idle", "not checkable"] };

function pline(label, path, what) {
  if (!path) return null;
  return h("div", { class: "pline" }, h("i", { text: label }), h("code", { text: path }),
    h("button", { type: "button", class: "ib", "aria-label": `Copy ${what} path`, "data-tip": "Copy path", onclick: () => copy(path, what) }, ic("copy")));
}

export function mount(root, ctx) {
  const host = h("div");
  const cfgHost = h("div");
  let panel = null;
  let data = null, list = null, q = "";
  const search = h("input", { type: "search", class: "input", placeholder: "Filter paths", "aria-label": "Filter paths" });
  search.addEventListener("input", () => { q = search.value.trim().toLowerCase(); paint(); });
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Configure", "Paths and storage", "Host and container views of every location. Database rows store art:// URIs, never these paths; Docker volumes have no host path."),
    sec("Locations", "Every folder, volume, file and URL", null, h("div", { class: "filters" }, search), host),
    sec("Settings", "Storage and observability settings", "Paths, volumes, Postgres, backups, logging, heartbeats and tracing, each with its source.", cfgHost)));

  function row(it) {
    const [es, el] = EXISTS[String(it.exists)] || EXISTS.null;
    return h("div", { class: "prow", "data-status": it.status },
      h("div", { class: "prow-name" }, h("b", { text: it.name }), h("div", { class: "prow-meta" }, h("span", { class: "tag", text: it.kind }))),
      h("div", { class: "prow-paths" },
        pline("host", it.host_path, `${it.name} host`), pline("box", it.container_path, `${it.name} container`),
        !it.host_path && !it.container_path ? h("span", { class: "faint-s", text: it.kind === "volume" ? "Docker named volume: no host path" : "no path yet" }) : null),
      h("div", { class: "prow-meta" },
        it.status === "planned" ? h("span", { class: "tag st-partial", text: "planned" }) : h("span", { class: "tag st-live", text: "active" }),
        it.milestone ? msTag(it.milestone) : null,
        it.status === "planned" ? null : h("span", { class: "status", "data-s": es, text: el })),
      it.note ? h("p", { class: "prow-note", text: it.note }) : null);
  }

  function paint() {
    if (!data) return;
    const out = [];
    for (const g of data.groups) {
      const items = g.items.filter((i) => !q || `${i.name} ${i.host_path || ""} ${i.container_path || ""} ${i.kind} ${i.note || ""}`.toLowerCase().includes(q));
      if (!items.length) continue;
      out.push(h("div", { class: "group-title" }, h("b", { text: g.group }), `${items.length}`), h("div", { class: "plist" }, items.map(row)));
    }
    list.replaceChildren(...(out.length ? out : [empty("search", "No path matches", "Clear the filter to see every location.")]));
  }

  load(host, () => api.get("/api/paths"), (d) => { data = d; list = h("div"); queueMicrotask(paint); return h("div", null, h("p", { class: "faint-s" }, "Home on the host: ", h("code", { text: d.home_host || "unknown" }), " ", d.home_host ? h("button", { type: "button", class: "ib", "aria-label": "Copy home path", onclick: () => copy(d.home_host, "Home path") }, ic("copy")) : null), list); });
  load(cfgHost, () => settingsDoc(), (d) => { panel = configPanel({ settings: d.settings, areas: ["storage", "observability"], params: ctx.params }); return panel.node; }, { skeletonCount: 3 });
  return () => { if (panel) panel.destroy(); };
}
