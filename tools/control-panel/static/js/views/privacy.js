/* Data and privacy: the data policy (what may leave the machine), sandbox egress and execution limits, and the security settings. */
import { mountConfigScreen } from "../cfg.js";

export function mount(root, ctx) {
  return mountConfigScreen(root, ctx, {
    kicker: "Configure", title: "Data and privacy",
    lede: "What may leave this machine and what may run where: the data policy of projects, kernel egress and limits, container hardening, per-agent tool profiles and the secrets map (names only, never values).",
    areas: ["data_policy", "sandbox", "security"],
  });
}
