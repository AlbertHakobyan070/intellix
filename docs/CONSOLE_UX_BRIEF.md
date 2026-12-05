# Console UI/UX design brief — the DS Agents Mini App

> The console is the Telegram Mini App (and the same app in a desktop browser) where the owner
> watches runs, approves plans, inspects data, verifies every number and steers the team. It is
> **reshaped from the ARGUS console**: the same shell, auth, CSP, router, arsenal web-ui kit and
> Noetrix themes, with DS-specific screens and components. Screen-by-screen flows live in
> [`MINIAPP_APP_FLOW.md`](MINIAPP_APP_FLOW.md); requirements in [`PRD.md` §5.6](PRD.md#56-mini-app-console).
> **Visual reference**: [`mockups/console-mockup.html`](mockups/console-mockup.html) — Home, Run, Plan gate and Report
> screens of one A/B-test run in the ledger / Tokyo Night tokens (example data, statistics recomputed with scipy);
> [`mockups/agent-studio.html`](mockups/agent-studio.html) — the Agent Studio prototype (3D team workspace, [`AGENT_STUDIO.md`](AGENT_STUDIO.md)).

---

## 1. Design principles

1. **A ledger of evidence, not a chat log.** The run is a document: plan → steps → artifacts →
   claims → citations. Every screen answers *what happened, why, how sure, what it cost*.
2. **Every number is tappable.** A number in a report, card or chart opens its source: the
   notebook cell and output that computed it, or the quote that supports it (ARGUS's
   tap-to-verify, extended to computed numbers).
3. **Calm by default, loud only for risk.** Warm paper ground, ink text, one accent for interaction;
   red is reserved for methodological traps and critical status, never decoration.
4. **Never colour alone.** Status = shape + icon + label; series = colour + direct label/legend;
   side-effect levels = icon + word.
5. **Phone first, desk-ready.** Designed at 360–430 px inside Telegram; expands to a rail +
   two-pane layout ≥ 1140 px (Telegram Desktop or `127.0.0.1` in a browser).
6. **Honest labels.** "prior", "unsourced", "not checked", "degraded", "from 12 past runs" — the UI
   says how much to trust what it shows.
7. **Telegram-native.** MainButton for the primary action, BackButton for navigation, theme sync,
   haptics on decisions, no custom chrome fighting the WebView.

## 2. Platform constraints (Telegram WebView)

| Constraint | Rule |
|---|---|
| Script/style policy | CSP `default-src 'self'; script-src 'self' https://telegram.org`; no inline script or style, no `unsafe-eval` (ported from ARGUS `server.py`) |
| Auth | every `/api/*` call sends `Authorization: tma <initData>`; on expiry show "Session expired — reopen from the menu button" |
| Theme | `Telegram.WebApp.colorScheme` + `themeChanged` → `data-theme` (owner may pin a theme); header/background colours set from `--ground` (Bot API ≥ 6.9). Erratum 2026-12-05 (c35, M7 §33.5): lab-night pinned by default; following Telegram is a Settings choice |
| Buttons | `MainButton` = the one primary action per screen (Approve plan, Send answers, Start run); `SecondaryButton` where available for the alternative; `BackButton` mirrors the router; `SettingsButton` → `#/settings` |
| Viewport | respect `safeAreaInset` / `contentSafeAreaInset`; `expand()` on open; no fixed elements under the system bars; fullscreen optional (Bot API 8.0+) |
| Haptics | `impactOccurred('light')` on approve/reject; `notificationOccurred('error')` on a failed action |
| Network | the tunnel may restart: every fetch failure becomes the explicit "Connection" problem panel with a retry; live updates resume by event `seq` |
| Push | server push via `fetch` + `ReadableStream` (EventSource cannot send `Authorization`), 15 s heartbeat; automatic fallback to polling `events?after=seq` every 2 s (quick tunnels do not carry SSE) |

## 3. Visual language (arsenal web-ui kit, "ledger" pair)

**Type** (tokens from `vendor/arsenal/tokens/tokens.css`):

| Token | Face | Use |
|---|---|---|
| `--disp` | IBM Plex Sans Condensed | headings, KPI values, step titles |
| `--body` | IBM Plex Sans | body, tables, controls |
| `--mono` | IBM Plex Mono | numbers in tables, code, ids, durations, costs |
| `--serif` | Fraunces | quotes in evidence and report pull-quotes |

Scale: `--fs-h1` clamp(30–46 px), `--fs-h2` clamp(23–30 px), `--fs-h3` 17.5 px, `--fs-body` 15.5 px,
`--fs-small` 13.4 px, `--fs-micro` 11.5 px, `--fs-kicker` 10 px tracked 0.16em (uppercase kickers
above titles). Reading measure `--measure` 66ch.

**Space, shape, motion**: spacing `--s1…--s8` (4, 8, 12, 16, 24, 32, 44, 56 px); radii `--r` 5 px,
`--r-sm` 3 px, `--r-pill`; motion `--t-fast` 140 ms, `--t-med` 300 ms, `--t-slow` 550 ms with `--ease`;
all motion off under `prefers-reduced-motion`.

**Colour roles** (ledger light shown; every theme redefines the same roles):

| Role | Token | Ledger light | Meaning in DS Agents |
|---|---|---|---|
| ground / panel / sunk | `--ground` `--panel` `--panel-2` `--sunk` | `#F2ECDF` `#FAF6ED` `#EDE5D4` `#E7DECB` | page, cards, nested surfaces, wells |
| ink | `--ink` `--ink-dim` `--ink-faint` | `#2E2619` `#6C6051` `#8E8170` | text hierarchy |
| accent | `--accent` | `#B26E10` | interaction only: links, focus, selected nav, citation markers |
| **why** | `--why` | `#B26E10` | rationale: method choices, pre-registration, decisions |
| **trap** | `--trap` | `#AE3A31` | methodological risk: leakage, SRM, assumption failure, conflicts, L3/L4 side effects |
| **mech** | `--mech` | `#2F6597` | mechanism: how a step works, tool calls, code |
| **cost** | `--cost` | `#54732F` | spend, budgets, tokens |
| status | `--status-good/warning/serious/critical` | `#0CA30C` `#FAB219` `#EC835A` `#D03B3B` | run/step/check state; fixed across themes; always icon + label |

**Themes**: `ledger` (default light), `dark`, plus the 10 Noetrix themes already vendored in ARGUS
(`themes-noetrix.css`: Tokyo Night, Nordic Slate & Frosted Glass, Atelier Cream & Indigo, Matcha &
Dragon Fruit (+ dark), Retro-Futuristic, Obsidian & Electric Iris, Warm Espresso & Smoked Copper,
High Voltage, Midnight Sorbet). Appearance setting: follow Telegram (light theme X / dark theme Y)
or pinned.

## 4. Layout

```
Phone (360–430 px)                         Desktop (≥ 1140 px)
┌──────────────────────────────┐          ┌────────┬───────────────────────────────┬──────────────┐
│ ‹ Runs › churn-q4     ⟳  DSA │ top bar  │ rail   │ crumbs                    ⟳  │              │
├──────────────────────────────┤          │ Home   ├───────────────────────────────┤  step drawer │
│ RUN · T2 · analyst           │ kicker   │ New    │  page head + KPI row          │  (inputs,    │
│ Churn model + drivers        │ h1       │ Runs   │  ┌─DAG──────────────────────┐ │  calls,      │
│ ◐ Running · step 4/9         │ status   │ Proj.  │  │ ○─○─●─◐─○                │ │  checks,     │
│ Done in ~14 min ▕▓▓▓░░▏ ≤22  │ ETA band │ Evid.  │  └──────────────────────────┘ │  notebook)   │
│ $0.84 of $3.00 ▕▓▓░░░░░▏     │ budget   │ Cookb. │  timeline (live events)       │              │
│ [Plan] [Steps] [Data] [Evid] │ tabs     │ Engines│                               │              │
│ … timeline / DAG list …      │          │ Ops    │                               │              │
│                              │          │ Setting│                               │              │
│ ═══════ MainButton ═══════   │          └────────┴───────────────────────────────┴──────────────┘
└──────────────────────────────┘
```

- The rail (`.rail`, 272 px) collapses below 1140 px; on phones navigation is the top bar
  (crumbs + back) and the Home screen's cards; the step drawer becomes a bottom sheet.
- One primary action per screen lives in Telegram's MainButton (never duplicated in the page).
- Long tables scroll inside `.tw` wrappers; the page never scrolls horizontally.

## 5. Components

**Reused from the kit**: `.shell .rail .topbar .crumbs .page-head .kicker .sec .sec-head .card .cards
.kpis/.kpi .meter .ring .status .chip .tag .callout[data-kind=why|trap|mech|cost] .tabs .seg .switch
.field .input .btn(-a/-s/-ghost/-danger) .dlg .pop .toast .skel .tw .code .cmdk .tldr .sidenote`.
Problem panels, skeletons and the citation popover come from ARGUS's `views/common.js` and `run.js`.

**New for DS Agents** (each needs empty, loading, partial/degraded and error states):

| Component | Anatomy | Notes |
|---|---|---|
| **Run card** | kicker (tier · project), title, status chip, ETA band, budget meter, gate badge | Home and Runs lists; tap → Run |
| **ETA band** | the estimated time to finish, in plain words, for **the current step** and **the whole run**: `Run done in ~14 min (by 15:42, at the latest ~22 min) · this step ~2 min` + `from 12 past runs`; thin meter: elapsed fill, a tick at the likely finish, a tick at the latest | percentiles are never shown as jargon (the likely finish is p50, "at the latest" is p80); `rough estimate` when < 3 past runs; time waiting for the owner shown separately as "+ your approval" |
| **Budget meter** | committed (solid) + reserved (hatched) of cap; mono `$0.84 / $3.00` | warning icon + label at 80 %; hatched = texture, not a second colour |
| **Plan DAG** | layered DAG (coordinates computed on the server), nodes = step chips (agent glyph, title, status ring), gated nodes carry a lock icon | phone: collapses to a depth-grouped vertical list; tap → step drawer; current step pulses (reduced-motion: static ring) |
| **Step drawer** | header (step id, agent, skills, engine, attempt), tabs: Inputs/Outputs (artifact chips) · Calls (LLM/tool rows with tokens, $ and ms) · Checks · Notebook · Events | actions: Retry, Fork from here (`.btn-s`), Open trace (Phoenix link, desktop) |
| **Plan gate** | summary, **pre-registration card** (`callout why`), method choices (selected + alternatives as `.seg`, the table rule shown), side effects (L3/L4 rows with icon + `trap`), budget/ETA, critic notes, revision diff (+ added, − removed, ~ changed) | MainButton "Approve plan"; secondary "Edit"; "Reject" in a confirm dialog |
| **Question card** | batched questions, each with default answer pre-selected, why-it-matters line | MainButton "Send answers"; unanswered → defaults after timeout (stated) |
| **Evidence item** | route badge (Noetrix · ARGUS · Web · Compute · Owner · Model), provenance badge, credibility mini-meter, quote (Fraunces italic), locator (file p. 12 / URL / cell) | tap → verify popover with the full chunk/quote/cell; `generated` never appears |
| **Conflict callout** | `callout trap`: the two claims, their sources, how it was resolved or that it is open | a report cannot hide an open conflict (critic rule) |
| **Checks table** | rows: status chip · check id · plain-language result · link to the cell | grouped: schema, DQ, stat, leakage, model, forecast, causal, report, repro |
| **Data profile** | per column: dtype glyph, name, missing % strip, cardinality, distribution sparkline/histogram, flags (PII, leakage candidate, constant, ID-like) | top: rows, columns, duplicates, time index check; table view always available |
| **Artifact viewers** | Table (server-side DuckDB preview: 50 masked rows + column stats), Figure (PNG + interactive spec), Notebook (sanitised HTML, cells tagged step · agent · engine · ms), Report reader (citations + `[a:…]` computed-number chips), Model card, ERD (server-rendered SVG + DDL with copy) | "Send to chat" on each |
| **Engines** | ARGUS's engines screen + data-policy constraints and the judge-diversity warning | — |
| **Ops** | queue and leases, kernels (memory, idle), resource gates, error/fallback rates, ETA calibration, cost by agent/model/day, outbox lag | desktop-first, readable on phone |
| **Agent Studio** | 3D room (seven desks, stations, "You" window), Roster tiles, List rows, agent sheet, Home presence strip, replay bar | [`AGENT_STUDIO.md`](AGENT_STUDIO.md); rules below |

**Agent Studio visual rules** (full spec in [`AGENT_STUDIO.md`](AGENT_STUDIO.md)):

- **Identity**: agent *k* in catalogue order wears `--c<k>` (intake `--c1` … critic `--c7`) on its torso, desk strip,
  name-tag dot and in every chart that splits by agent; the same agent never changes colour. Runs get tag letters, not
  colours.
- **State** = pose + icon + label; status colours (`--status-*`) only on badges (`waiting_owner` warning, `blocked`
  critical, `degraded` serious, `done` good); other states use ink icons. Labels, chips and bubbles are DOM text in ink
  tokens on `--panel`, never series-coloured text.
- **Room** from surface tokens: floor `--panel-2`, walls `--panel`, furniture `--sunk`/`--line`, the "You" window
  `--accent` outline (interaction). Re-read on every theme change; works in all ten Noetrix themes because it only
  uses roles.
- **Motion**: idle breathes only; transitions use `--t-med` with `--ease`, camera moves `--t-slow`; reduced motion →
  no walking, arcs or breathing, 140 ms cross-fades; never more than three flashes per second.
- **Stale**: a lost stream desaturates the room and freezes motion under a "Live view paused" banner with the time
  of the last update.

## 6. Data visualisation conventions (validated)

Method: the bundled data-viz procedure — form first, colour by job, **validated** palettes, thin marks,
interaction by default, table view always.

**Categorical palette** (data series; the UI accent is never a series colour). The arsenal kit already
defines a categorical palette per theme as `--c1 … --c8`; charts use those tokens, so every theme brings its
own validated steps. Validated with the data-viz `validate_palette.js` (2026-11-01):

| Slot | Ledger (light, on `#FAF6ED`) | Tokyo Night (dark, on `#16161E`) |
|---|---|---|
| `--c1` | `#2B63A8` | `#5A86D8` |
| `--c2` | `#C07A12` | `#C08026` |
| `--c3` | `#008C7E` | `#1FA08A` |
| `--c4` | `#B8473C` | `#D5675C` |
| `--c5` | `#7B5AA6` | `#9580CC` |
| `--c6` | `#5F7F24` | `#7A9A44` |
| `--c7` | `#C4628A` | `#CC7495` |
| `--c8` | `#A68A1E` | `#A88C2A` |

Ledger: all checks pass, worst adjacent CVD ΔE 9.5, normal-vision ΔE 18.5, **every slot ≥ 3:1** on the panel.
Tokyo Night: all pass, worst adjacent CVD ΔE 8.2, normal-vision ΔE 17.4, every slot ≥ 3:1. M7 runs the validator
on the remaining nine themes' `--c1…--c8` against each theme's `--panel` and fixes any failing step in the theme
file (the theme JSON in `themes-noetrix.json` is the source). Fallback for a theme without its own steps: the
data-viz reference palette (light `#2a78d6 #eb6834 #1baf7a #eda100 #e87ba4 #008300 #6250d6 #e34948`, which needs
the relief rule on light surfaces).

- Fixed order, never cycled; a 9th series folds into "Other" or small multiples. Colour follows the
  entity (filtering never repaints survivors).
- Any slot that validates below 3:1 on a theme's panel → **relief rule** on that theme: visible direct labels
  or the table view on every chart that uses it.
- Scatter/bubble/small multiples (all pairs in view): **at most 3 series**, else facet.
- **Sequential**: one blue ramp `#cde2fb → #0d366b` (steps 100–700) for heat strips and heatmaps; for
  **ordinal** steps on ledger surfaces start at step **300** `#6da7ec` (validated 2.32:1 on `#FAF6ED`,
  2.13:1 on `#F2ECDF`; step 250 fails at 1.96:1).
- **Diverging**: blue ↔ red with a grey midpoint (light `#f0efec`, dark `#383835`), equal arms —
  correlations (−1…1), SHAP feature values, residual signs.
- **Status**: the kit's four status colours, never used as series, always with icon + label.
- Theme switching swaps chart custom properties (`--series-n`, `--surface`, text roles) in one place;
  dark values are their own validated steps, not an automatic inversion.

**Marks and anatomy**: 2 px lines; ≥ 8 px markers with a 2 px surface ring when overlapping; bars
with 4 px rounded data-ends anchored to the baseline and a 2 px surface gap between fills;
recessive grid (`--line-soft`) and axes (`--ink-dim`); text always in ink tokens, never in the series
colour; **one y-axis per chart** (two measures of different scale → two charts or an index).

**Interaction (touch first)**: tap a mark = hover; drag on line charts moves a crosshair that snaps
to the nearest x; one tooltip lists every series at that x, value first; hit areas ≥ 24 px (44 px for
buttons); labels inserted with `textContent` (series names come from data); tooltips enhance, never
gate — every chart has a **Table** toggle.

**DS chart recipes**

| Need | Form | Specifics |
|---|---|---|
| Headline metric | **stat tile** (no chart) | value in `--disp`, unit, CI or delta with an arrow icon + sign (never colour alone), "from artifact" link |
| A/B or multi-test effects | **forest plot** | point + CI per metric, zero line, pre-registered primary metric marked; guardrail metrics below a divider |
| Distribution | histogram (thin bars, 2 px gaps) or box/strip for < 50 points | sparkline variant in the data profile |
| Missingness | heat strip per column (sequential ramp) | rows sampled server-side; % label at the end |
| Correlation | heatmap, diverging ramp, value labels on ≤ 12×12 | |r| ≥ 0.98 with the target flagged as a leakage candidate (trap icon) |
| Classifier quality | **PR curve** (default for imbalance) and ROC, each its own chart; baseline line; AUC with CI in the title | thresholds on tap |
| Calibration | reliability diagram with the diagonal; predicted-probability histogram as a **separate** small chart below (no dual axis) | ECE in the title |
| Feature attribution | mean \|SHAP\| bar chart (interactive) + beeswarm as a server-rendered image | beeswarm colour = diverging feature value |
| Forecast | **fan chart**: history line, median forecast, 80 % and 95 % bands as sequential steps of slot 1, backtest windows as light bands, actuals overlay | crosshair tooltip lists actual, median and intervals |
| Residual diagnostics | residual vs fitted scatter + ACF bars, as small multiples | |
| Cost and ETA | meters and stat tiles; cost by model as a sorted bar chart | spend over time as a single line |

**Libraries** (CSP-safe builds only, vendored under `/static/vendor/`): **Vega-Lite + Vega** with the
`vega-interpreter` expression evaluator (no `eval`), lazily loaded on chart views; complex statistical
graphics (SHAP beeswarm, pair plots) rendered server-side to SVG/PNG by the sandbox. Never add
`unsafe-eval` to the CSP.

## 7. Telegram chat surfaces

| Card | Content (≤ 4,096 chars, HTML parse mode, escaped with ARGUS helpers) | Buttons |
|---|---|---|
| **Progress** (one per run, edited ≤ every 3 s, only on change) | `◐ Running · T2 · Churn model` / `Step 4/9 analyst · ml.split` / `Done in ~14 min (by 15:42) · $0.84 of $3.00` | Open in console · Cancel |
| **Plan gate** | goal, cookbooks, 3–6 key steps, pre-registration one-liner, side effects, budget, ETA, critic verdict | Approve · Edit · Reject · Open plan |
| **Question** | numbered questions with defaults | option buttons per question · Send · Use defaults |
| **Result** | 3–6 bullets with key numbers (each with CI), confidence label, banners (degraded / not checked) | Report · Notebook · Data · Open in console |
| **Problem** | what failed, why (the stored reason), what happens next | Retry · Continue · Open |

Figures go out as albums (≤ 10), reports as documents; anything longer than a card lives in the console.

## 8. Content and tone

- Plain, specific, numeric: "Welch's t-test: +0.62 pp (95 % CI 0.11–1.13), p = 0.018, power 0.81."
- Labels say how the claim is known: **Computed**, **From your notes**, **From the web (judged)**,
  **Unsourced (model)**, **Prior estimate**.
- Never alarmist; risks are stated once with the next action: "Possible leakage: `days_since_churn`
  is computed after the outcome. Dropped from features — open the check."
- Errors are explicit (code + human message), never "Something went wrong".

## 9. Accessibility

WCAG 2.1 AA text contrast in every theme (theme files are validated); focus rings on every control;
keyboard navigation and `cmdk` on desktop; `aria-live="polite"` for the timeline; every chart has a
table view and a text summary; status = icon + label; motion respects `prefers-reduced-motion`;
touch targets ≥ 44 px. The Agent Studio's canvas is `aria-hidden`: its List view and DOM labels carry the meaning,
and its live region announces only owner waits, blocked agents and deliveries.

## 10. Performance budget

First view ≤ 1.5 s on a mid-range phone through the tunnel; app JS ≤ 150 KB gzip before chart
libraries (lazy); viewers load on demand; tables paginate server-side; images are sized server-side;
the live stream resumes from the last `seq` after a reconnect without re-downloading the run. The Agent Studio
is lazy-loaded (studio JS ≤ 60 KB gzip, tree-shaken three ≤ 160 KB gzip), renders only while something moves,
stops when hidden, and steps down quality tiers to a 2D plan ([`AGENT_STUDIO.md` §8, §11](AGENT_STUDIO.md)).

## 11. Design QA checklist (per milestone)

- [ ] Screens checked on iOS, Android and Telegram Desktop (light + dark + one Noetrix theme).
- [ ] No horizontal page scroll at 360 px; MainButton never duplicated in the page.
- [ ] Every number on the Run, Report and Artifact screens opens its source.
- [ ] Every chart: one axis, validated palette slots, legend or direct labels, table toggle, tooltip.
- [ ] Empty, loading, degraded, error and expired-session states exist for every screen.
- [ ] CSP unchanged (no inline code, no `unsafe-eval`); labels from data via `textContent`.
- [ ] Agent Studio: every presence state reachable from a fixture; List equals the snapshot; 2D fallback and reduced
      motion checked; frame time within budget at 4× CPU throttle.
