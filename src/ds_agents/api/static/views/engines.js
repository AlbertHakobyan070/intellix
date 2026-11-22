// Engines (docs/contracts/M7.md sections 3.2, M7-D25, 6.3 and M7-5c's acceptance; docs/MINIAPP_APP_FLOW.md F9).
//
// mount(el, {signal}) for #/engines: GET /api/engines (EnginesView), read-only: the control panel is the one writer of the
//   profiles (M7-D25; PUT /api/engines answers 503), and the screen says so at its top. It shows the active profile among
//   the profiles, each tier's engines in fallback order, each role's binding, and the server's warnings (judge diversity,
//   data-policy constraints) as named strips. No MainButton: nothing here is decided.
import { api } from "../api.js";
import { h, namedState } from "./common.js";

function table(caption, columns, rows) {
  const wrap = h("div", "tw");
  const t = h("table");
  t.append(h("caption", "", caption));
  const head = h("tr");
  for (const c of columns) head.append(h("th", "", c));
  const thead = h("thead");
  thead.append(head);
  const body = h("tbody");
  for (const cells of rows) {
    const tr = h("tr");
    cells.forEach((cell, i) => {
      const td = h("td", i === 0 ? "mono" : "");
      if (Array.isArray(cell)) {
        const ol = h("ol", "fallbacks");
        ol.append(...cell.map((engine) => h("li", "mono", engine)));
        td.append(ol);
      } else td.textContent = cell;
      tr.append(td);
    });
    body.append(tr);
  }
  t.append(thead, body);
  wrap.append(t);
  return wrap;
}

export async function mount(el, { signal }) {
  const view = await api("GET", "/api/engines", { signal });
  const page = h("div", "runs-page engines-page");
  const head = h("div", "page-head");
  head.append(h("h1", "", "Engines"));
  const why = h("p", "strip", "Read-only here: the control panel on the PC is the one place that changes engine profiles.");
  why.dataset.name = "read-only";
  page.append(head, why);
  for (const w of view.warnings) {
    const strip = h("p", "strip", w);
    strip.dataset.name = "warning";
    page.append(strip);
  }
  const profiles = h("p", "meta");
  profiles.append("Profile ");
  for (const p of view.profiles) {
    const chip = h("span", "chip", p === view.profile ? `${p} (active)` : p);
    if (p === view.profile) chip.setAttribute("aria-current", "true");
    profiles.append(chip, " ");
  }
  page.append(profiles);
  const tiers = Object.entries(view.tiers);
  const roles = Object.entries(view.roles);
  page.append(tiers.length ? table("Tiers: engines in fallback order", ["Tier", "Engines"], tiers)
    : namedState("empty", "No tiers are configured"));
  page.append(roles.length ? table("Roles and their bindings", ["Role", "Binding"], roles) : namedState("empty", "No roles are bound"));
  el.replaceChildren(page);
}
