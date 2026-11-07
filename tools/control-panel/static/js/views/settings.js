/* All settings: every inventory setting of every area in one searchable, grouped list, each with its state, source and stage editor. */
import { mountConfigScreen } from "../cfg.js";

export const AREAS = ["telegram", "intake", "questions", "gates", "models", "knowledge", "money", "data_policy", "security", "sandbox", "storage", "observability", "panel"];

export function mount(root, ctx) {
  return mountConfigScreen(root, ctx, {
    kicker: "Panel", title: "All settings",
    lede: "The whole inventory in one place, read from the repo and the live stack. Search by name, key, source or value; filter by state. The same settings also live on their own screens.",
    areas: AREAS,
  });
}
