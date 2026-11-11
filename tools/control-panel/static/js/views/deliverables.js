/* Deliverables: published project files under the workspace. */
import { api } from "../api.js";
import { h, ic, fmtBytes, ago, fmtDate } from "../util.js";
import { pageHead, load, empty, copy } from "../kit.js";

export function mount(root) {
  const host = h("div");
  root.append(h("div", { class: "view enter-stagger" },
    pageHead("Build", "Deliverables", "Published results per project: reports, notebooks, figures and datasets that a run committed to the workspace."), host));

  function render(d) {
    const projects = d.projects || [];
    const head = h("p", { class: "faint-s" }, "Root on the host: ", h("code", { text: d.root_host || "unknown" }), " ",
      d.root_host ? h("button", { type: "button", class: "ib", "aria-label": "Copy deliverables root", "data-tip": "Copy path", onclick: () => copy(d.root_host, "Root path") }, ic("copy")) : null);
    if (!projects.length) {
      return h("div", null, head, empty("files", "No deliverables yet", "Deliverables appear here when a finished task is published (T1 tasks from M4, T2 analyses from M5). Until then the folder stays empty by design.",
        d.note ? h("p", { class: "faint-s", text: d.note }) : null));
    }
    return h("div", null, head, projects.map((p) => h("article", { class: "dproj" },
      h("h3", null, h("span", { text: p.id }), h("span", { class: "faint-s", text: `${p.files.length} file${p.files.length === 1 ? "" : "s"}` })),
      p.files.length ? p.files.map((f) => h("div", { class: "dfile" }, h("span", { text: f.path }), h("span", { text: fmtBytes(f.size) }), h("span", { title: fmtDate(f.modified), text: ago(f.modified) })))
        : h("div", { class: "dfile" }, h("span", { class: "faint", text: "No files in this project yet." })))),
      d.note ? h("p", { class: "faint-s", text: d.note }) : null);
  }

  load(host, () => api.get("/api/deliverables"), render, { skeletonCount: 3 });
  return () => {};
}
