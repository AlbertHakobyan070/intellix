/* setting.js: one inventory setting as a row (state chip, value, source, "applies when", stage editor with undo).
   LIVE = editable here and now (Appearance only), READ-ONLY = real value shown, changed elsewhere, STAGEABLE = a desired value can be
   recorded in the panel but is NEVER applied by it, PLANNED = disabled with its milestone. Data-derived text goes in with textContent. */
import { ApiError, hasToken } from "./api.js";
import { staged } from "./store.js";
import { h, ic, nfmt, fmtDate, toast } from "./util.js";
import { stateChip, copy } from "./kit.js";
import { CHANGED_BY } from "./screens.js";

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const isPrim = (v) => v === null || ["string", "number", "boolean"].includes(typeof v);

/* ---- value display ---- */
export function valueNode(s, v) {
  if (v === null || v === undefined) return h("span", { class: "val-none", text: s.state === "planned" ? "not built yet" : "no value stated in the repo" });
  if (typeof v === "boolean") return h("span", { class: "val-bool", "data-on": v ? "1" : "0", text: v ? "On" : "Off" });
  if (typeof v === "number") return h("span", { class: "val-num", text: `${nfmt(v)}${s.type === "duration" ? " s" : ""}` });
  if (typeof v === "string") return h("span", { class: "val-str", text: v === "" ? "(empty string)" : v });
  if (Array.isArray(v)) {
    if (!v.length) return h("span", { class: "val-none", text: "empty list" });
    if (v.every(isPrim)) return h("span", { class: "val-chips" }, v.map((x) => h("code", { text: String(x) })));
    return h("code", { class: "val-json", text: JSON.stringify(v) });
  }
  const rows = Object.entries(v);
  if (rows.every(([, x]) => isPrim(x))) {
    return h("dl", { class: "val-map" }, rows.flatMap(([k, x]) => [h("dt", { text: k }), h("dd", { text: x === null ? "none" : String(x) })]));
  }
  return h("code", { class: "val-json", text: JSON.stringify(v) });
}

/* ---- editor: a type-correct control, plus a reader that validates ---- */
function makeEditor(s, initial) {
  const id = `ed-${s.key.replace(/[^a-z0-9]+/gi, "-")}`;
  const cur = s.current_value;
  const base = { id, "aria-label": `Desired value of ${s.label}` };
  const kind = isObj(cur) || (Array.isArray(cur) && !cur.every(isPrim)) ? "json" : s.type;
  switch (kind) {
    case "switch": {
      const c = h("input", { ...base, type: "checkbox", role: "switch", class: "switch", checked: initial === true });
      const word = h("span", { class: "val-bool", text: c.checked ? "On" : "Off" });
      c.addEventListener("change", () => { word.textContent = c.checked ? "On" : "Off"; });
      return { node: h("label", { class: "ed-switch" }, c, word), focus: c, read: () => ({ ok: true, value: c.checked }) };
    }
    case "select": {
      const opts = [...(s.options || [])];
      if (typeof cur === "string" && !opts.includes(cur)) opts.unshift(cur);
      const sel = h("select", { ...base, class: "input" }, ...opts.map((o) => h("option", { value: String(o), text: String(o) })));
      sel.value = String(initial ?? cur ?? opts[0] ?? "");
      return { node: sel, focus: sel, read: () => ({ ok: true, value: opts.find((o) => String(o) === sel.value) ?? sel.value }) };
    }
    case "number":
    case "duration": {
      const i = h("input", { ...base, type: "number", class: "input mono", step: "any", inputmode: "decimal", value: initial === null || initial === undefined ? null : String(initial) });
      return { node: h("div", { class: "ed-unit" }, i, s.type === "duration" ? h("span", { class: "faint-s", text: "seconds" }) : null), focus: i, read: () => {
        const raw = i.value.trim(), n = Number(raw);
        if (raw === "" || !Number.isFinite(n)) return { ok: false, error: "Enter a number." };
        if (s.type === "duration" && n < 0) return { ok: false, error: "A duration cannot be negative." };
        return { ok: true, value: n };
      } };
    }
    case "secret-name": {
      const i = h("input", { ...base, type: "text", class: "input mono", autocomplete: "off", spellcheck: "false", placeholder: "ENV_VARIABLE_NAME", value: typeof initial === "string" ? initial : null });
      return { node: h("div", { class: "ed-unit" }, i, h("span", { class: "faint-s", text: "a variable NAME, never its value" })), focus: i, read: () => {
        const v = i.value.trim();
        return /^[A-Za-z_][A-Za-z0-9_]*$/.test(v) ? { ok: true, value: v } : { ok: false, error: "Use an environment variable name: letters, digits and underscore, not starting with a digit. Never type a secret value here." };
      } };
    }
    case "list": {
      const lines = initial === null || initial === undefined || (Array.isArray(initial) && initial.every(isPrim));
      if (lines) {
        const numeric = Array.isArray(cur) && cur.length > 0 && cur.every((x) => typeof x === "number");
        const t = h("textarea", { ...base, class: "input mono", rows: "4", spellcheck: "false", placeholder: "one item per line" });
        t.value = Array.isArray(initial) ? initial.join("\n") : "";
        return { node: h("div", { class: "ed-unit col" }, t, h("span", { class: "faint-s", text: `One item per line${numeric ? " (numbers)" : ""}.` })), focus: t, read: () => {
          const items = t.value.split("\n").map((x) => x.trim()).filter(Boolean);
          if (numeric) {
            const n = items.map(Number);
            if (n.some((x) => !Number.isFinite(x))) return { ok: false, error: "Every line must be a number." };
            return { ok: true, value: n };
          }
          return { ok: true, value: items };
        } };
      }
    }
    // falls through: objects and lists of objects are edited as JSON
    // eslint-disable-next-line no-fallthrough
    case "json": {
      const t = h("textarea", { ...base, class: "input mono", rows: "6", spellcheck: "false" });
      t.value = JSON.stringify(initial ?? cur ?? {}, null, 2);
      return { node: h("div", { class: "ed-unit col" }, t, h("span", { class: "faint-s", text: "JSON, same shape as the current value." })), focus: t, read: () => {
        try { return { ok: true, value: JSON.parse(t.value) }; } catch (e) { return { ok: false, error: `Not valid JSON: ${e.message}` }; }
      } };
    }
    default: { // text, path
      const i = h("input", { ...base, type: "text", class: "input mono", autocomplete: "off", spellcheck: "false", value: typeof initial === "string" ? initial : null, placeholder: s.type === "path" ? "path" : "value" });
      return { node: i, focus: i, read: () => (i.value.trim() === "" ? { ok: false, error: "Enter a value." } : { ok: true, value: i.value.trim() }) };
    }
  }
}

const errText = (e) => (e instanceof ApiError ? `${e.message} (${e.code})` : String((e && e.message) || e));

/* ---- the row ---- */
export function settingRow(s, { id } = {}) {
  const el = h("article", { class: "srow2", id: id || `set-${s.key.replace(/[^a-z0-9]+/gi, "-")}`, "data-state": s.state, "data-key": s.key });
  let editing = false;
  let sig = null;

  function build() {
    const st = staged.map.get(s.key) || null;
    sig = JSON.stringify(st);
    const canStage = s.state === "stageable";
    const meta = h("dl", { class: "sr-meta" },
      h("dt", { text: "Source" }), h("dd", { text: s.value_source || "no source stated in the repo" }),
      h("dt", { text: "Changed by" }), h("dd", { text: CHANGED_BY[s.where_changed] || s.where_changed || "unknown" }),
      s.state === "stageable" ? [h("dt", { text: "Applies when" }), h("dd", { class: "when", text: s.applies_when || "a mechanism for this setting exists" })] : null);

    const main = h("div", { class: "sr-main" },
      h("div", { class: "sr-title" }, h("b", { text: s.label }), stateChip(s.state), s.milestone ? h("span", { class: "tag ms", text: s.milestone }) : null,
        st ? h("span", { class: "tag sr-staged", text: "staged" }) : null),
      h("p", { class: "sr-desc", text: s.description }),
      s.note ? h("p", { class: "sr-note", text: s.note }) : null,
      meta,
      h("span", { class: "sr-key" }, h("code", { text: s.key }),
        h("button", { type: "button", class: "ib", "aria-label": `Copy key ${s.key}`, "data-tip": "Copy key", onclick: () => copy(s.key, "Setting key") }, ic("copy"))));

    const side = h("div", { class: "sr-side" },
      h("div", { class: "sr-val" }, h("span", { class: "label", text: s.state === "planned" ? "Design default" : "Current" }), h("div", { class: "sr-valbox" }, valueNode(s, s.current_value))),
      st ? h("div", { class: "sr-val sr-stagedval" }, h("span", { class: "label", text: "Staged, not applied" }), h("div", { class: "sr-valbox" }, valueNode(s, st.to)),
        st.note ? h("small", { class: "faint-s", text: `Note: ${st.note}` }) : null, h("small", { class: "faint-s", text: `from ${JSON.stringify(st.from === undefined ? s.current_value : st.from)} on ${fmtDate(st.at)}` })) : null,
      h("div", { class: "btn-row sr-act" },
        canStage ? h("button", { type: "button", class: "btn btn-s", "data-fk": `stage:${s.key}`, onclick: () => { editing = !editing; draw(); } }, ic("pencil"), st ? "Edit staged value" : "Stage a change") : null,
        st ? h("button", { type: "button", class: "btn btn-s btn-ghost", "data-fk": `undo:${s.key}`, onclick: () => unstage(st) }, ic("rotate-ccw"), "Undo staged") : null,
        s.state === "planned" ? h("button", { type: "button", class: "btn btn-s", disabled: true, "aria-label": `Planned for ${s.milestone || "a later milestone"}` }, ic("hourglass"), `Planned, ${s.milestone || "later"}`) : null,
        s.state === "read-only" ? h("span", { class: "faint-s", text: "Read-only here" }) : null));

    const parts = [main, side];
    if (editing && canStage) parts.push(editor(st));
    el.replaceChildren(...parts);
    el.classList.toggle("is-staged", !!st);
  }

  function editor(st) {
    const ed = makeEditor(s, st ? st.to : s.current_value);
    const note = h("input", { type: "text", class: "input", maxlength: "200", placeholder: "Why (optional)", "aria-label": `Note for ${s.label}`, value: st && st.note ? st.note : null });
    const err = h("p", { class: "err", role: "alert", hidden: true });
    const go = h("button", { type: "submit", class: "btn btn-a btn-s", disabled: !hasToken() }, ic("check"), "Stage change");
    const form = h("form", { class: "sr-edit", novalidate: true },
      h("div", { class: "field" }, h("label", { for: ed.focus.id, text: "Desired value" }), ed.node),
      h("div", { class: "field" }, h("label", { text: "Note" }), note),
      err,
      h("p", { class: "hint", text: hasToken() ? "Recorded in the panel only. The panel never applies it; the owner changes the real setting by the route in 'Changed by'." : "This window has no write token, so it cannot stage. Open the panel from the desktop shortcut." }),
      h("div", { class: "btn-row" }, go, h("button", { type: "button", class: "btn btn-s btn-ghost", onclick: () => { editing = false; draw(); } }, "Cancel")));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      err.hidden = true;
      const r = ed.read();
      if (!r.ok) { err.textContent = r.error; err.hidden = false; return; }
      if (same(r.value, s.current_value)) { err.textContent = "That equals the current value; there is nothing to stage."; err.hidden = false; return; }
      go.disabled = true;
      try {
        await staged.put(s.key, r.value, note.value.trim() || undefined);
        editing = false;
        toast(`Staged ${s.label}. Nothing was applied.`, { title: "Change staged", kind: "cost", timeout: 7000, action: { label: "Undo", run: () => staged.remove(s.key).catch((x) => toast(errText(x), { title: "Undo failed", kind: "trap" })) } });
      } catch (x) {
        err.textContent = errText(x); err.hidden = false; go.disabled = false;
      }
    });
    queueMicrotask(() => ed.focus.focus({ preventScroll: true }));
    return form;
  }

  async function unstage(st) {
    try {
      await staged.remove(s.key);
      toast(`Removed the staged value of ${s.label}.`, { kind: "info", action: { label: "Restore", run: () => staged.put(s.key, st.to, st.note || undefined).catch((x) => toast(errText(x), { title: "Restore failed", kind: "trap" })) } });
    } catch (x) {
      toast(errText(x), { title: "Could not undo", kind: "trap", timeout: 8000 });
    }
  }

  function draw() {
    const fk = document.activeElement && el.contains(document.activeElement) ? document.activeElement.dataset.fk : null;
    build();
    window.UI.init(el);
    if (fk) { const n = el.querySelector(`[data-fk="${CSS.escape(fk)}"]`); if (n) n.focus({ preventScroll: true }); }
  }

  draw();
  el.refreshIfChanged = (pulse) => {
    const now = JSON.stringify(staged.map.get(s.key) || null);
    if (now === sig) return;
    editing = false;
    draw();
    if (pulse) { el.classList.remove("pulse"); void el.offsetWidth; el.classList.add("pulse"); setTimeout(() => el.classList.remove("pulse"), 1300); }
  };
  return el;
}
