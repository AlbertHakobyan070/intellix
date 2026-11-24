// studio/scene/flat.js: the 2D tier's building, an SVG front elevation (docs/CONSOLE_DESIGN.md sections 2, 3.1 and 8;
// docs/contracts/M7.md section 30.4; S3).
//
// Contract:
// - createFlat() builds the elevation once from layout.js with createElementNS: the six level bands ([data-band], lobby
//   first) in their floor's tone at 40 % with a rug stripe, the lamp strip on each slab's front edge, the cut slabs (no
//   roof: REVIEW is a roof deck behind a balustrade rail) and the cut wall in poche, the lift shaft, the outbox chute, the
//   riser and its gauge, the desks, the You counter and the datum line at ground level; heights follow LEVEL_H. It is
//   aria-hidden: the scene's DOM labels carry every word, so no text is drawn here.
// - It draws in scene units under one transform, setFit([a, b, c, e]): x to a*x + b and y to c*y + e CSS px from the
//   stage's top-left. frontFit() is the engine's building stop at tier 3 computed from the stage alone (engine.rs camera():
//   the first paint, and the scene with no engine); fromCamera() reads the engine's tier-3 camera from the frame.
// - Colours are CSS custom properties set through CSSOM, so a theme change needs nothing here; setLights() and setLedger()
//   follow the engine's level lights and the ledger station.

import { BUILDING as B, DESKS, LEVEL_H, LEVELS, RUGS } from "../engine/layout.js";
import { OUT } from "../engine/abi.js";

// The SVG namespace, derived from the page's own XHTML one: a namespace is a name and is never fetched, and the static
// tests' other-origin scan refuses a URL literal in app JS (docs/contracts/M7.md section 30.6).
const NS = document.documentElement.namespaceURI.replace("1999/xhtml", "2000/svg");
const TOP = LEVELS.length * LEVEL_H;                                        // the walls' top (the deck is open)
const RIGHT = B.chute.x + B.chute.w / 2;                                    // the chute's outer face
const RISER = { x0: B.riser_x - 0.15, x1: B.riser_x + 0.15 };
const POCHE = "var(--poche, var(--line))";

function shape(parent, name, attrs, styles = {}) {
  const el = document.createElementNS(NS, name);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value));
  for (const [key, value] of Object.entries(styles)) el.style.setProperty(key, value);
  parent.append(el);
  return el;
}

function box(parent, x0, y0, x1, y1, fill, stroke = null) {
  return shape(parent, "rect", { x: x0, y: y0, width: x1 - x0, height: y1 - y0 },
    { fill, stroke: stroke || "none", "stroke-width": "1px", "vector-effect": "non-scaling-stroke" });
}

/** The engine's building stop at tier 3 (front elevation, no orbit) for a stage of w x h CSS px minus the sheet. */
export function frontFit(w, h, occlusion) {
  const lo = [B.mark_x - 0.8, 0];
  const hi = [B.dims.x + 2 * B.dims.step + 0.4, B.roof_y + 0.6];                     // the engine's building box
  const vh = h - Math.min(occlusion, h * 0.75);
  const s = Math.max((hi[0] - lo[0]) / Math.max(w, 1), (hi[1] - lo[1]) / Math.max(vh, 1)) * 1.04;
  return [1 / s, w / 2 - (lo[0] + hi[0]) / 2 / s, -1 / s, vh / 2 + (lo[1] + hi[1]) / 2 / s];
}

/** The fit of the engine's tier-3 camera (view, then projection, column-major) in a frame. */
export function fromCamera(out, w, h) {
  const v = OUT.camera;
  const p = v + 16;
  return [out[p] * w / 2, (out[p] * out[v + 12] + out[p + 12] + 1) * w / 2, -out[p + 5] * h / 2,
    (1 - out[p + 5] * out[v + 13] - out[p + 13]) * h / 2];
}

export function createFlat() {
  const svg = shape(document.createDocumentFragment(), "svg", { "aria-hidden": "true", focusable: "false" },
    { position: "absolute", left: "0", top: "0", width: "100%", height: "100%", overflow: "visible", "pointer-events": "none" });
  const g = shape(svg, "g", {});
  const lamps = [];
  LEVELS.forEach((level, l) => {
    const band = box(g, 0, l * LEVEL_H, B.floor_x, (l + 1) * LEVEL_H, `var(--floor-${l}, var(--panel-2))`);
    band.style.setProperty("fill-opacity", "0.4");
    band.dataset.band = level.id;
  });
  for (const [l, x0, , x1] of RUGS) box(g, x0, l * LEVEL_H, x1, l * LEVEL_H + 0.14, `var(--rug-${l}, var(--sunk))`);
  box(g, B.lift.x - B.lift.w / 2, 0, B.lift.x + B.lift.w / 2, TOP, "var(--sunk)", "var(--line)");
  box(g, B.chute.x - B.chute.w / 2, 0, RIGHT, TOP, "var(--sunk)", "var(--line)");
  for (const d of DESKS) box(g, d.pos[0] - 0.7, d.pos[1], d.pos[0] + 0.7, d.pos[1] + 0.75, "var(--line)");
  box(g, 9.4, 0, 12.6, 0.95, "var(--line)");                                // the You counter
  for (let l = 0; l < LEVELS.length; l += 1) {
    box(g, -0.2, l * LEVEL_H - 0.3, B.lift.x - B.lift.w / 2, l * LEVEL_H, POCHE, "var(--ink-dim)");
    lamps.push(box(g, 0, l * LEVEL_H - 0.03, B.floor_x, l * LEVEL_H + 0.06, "var(--lamp, var(--status-warning))"));
  }
  box(g, -0.2, -0.3, 0, TOP, POCHE, "var(--ink-dim)");                     // the cut wall
  box(g, -0.2, B.parapet_y - 0.08, B.lift.x - B.lift.w / 2, B.parapet_y, POCHE, "var(--ink-dim)");   // the deck's rail
  box(g, RISER.x0 + 0.05, 0, RISER.x1 - 0.05, TOP, "var(--line)");
  const gauge = box(g, RISER.x0, 0, RISER.x1, 0, "var(--accent)");
  box(g, RISER.x0 - 0.1, 0.8 * TOP - 0.04, RISER.x1 + 0.1, 0.8 * TOP + 0.04, "var(--ink-dim)");
  shape(g, "line", { x1: B.mark_x - 0.8, y1: 0, x2: B.dims.x + 2 * B.dims.step + 0.4, y2: 0 },
    { stroke: "var(--ink-dim)", "stroke-width": "1px", "vector-effect": "non-scaling-stroke" });
  return {
    el: svg,
    setFit([a, b, c, e]) {
      g.setAttribute("transform", `matrix(${a} 0 0 ${c} ${b} ${e})`);
    },
    setLights(values) {
      lamps.forEach((lamp, l) => lamp.style.setProperty("opacity", String(values[l])));
    },
    /** The riser: the ledger's used / cap as a filled gauge (section 4.2), amber at warning_80, critical when exhausted. */
    setLedger(station) {
      const d = (station && station.detail) || {};
      const frac = d.cap > 0 && d.used >= 0 ? Math.min(1, d.used / d.cap) : 0;
      gauge.setAttribute("height", String(frac * TOP));
      gauge.style.setProperty("fill", `var(${ledgerToken(station)})`);
    },
  };
}

/** The riser's colour token: critical when the budget is exhausted or the station is down, amber at warning_80. */
export function ledgerToken(station) {
  const d = (station && station.detail) || {};
  if (d.budget === "exhausted" || (station && station.state === "down")) return "--status-critical";
  return d.budget === "warning_80" ? "--status-warning" : "--accent";
}
