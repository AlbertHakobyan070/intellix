// Evidence (docs/contracts/M7.md sections 3.2, 3.3, 4 and M7-5b's acceptance; docs/TRD.md "Research routing" for M6's
// EvidenceBundle and EvidenceItem; docs/CONSOLE_UX_BRIEF.md "Evidence item"; MINIAPP_APP_FLOW.md F6).
//
// mount(el, {params: {ref}, signal}) for #/evidence/<ref>, ref an artifact's ref (as #/artifact/<ref>):
// - GET /api/evidence/{ref} (EvidenceView). `bundle` null is a withheld bundle: the PC banner and no items.
// - The bundle: its sub-question, route and why, coverage and confidence, warnings (named strips), conflicts (an open one is
//   a trap callout: the rule, the items in conflict, the default the owner is offered; a resolved one names its winner and
//   how it was decided), and one card per item: its source kind and provenance, a credibility meter with the factors behind
//   the score, the verbatim quote (verified or not), the locator and the flags. Tap an item to open it: the full quote,
//   locator (a computed item's alias links to its artifact), time and content hash.
// - An item whose provenance is "generated" never shows (Noetrix `generated` text is never evidence); a strip counts them.
// - No MainButton: this screen decides nothing (MINIAPP_APP_FLOW.md section 5).
import { api } from "../api.js";
import { fmtTime, h, namedState, routeHref } from "./common.js";

const COVERAGE = { covered: "good", partial: "warning", gap: "critical" };
const CONFIDENCE = { high: "good", medium: "warning", low: "critical" };
const show = (v) => (v === null || v === undefined ? "n/a" : typeof v === "object" ? JSON.stringify(v) : String(v));

function badge(text, tone, title) {
  const b = h("span", "status status-badge", text);
  b.dataset.s = tone;
  if (title) b.title = title;
  return b;
}

function credibility(c) {
  const box = h("span", "run-meter cred");
  const bar = h("span", "bar");
  bar.dataset.tone = "accent";
  const fill = h("i");
  fill.style.setProperty("--p", `${Math.max(0, Math.min(1, c.score)) * 100}%`);
  bar.append(fill);
  const text = h("span", "num", c.score.toFixed(2));
  box.title = `Credibility = min(1, cap, base ${c.base} x freshness ${c.freshness} x corroboration ${c.corroboration} x verdict ${c.verdict})`
    + (c.cap === null ? "" : `, capped at ${c.cap}`);
  box.append(bar, text);
  return box;
}

function locator(item) {
  const dl = h("dl", "run-facts");
  for (const [key, value] of Object.entries(item.locator)) {
    const dd = h("dd");
    if (key === "alias" && typeof value === "string") {
      const link = h("a", "", value);
      const alias = value.replace(/^art:\/\//, "");
      link.setAttribute("href", routeHref(["artifact", ...alias.split("/")]));
      dd.append(link);
    } else dd.textContent = show(value);
    dl.append(h("dt", "", key.replaceAll("_", " ")), dd);
  }
  return dl;
}

function itemCard(item) {
  const card = h("details", "evidence-item");
  card.dataset.item = item.id;
  const summary = h("summary", "evidence-sum");
  const head = h("div", "evidence-head");
  head.append(badge(item.source_kind.replaceAll("_", " "), "idle", "EvidenceItem.source_kind"),
    badge(item.provenance, item.provenance === "model" ? "warning" : "good", "EvidenceItem.provenance"), credibility(item.credibility));
  for (const flag of item.flags) head.append(badge(flag, "warning", "EvidenceItem.flags"));
  summary.append(head);
  if (item.quote) summary.append(h("div", "evidence-line", item.quote));
  card.append(summary);
  const body = h("div", "evidence-body");
  if (item.quote) {
    body.append(h("blockquote", "evidence-quote", item.quote),
      h("p", "meta", item.quote_verified ? "Quote verified against its source." : "Quote not re-checked against its source."));
  } else body.append(h("p", "meta", "No quote: this item is a computation or an owner note."));
  body.append(locator(item), h("p", "meta num", `Retrieved ${fmtTime(item.retrieved_at)} · sha256 ${item.content_sha256.slice(0, 16)}`));
  card.append(body);
  return card;
}

function conflict(c) {
  const open = c.status === "open";
  const box = h("div", "callout");
  box.dataset.kind = open ? "trap" : "mech";
  box.dataset.conflict = c.id;
  const head = h("h4", "", `${open ? "Open conflict" : "Resolved conflict"} · ${c.rule.replaceAll("_", " ")}`);
  head.append(h("i", "", `Items ${c.items.join(", ")} disagree`));
  box.append(head);
  if (c.note) box.append(h("p", "", c.note));
  if (open && c.default) box.append(h("p", "meta", `Default offered: ${c.default}`));
  if (!open) box.append(h("p", "meta", `Winner ${c.winner}: ${c.resolution}`));
  return box;
}

export async function mount(el, { params, signal }) {
  const ref = params.ref;
  const view = await api("GET", `/api/evidence/${ref.split("/").map(encodeURIComponent).join("/")}`, { signal });
  const page = h("div", "evidence-page");
  const back = h("a", "gate-back", "Back to the artifact");
  back.setAttribute("href", routeHref(["artifact", ...ref.split("/")]));
  page.append(back, h("h1", "gate-title", "Evidence"));
  if (view.withheld.length) {
    const b = h("p", "strip", `Withheld under the data policy: open it on the PC. (${view.withheld.join(", ")})`);
    b.dataset.name = "pc-banner";
    page.append(b);
  }
  const bundle = view.bundle;
  if (bundle === null) {
    page.append(namedState("withheld", "The evidence bundle is withheld here"));
    el.replaceChildren(page);
    return;
  }
  const seen = bundle.items.filter((i) => i.provenance !== "generated");
  const hidden = bundle.items.length - seen.length;
  page.append(h("p", "gate-kicker meta", `${bundle.kind} · route ${bundle.route}`), h("p", "gate-prompt", bundle.sub_question));
  const row = h("p", "art-checks");
  row.append(badge(`coverage: ${bundle.coverage}`, COVERAGE[bundle.coverage] ?? "idle", "EvidenceBundle.coverage"),
    badge(`confidence: ${bundle.confidence}`, CONFIDENCE[bundle.confidence] ?? "idle", "EvidenceBundle.confidence"));
  page.append(row);
  if (bundle.route_reason) page.append(h("p", "meta", `Why this route: ${bundle.route_reason}`));
  for (const w of bundle.warnings) { const s = h("p", "strip", w); s.dataset.name = "warning"; page.append(s); }
  if (hidden) {
    const s = h("p", "strip", `${hidden} generated item${hidden === 1 ? "" : "s"} not shown: generated text is never evidence`);
    s.dataset.name = "generated";
    page.append(s);
  }
  if (bundle.conflicts.length) page.append(h("h2", "pane-head", "Conflicts"), ...bundle.conflicts.map(conflict));
  page.append(h("h2", "pane-head", `Items (${seen.length})`));
  if (!seen.length) page.append(h("p", "meta empty", "No evidence items in this bundle"));
  for (const item of seen) page.append(itemCard(item));
  const cost = Object.entries(bundle.cost).map(([k, v]) => `${k} ${v}`).join(" · ");
  if (cost) page.append(h("p", "meta", `Cost: ${cost}`));
  el.replaceChildren(page);
}
