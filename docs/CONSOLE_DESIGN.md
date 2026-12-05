# Console design: Assay House, the studio-first DS Agents console

> **Status:** design for M7, 2026-11-19 (architect, on the lead's binding calls of 2026-11-18). Binding through
> [`contracts/M7.md` §30 (Revision 12)](contracts/M7.md) and [ADR-0017](adr/0017-studio-first-console-and-rust-studio-engine.md).
> It replaces the ARGUS-derived look and the "Studio is a lazy add-on" information architecture of
> `MINIAPP_APP_FLOW.md` and `CONSOLE_UX_BRIEF.md` wherever they disagree with it. What the studio shows comes from the
> presence projector ([`AGENT_STUDIO.md`](AGENT_STUDIO.md) §4 to §6), unchanged.
> **Sources:** the owner's references as viewed by the lead (`REFERENCES.md`, 2026-11-18), the Agent Studio prototype
> ([`mockups/agent-studio.html`](mockups/agent-studio.html), the same file as the published artifact), the two MIT
> repositories of `AGENT_STUDIO.md` §14a, and the code cited by file:line at `m7/spec12` (4354384).

## 1. Purpose

**The owner, 2026-11-18 (verbatim):** "I thought there would be agents or the 3D live building with live stuff, and I
also thought that the ui layout and design would be more special to the project and not a copy of Argus telegram
mini-app design. I don't mind you spending up to 60% (+-5%) of the weekly tokens on this mini-app ui and the 3D stuff
(all using Rust+three.js (or something like that which will fit in perfectly); similar to this:
https://x.com/0xRafy/status/2117722379514200479 and similar to the other references I discussed/established with you).
Agent Studio artifact is also a resource you may check for anything useful. The spec/PRD/ADR/etc. should include more
solid context for what we need."

**What was built, and why it missed.** The deployed console (DECISIONS L-138) is the shell only:

- Every route answers "This screen is not available yet" (`static/app.js:236-238`), because no view module exists
  (`static/views/` holds only `common.js`). There is no studio, no scene and no agent on screen.
- The shell is a port of the ARGUS console: `index.html:8` ("ported from the ARGUS console's index.html at 44f7076"), a
  nine-entry numbered rail (`index.html:22-36`) with the Studio seventh, the kit's `ledger` paper theme as the default
  (`api/models.py:65-66`), Fraunces and ledger paper. PRD FR-53 asked for exactly that ("ARGUS's look").
- The contract made the Studio optional: M7-10 was cut line 5 (`contracts/M7.md:2789`), and Home was a list of runs,
  gates and spend that imported the studio lazily, with "Studio not available yet" as an accepted state (§6.5).

**What the owner needs.** Five requirements, each traced to the words above:

| # | Requirement | From |
|---|---|---|
| O1 | The first thing seen is a live 3D building with the seven agents in it, doing what the event log says they do | "agents or the 3D live building with live stuff" |
| O2 | A layout and visual identity of DS Agents' own, not the ARGUS console's | "more special to the project and not a copy of Argus" |
| O3 | Rust plus three.js | "all using Rust+three.js" |
| O4 | The spirit of the favourite reference: every agent visible at once, a camera that goes from the building to a floor to one agent, "waiting on me", spend, activity | the x.com reference and the others |
| O5 | A specification solid enough to build from | "more solid context for what we need" |

**What does not change.** Every guarantee of CONSENSUS and `contracts/M7.md` §1 to §5: the studio is a projection that
stores nothing and decides nothing; every number shown traces to a served field; nothing degrades silently; `local_only`
notes never leave the PC; the CSP stays strict apart from the one keyword ADR-0017 adds.

## 2. Concept: Assay House

An **assay house** is where samples come in, are prepared, measured, checked and reported on. DS Agents' console shows
the team as one: a six-level lab drawn as an **architect's section**, the front cut away along one plane, rendered by
three.js through a shallow three-quarter orthographic camera. It is the console's home (`#/`).

**The loop.** A request comes in at the lobby door (±0) and rises floor by floor in catalogue order (`plan/ir.py:114`).
It is reviewed on the roof. The deliverable drops down the chute to the owner's **You counter** in the lobby, beside the
door it came in through, so the loop closes at the thumb.

| Level | Name | Home agents | Stations (`StationId`, `studio/models.py:32`) | Furniture |
|---|---|---|---|---|
| R | REVIEW | critic (`--c7`) | `clock` (on the parapet) | review dais, stamp |
| +4 | PRESS | reporter (`--c6`) | `outbox` (the chute's mouth) | writing desk, page press |
| +3 | BENCH | data_engineer (`--c4`), analyst (`--c5`) | `kernels` (rack between them, egress lamp on top) | pipeline bench, three-monitor desk |
| +2 | STACKS | researcher (`--c3`) | `vault` (shelves, left), `window` (right, the ARGUS stage sign) | reading table |
| +1 | DRAFTING | planner (`--c2`) | `dag_board` (pegboard wall) | drafting table |
| ±0 | LOBBY | intake (`--c1`) | `door`, `owner` (the You counter: three lamp slots, then "+n") | front desk, inbox tray |
| spine | | | `ledger` (the **riser**: a gauge up the right face) | lift shaft, outbox chute |

All nine stations have a place; all seven agents have a home desk. Front elevation (the cut plane faces the camera):

```text
            ┌──────────────────────────────────────────────┬────┬──┐    ▽ R   REVIEW
  R  REVIEW │  ◷ clock (parapet)          ▣ dais · critic   │lift│ch│ ▕█
            ├──────────────────────────────────────────────┤    │  │ ▕█   ▽ +4  PRESS
 +4  PRESS  │  page press     reporter ▱      outbox ▸──────┤    │▼ │ ▕█
            ├──────────────────────────────────────────────┤    │  │ ▕▒   ▽ +3  BENCH
 +3  BENCH  │  d_eng ▱ ═conduit═ [kernels ▮▮▯▯]  analyst ▣▣▣│    │  │ ▕▒   ▽ +2  STACKS
            ├──────────────────────────────────────────────┤    │  │ ▕▒
 +2  STACKS │  [vault ▤▤▤]    researcher ▱       [window ⌗] │    │  │ ▕▒   ▽ +1  DRAFTING
            ├──────────────────────────────────────────────┤    │  │ ▕ 
 +1  DRAFT  │  [pegboard ▪▪▪▣▫▫]   planner ▱ (drafting)     │    │  │ ▕    ▽ ±0  LOBBY
            ├──────────────────────────────────────────────┤    │  │ ▕ 
 ±0  LOBBY  │ ▯door  intake ▱ tray        [YOU ● ○ ○] ◂─────┤    │▼ │ ▕ 
════════════╧══════════════════════════════════════════════╧════╧══╧══════  ±0.00
                                                           shaft chute riser (ledger)
```

**What it is not.** No glass office tower, sofas, plants, trees, street lamps, "teams" or night-city backdrop (those are
the reference's own look, §10). No ledger paper, no Fraunces, no nine-screen rail (ARGUS's).

## 3. Identity

### 3.1 The section-drawing language

- **Poche.** Cut slabs and walls are solid `--poche` with a hairline `--ink-dim` edge; every edge is one merged
  `LineSegments` (one draw call).
- **Elevation marks.** At each level's left: `▽ +03 BENCH` in Plex Mono, tabular figures; a datum line at ground level
  labelled `±0.00`.
- **Dimension strings.** Run progress is drawn as dimension strings beside the building: one per run tag (A, B, C), one
  tick per step, annotated "A · 7/10 · ~6–9 min" (§6).
- **Callouts.** Speech is a rectangular callout with a leader line to the agent, never a rounded comic bubble.
- **Wordmark.** "DS AGENTS" in Plex Sans Condensed 600, upper case, letter-spaced `--track-kicker` (0.16em,
  `tokens.css:21`), beside a section-cut marker (a circle split by a line, two filled quadrants). It is a file,
  `static/brand/mark.svg`, with no script and no style attribute.

### 3.2 Themes and tokens

Two new themes in a new `static/lab.css`, loaded after the kit's `tokens.css`. The kit's files are not edited (they are
hash-checked against `MANIFEST.json`, `tests/api/test_static.py:66`). `lab-night` is the default, pinned for every client since 2026-12-05 (M7 §33.5; before, it was the default for a
dark client and `lab-day` for a light one, Revision 12 §30.3); `ledger`, `dark` and the ten Noetrix themes stay
selectable in Settings. `ThemeId`'s pattern (`api/models.py:44`) already accepts both names.

| Token | lab-night | lab-day | Contrast (WCAG, computed 2026-11-19) |
|---|---|---|---|
| `--ground` / `--panel` / `--panel-2` / `--sunk` | #0E1311 / #151C19 / #1C2420 / #0A0E0D | #ECEFE9 / #F7F9F5 / #E3E8E1 / #D9E0D8 | surfaces |
| `--line` / `--line-soft` | #2C3833 / #212B27 | #C3CCC3 / #D6DDD5 | hairlines |
| `--ink` | #E4EBE6 | #17201C | 15.47 / 14.36 on ground |
| `--ink-dim` | #A3B0A9 | #4E5B55 | 7.06 / 5.72 on panel-2 |
| `--ink-faint` | #7F8C86 | #5C6962 | 4.53 / 4.63 on panel-2 |
| `--accent` (instrument green) / `--on-fill` | #6FD6A8 / #0E1311 | #0A6E52 / #FFFFFF | accent 8.97 / 5.02 on panel-2; on-fill on accent 10.59 / 6.24 |
| `--status-good` / `-warning` / `-serious` / `-critical` | #0CA30C / #FAB219 / #EC835A / **#F2665E** | **#1D7A1D / #8A5A00 / #B4532A / #B3302C** | night ≥ 4.73 on panel-2; day 4.01 to 5.00 on panel-2 |
| `--c1` … `--c7` | the kit's dark set (`tokens.css:172-178`) | the kit's light set (`tokens.css:138-144`) | night 4.41 to 4.94 on panel-2; day 2.80 (`--c2`) to 4.89 on panel-2 |
| scene only: `--poche`, `--lamp`, `--screen`, `--sky-top`, `--sky-bottom` | #26302C, #FFD59A, #8FE3FF, #0A1220, #13202B | #C9D2C9, #FFE7C2, #2E8FB0, #DCE9EE, #EEF3F1 | not text |

Bold values replace the kit's: its `--status-critical` #D03B3B is 3.90:1 on lab-night's ground, and its light status
set falls to 1.58:1 (`--status-warning` on lab-day's ground). The ratios were recomputed with the WCAG formula from these
hex values (the script the design round used, re-run for this document).

Rules:

- **Scene tokens and fallbacks.** The scene's own tokens (the row above and the rest of the scene's list) fall back to a
  kit token in a theme that does not define them. `gl.js`'s `FALLBACK` is the list, with each token's fallback
  (M7 §30.13).
- **Identity colours** (`--c1`…`--c7`, catalogue order) colour agent bodies, desk strips, dots and capsules, never
  text. In `lab-day` they sit only on `--ground`, where the weakest, `--c2`, is 3.00:1, the WCAG floor for graphics; a
  dot on a panel gets a 1 px `--ink` ring.
- **Status colours** only on badges, always with an icon and a label (`AGENT_STUDIO.md:136-138`). The colour goes on the
  badge's icon and edge; its label text is `--ink`, because lab-day's `--status-serious` (4.01) and `--status-good`
  (4.38) are under 4.5:1 on `--panel-2` for text.
- **Run tags** (A, B, C) are letters in Plex Mono; colour belongs to agents, never to runs.
- **The sky** is a CSS gradient (`--sky-top` to `--sky-bottom`) on the stage element behind a transparent canvas: no
  texture, no draw call.

### 3.3 Type

All three faces are already vendored with the kit (`vendor/arsenal@2026-10-20/vendor/fonts/web/`). `pair-ledger.css`
imports the `@font-face` rules of all four faces, Fraunces included (`kits/web-ui/type/pair-ledger.css:3-6`); a browser
fetches a face only when a rule uses it, and no lab rule names `--serif`, so Fraunces is never fetched.

| Use | Face |
|---|---|
| Signage, level names, KPI labels, the wordmark | IBM Plex Sans Condensed 600, upper case, `--track-kicker` |
| Every number, elevation, tag, time and cursor | IBM Plex Mono, `font-variant-numeric: tabular-nums` |
| Body text, notes, titles | IBM Plex Sans 400/500 |

### 3.4 Icons

The kit's Lucide set (`kits/web-ui/icons/icons.js`), 1.5 px stroke, every name below present in it:

| Group | Icons |
|---|---|
| Stations | door `mail`, dag_board `workflow`, vault `layers`, window `telescope`, kernels `cpu`, ledger `gauge`, clock `timer`, outbox `share-2`, owner `user` |
| Agents | intake `inbox`, planner `git-branch`, researcher `book-open`, data_engineer `database`, analyst `chart-scatter`, reporter `notebook-pen`, critic `scan-search` |
| States | waiting_owner `bell`, blocked `circle-x`, paused `pause`, thinking `brain`, queued `hourglass`, done `circle-check`, retrying `rotate-ccw`, degraded `triangle-alert` |

### 3.5 The cast

Faceless lab technicians. In 3D at the medium and high tiers each agent is a ready skinned bot, RobotExpressive (CC0,
L-144), built offline by `scripts/studio/build_bot.py` and drawn by `scene/bots.js` with the clips below. The roster
tiles, the low tier and the 2D tier keep the procedural figure, which is the rest of this section (M7 §30.13):

| State | Bot clip |
|---|---|
| moving | `Walking` |
| `working`, seated at its desk | `Sitting` |
| `waiting_owner` | `Wave` (three times) |
| `done` | `ThumbsUp` |
| `blocked` | `No` (twice) |
| `reviewing` | `Yes` |
| anything else | `Idle` (held) |

If the asset does not load, the procedural figures are drawn and a named banner shows `studio_bots_unavailable`; the 3D
tier stays. This departs from the "procedural geometry with no glTF" of §10 at the owner's request (L-144); the ADR that
AGENT_STUDIO §15 asks for is open.

The procedural figure (about 200 triangles each, no textures):

- a tapered six-sided coat prism in the identity colour;
- an icosahedron head (detail 0) in a neutral ink tint;
- a visor box that lights `--accent` while the agent is `working` or `thinking`;
- two box arms and no legs: a walk is a glide with a two-step bob;
- one role prop each (`AGENT_STUDIO.md` §3): intake a headset torus, planner a stylus, researcher glasses, data_engineer a
  hard hat, analyst a monitor bank at its desk, reporter a page stack, critic a magnifier.

Silhouette first (procedural figures): the headwear and props tell the seven apart at building zoom without colour (the
"never colour alone" principle, `AGENT_STUDIO.md` §2.4). A bot draws no headwear or props; its Main parts carry the
agent's identity colour.

## 4. The scene

### 4.1 Geometry and draw budget

The building is built once from `layout.js`, which the engine crate generates (§9): levels, stations, desks, the
navigation graph, the lift, the chute and the counter slots, in scene units (1 u ≈ an agent's height / 1.6). Static
geometry is instanced or merged: slabs and walls (one merged mesh), poche (one), ink edges (one `LineSegments`), glass
(one), furniture families (instanced). The building's depth, the short sides (`DEPTH`, `studio-engine/src/layout.rs`), is
9 u: deepened from 6 at the owner's request (L-144). The caps (draw calls and triangles, `AGENT_STUDIO.md:483`) are pinned
in `tests/ui/test_studio_scene.py`, which prints the measured figures per tier; the earlier estimate of this section
predates the bots (§3.5), so the test's figures, not this text, are the reference.

### 4.2 Station props

Each prop is driven by its `StationState` (`studio/projector.py:951-991`) and nothing else:

| Station | Prop | Shows |
|---|---|---|
| `dag_board` | pegboard on DRAFTING | `detail.runs[].steps[{id, state}]`: a filled peg when `done`, an accent outline while `running`, hatched when `failed`, empty when `pending`; one row per run tag |
| `kernels` | rack on BENCH | one light column per `detail.kernels[]` (`idle`, `queued`, `oom`, `timeout`, `projector.py:759-762`); `oom`/`timeout` pulse once; the egress lamp lights while any kernel has `egress_host` |
| `vault` | shelves on STACKS | glows while `busy`; `degraded` greys it with the `triangle-alert` badge; `detail.evidence` as a count on its plate |
| `window` | window on STACKS | its `label` on the sign ("ARGUS · judging") |
| `ledger` | the riser | `detail.used / detail.cap` as a filled gauge with an 80 % tick; `detail.budget` `warning_80` turns it amber, `exhausted` sets it `down` |
| `clock` | dial on the roof parapet | `detail.p50_s`–`p80_s` as "~6–9 min"; "+ your approval" when `detail.owner_wait` |
| `outbox` | chute mouth on PRESS | a flag up while `attention` (an L3+ tool call is open, `projector.py:988`) |
| `owner` | the You counter in the LOBBY | its sign shows `label` ("3 waiting" or "You") and lights while `attention`; the three slots and their lamps are the `waiting_owner` agents of §4.5, one per agent, then "+n". `detail.gates + detail.questions` counts open gates and single questions (`projector.py:966-967`; one `question.asked` per question), so it can exceed the agents at the counter and is never drawn as lamps |
| `door` | the lobby door | opens for an `envelope` transient |

### 4.3 Light and night

- One hemisphere light and one directional light. No shadow map at any tier (a map cast the cut levels' furniture through
  the floors, L-140): a contact shadow under the building and a blob shadow under each agent.
- Each level has an emissive ceiling strip in `--lamp`: 100 % while an agent on that level is not `idle`, 30 %
  otherwise, blended over 300 ms. Monitors glow `--screen` while their agent is `working`.
- **The lab is quiet.** With no run in scope and every agent `idle`, the levels go dark from the roof down, 300 ms
  apart; the lobby stays lit, a caption reads "The lab is quiet", and no frame is drawn after the fade. Over a scene the
  caption is visually hidden and read by screen readers only; it is drawn only when there is no scene (`views/home.js`,
  M7 §30.13).

### 4.4 Camera

`OrthographicCamera`, azimuth 30°, elevation 18°. The engine fits each stop to the stage's aspect ratio minus
`occl_bottom` (the sheet's height), so the sheet never covers the focus.

| Stop | Route | Frames | Orbit |
|---|---|---|---|
| building | `#/` | all six levels, the spine and the dimension strings, fitted to the stage (§5.1) | none |
| floor | `#/studio/floor/:level` | that level fills the width, a quarter of each neighbour visible | drag ±25° |
| agent | `#/studio/agent/:agent` | the agent in the upper third, followed while it walks or rides | drag ±25° |

Moves between stops take 550 ms (`--t-slow`, `--ease-io`, `tokens.css:37-40`); under reduced motion the camera cuts and
the canvas dips in opacity for 140 ms. This replaces `AGENT_STUDIO.md:364`'s 35° perspective room view and its free
orbit; the 2D tier uses a front elevation (azimuth 0°, elevation 0°).

**Zoom into a floor (L-140).** At the building a pinch, wheel or zoom control that goes past 2.5x enters the floor under
the zoom's centre, the level the scene draws there (`Scene.levelAt`); where no level is drawn, the building zooms on. The
move opens: the levels above the floor's cut lift and dissolve during the 550 ms glide and come back on the way up, so
the floor reads as exploded. Reduced motion and the low tier get a cut instead (M7 §30.13).

### 4.5 Where each state puts an agent

Placement is the engine's, derived from presence only (no new projector field). The body always keeps its identity
colour; the state shows as pose, badge icon and label.

| State (`AGENT_STUDIO.md` §4 precedence) | Place and pose |
|---|---|
| `waiting_owner` | rides the lift to ±0 and takes a counter slot, ordered by `since`, then agent index; a fourth and later queue behind ("+n"). Faces out, one arm raised. The slot lamp lights in its colour. `bell` badge; a ring pulses three times at 1 Hz, then stays steady |
| `blocked` | slumped at its desk, monitor shows ✕, `circle-x` badge; the level's elevation mark gets a "blocked" tag |
| `paused` | arms folded, desk lamp off, `pause` badge |
| `handing_off` | at its desk, arm out toward the shaft hatch (the capsule is the transient, §4.6) |
| `reviewing` | the critic rides to the level of `activities[0].targets[0]` (an agent's home desk, or a station's level) and leans over that desk's side slot with the magnifier; with no target it stays on the dais |
| `working` | typing, visor lit. With an open tool it walks to that tool's station by the projector's own rule (`projector.py:267-274`): `sandbox.*` to kernels, `noetrix.*` to vault, `argus.*` and `web.*` to window. An analyst calling Noetrix therefore rides down to STACKS |
| `thinking` | seated, head tilted, visor breathing at 0.5 Hz, a "…" callout |
| `queued` / `waiting` | standing at the desk with `hourglass` / seated and dimmed |
| `done` | a stamp flourish for 4 s (`DONE_MS`, `projector.py:105`) |
| `idle` | leaning at its level's window spot, still |

At the medium and high tiers the pose is the bot's clip (§3.5, L-144); the words above describe the procedural figure that
the roster tiles, the low tier and the 2D tier keep.

When several agents share one station or slot, each takes the next spot around it by agent index. A place change
re-routes from wherever the agent is at that instant (§9's closed form); there is no ambient wandering.

### 4.6 Transients and capsules

Durations are the projector's (`projector.py:104-105`). The shaft or chute segment under a moving capsule lights up.

| Transient | Path |
|---|---|
| `handoff` | source desk to target desk inside 1600 ms: an arc on one level; across levels, hatch, shaft ride, hatch. Up to three capsules (one per `artifact_kinds` entry) 250 ms apart |
| `envelope` | street to door to intake's tray (1200 ms) |
| `delivery` | press to chute to the You counter (2400 ms) |
| `verdict` | a stamp lands on the target's desk (3000 ms) |
| `gate_decided` | the slot lamp goes out (1500 ms); the agent's ride home follows from its next presence |
| `check_flag` | a flag over the target's desk (3000 ms) |

Capsule families by `ArtifactKind` (`plan/ir.py:122-126`), one instanced mesh each:

| Family | Kinds |
|---|---|
| tray | `dataset.tabular`, `table.parquet` |
| vial | `result.json`, `spec.json`, `profile.json`, `method_choice.json`, `evidence.json`, `engines_snapshot.json`, `ddl.sql` |
| plate | `figure.png` |
| core | `model.sklearn`, `model.sklearn_pipeline` |
| booklet | `notebook.ipynb` |
| folio | `report.md`, `report.html`, `report.pdf` |
| crate | `file.blob` |

A test fails when `ArtifactKind` gains a member with no family (S3's acceptance, contract §30.5), so the client never meets an
unmapped kind at run time.

### 4.7 Labels and callouts

DOM only, text by `textContent`, positioned each frame through CSSOM at anchors the engine projects:

- elevation marks (always); agent dots (24 px visible, 44 px hit area); name tags at the floor and agent stops and, from
  1.5x, at the building;
- what is labelled depends on the stop and the zoom, in 3D and 2D alike (`detail(stop, scale)` in `scene.js`, the tiers
  of 2026-11-20; M7 §30.13):

  | Stop and zoom | Level marks | Agents | Stations | Callouts and notes |
  |---|---|---|---|---|
  | building, below 1.5x | the level code and the waiting and blocked badges; no name, no count | a pip and callout for each agent waiting for the owner or blocked; the others keep their button, no visible part | none; icons from 2.5x | waiting and blocked callouts; no notes |
  | building, from 1.5x | names and counts | every agent in view named | icons from 2.5x | waiting and blocked callouts; no notes |
  | floor | that level's names and counts (named when the stage is 980 px or more, or the level is focused) | the focused level's agents, named, with their state word | words | all callouts; notes from 2x |
  | agent | as the floor | as the floor | words | all callouts; notes always |

  The run strings and the datum show at the building from 1.5x, and at every floor and agent stop.
- at most three callouts on a phone and six at 980 px or wider, chosen in this order: `waiting_owner`, `blocked`, the
  focused agent, then `working` by `since`;
- a callout shows `Activity.note` (cut to 60 characters on a phone, 140 is the served maximum). When `note` is None, as
  under `local_only` (`studio/models.py:45`), it shows `Activity.title`, which section 4 of the contract shows under every
  policy;
- floor-move toasts ("Critic is heading to BENCH") come from the engine's events, are visual only, and at most one shows
  at a time.

### 4.8 The stale stream

When the live client reports `reconnecting`, `polling` past its first failure, or `offline`: the live dot turns amber, the
canvas gets `filter: saturate(.4)`, walks and rides freeze at their current instant, and a strip reads "Live view
paused, reconnecting · last update 14:02:31" (`AGENT_STUDIO.md:41-42`). `snapshot.banners` always render as named strips
(`studio_stale`, `studio_events_unreadable`, every degradation name).

The owner's chat is a separate channel. A host-snapshot problem reaches the owner's chat only after it has lasted a delay,
and "fresh again" only after such a notice; shorter flaps are logged and show in the Health list on Home. The delay is
`HOST_NOTICE_AFTER_S` in `engine/orchestrator.py` (L-142). The stale strip above is the console's own stream and does not
depend on that rule.

## 5. Screens

Below 980 px wide the phone layout applies; at 980 px or more, rails sit beside the scene. MB is Telegram's
MainButton (the local page's one page button, `contracts/M7.md` §6.1).

### 5.1 Phone (below 980 px; drawn at 390 px wide)

**The stage fits the Mini App's viewport, not the screen.** A Mini App never gets the phone's full height: a 390x844
iPhone loses its safe areas (47 + 34 px) before Telegram's header and the MainButton bar, and the console calls
`expand()`, not fullscreen (`static/app.js:277`). The owner's Android phone is an S21 (DECISIONS L-115), 360 px wide in
CSS. So the stage's height is `Telegram.WebApp.viewportStableHeight` (re-read on `viewportChanged` once `isStateStable`;
`innerHeight` without the SDK) minus the top bar (48 px) and the KPI strip (40 px), and the building stop fits all six
levels into it above the sheet's peek (112 px) by the engine's fit (§4.4), whatever height that leaves per level. Below
980 px the elevation marks sit over each slab's left end instead of in a column beside the building, and the three
dimension strings take one 12 px column each beside the stage's right edge, so the building keeps at least 60 % of a
360 px stage's width. (That 60 % was set with a floor rail at the edge; L-143 removed the rail and the figure is not
re-measured here.) The Playwright cases use the WebView sizes 390x664 and 360x640 (assumed; L16 records the real
ones).

```text
 HOME · BUILDING  #/                     FLOOR  #/studio/floor/bench        AGENT  #/studio/agent/analyst
┌ ⊖ DS AGENTS ● 02:14   [▣|▤|≣]  ≡ ┐    ┌ ‹ ▽+3 BENCH   2 here     ≡ ┐     ┌ ‹ ANALYST ● working 3m  ≡ ┐
│ WORK 3 · WAIT 1 · STUCK 0 · REST 3│    │ (the level fills the width │     │ (the agent in the upper    │
│ YOU 1 · $1.84 / $5.00 ▕███▒▏ today│    │  ±25° orbit)               │     │  third, followed)          │
├───────────────────────────────────┤    │      ▮▮▯▯ kernels 2/4  ┃R┃ │     │                            │
│ ▽R  REVIEW   critic      A  B  ┃R┃│    │  d_eng ▱      analyst ▣▣▣┃4┃ │     ├═══ sheet (half) ═══════════┤
│ ▽+4 PRESS    reporter ⇩  ┼  ┼  ┃4┃│    │                         ┃3┃ │     │ A  Fit GBM · s7 · try 1    │
│ ▽+3 BENCH    d_eng ▮▮ an ┼  ┼  ┃3┃│    ├═══ sheet (half) ═════════┃2┃═┤     │ sandbox.exec · model …     │
│ ▽+2 STACKS   ▤ res ⌗     ┼  │  ┃2┃│    │ analyst  working "Fit…"  ┃1┃ │     │ "fold 3 of 5"  ~6–9 min    │
│ ▽+1 DRAFT    planner ▪▪▣ ┼  │  ┃1┃│    │ d_eng    waiting "Join"  ┃0┃ │     │ A ▪▪▪▪▪▪▣▫▫▫ 7/10          │
│ ▽±0 LOBBY  ▯ intake  YOU●○○ │  ┃0┃│    │ KERNELS 2 · egress off      │     │ flags · desk [roc][coef]   │
├══ ▔▔▔ Waiting 1 · Activity · Runs ┤    └─────────────────────────────┘     │ [Open step]  [Show floor]  │
│ ◆ planner · Plan gate · A · 4m   ›│                                         └────────────────────────────┘
└───────────────────────────────────┘
 [MB: Review plan gate · A]               [MB: as Home]                       [MB: Review gate, when waiting]
```

The drawing predates L-143: the phone has no floor rail (the `┃R┃` column is not drawn; a floor opens from the scene's own
level mark), and the KPI strip is one line of figures. The text below is the reference.

- **Top bar** (48 px): the section-cut marker and "DS AGENTS"; the live dot (green live, amber stale, grey polling) and
  the server clock from `snapshot.at`; the view switch (Section · Roster · List, `?view=`); ≡ opens the **Library**
  sheet: New, Runs, Projects, Cookbooks, Recipes, Engines, Ops, Settings (the eight secondary screens of
  `contracts/M7.md` §6.3, unchanged).
- **KPI strip** (a 40 px row, one line of figures; below 980 px the figures are smaller and "today" is hidden): the agent
  counts and the day's spend (§6 gives each formula). The owner checked it on an S25 Ultra (L-143).
- **Scene**: the rest of the height minus the sheet's peek. There is no floor rail on the phone (L-143): a floor opens
  from the scene's own level mark (the `▽` chip, tapped). The level rail with its six ticks is at 980 px or more only (§5.2).
- **Sheet**: three detents (peek 112 px, half, full; an empty tab's peek is shorter, the tab bar and one line); three tabs:
  - **Waiting**: `HomeView.waiting`, oldest first; each card names the agent, the gate kind or "Questions", the run tag,
    the title and the age, and deep-links to `#/run/:id/gate/:gid`;
  - **Activity**: this session's transients as "22:41 planner → analyst · dataset", headed "since you opened" (it is
    never history: the projector keeps no log);
  - **Runs**: active runs as `RunCard` rows (meter with the reserved hatch), then "Last 5 finished".
- **Floor stop**: the sheet lists the level's agents (state, run tag, title or note) and its stations' labels.
- **Agent stop**: the agent card (§6): state and since, every activity, flags, desk chips, the step strip, buttons
  "Open step" (`#/run/:id/step/:sid`) and "Show floor".
- **Gate** (`#/run/:id/gate/:gid`): M7-5b's screen as frozen, which Revision 12 does not amend; it gets the lab theme
  from `lab.css` and nothing of the scene. A scene strip above the payload is a later amendment of M7-5b, not part of
  S1 to S4.
- **Runs** (`#/runs`): `RunCard` rows with status, tier, meter, needs-you count and ETA band; filters by status, project
  and tier (`GET /api/runs`).
- **Run** (`#/run/:id`): a mini section scoped to the run on top (`GET /api/studio?run=`), then tabs: overview, steps,
  events, studio. After the run ends, the studio tab's scrubber replays `/api/runs/{run}/studio/timeline` (§9's
  closed-form frame makes replay exact).

### 5.2 Wide (1280x800, Telegram Desktop or a browser)

```text
┌ ⊖ DS AGENTS ● 02:14 │ WORK 3 · WAIT 1 · STUCK 0 · REST 3 · YOU 1 · $1.84/$5.00 today │ [▣|▤|≣] [New] ≡ ┐
├ LEVELS (272) ───────┬────────────── the section, all seven agents ───────────┬ CONTEXT (360) ──────────┤
│ R  REVIEW      ·    │                                                         │ building: runs, riser,  │
│ +4 PRESS       1    │                                                         │   health, Activity      │
│ +3 BENCH       2    │                                                         │ floor: the floor card   │
│ +2 STACKS      ·    │                                                         │ agent: the agent card   │
│ +1 DRAFTING   ▲1    │                                                         │                         │
│ ±0 LOBBY  YOU ●○○   │                                                         │                         │
│ WAITING ON YOU      │                                                         │                         │
│ ◆ A plan gate  4m › │                                                         │                         │
└─────────────────────┴─────────────────────────────────────────────────────────┴─────────────────────────┘
```

The left rail (the levels with their counts, and WAITING ON YOU) replaces the phone's Waiting tab; the right panel replaces
the sheet. The page never
scrolls horizontally at 360 px (`contracts/M7.md` §6.6).

### 5.3 MainButton per screen

| Screen | MainButton |
|---|---|
| Home, floor stop | the oldest waiting item: "Review <kind> gate · A" or "Answer questions · A" (`#/run/:id/gate/:gid`); else, after a `delivery` transient in this session, "Open run · A" (`#/run/:id`); else "New request" (`#/new`) |
| Agent stop | "Review gate" when the agent is `waiting_owner` with a `gate_id`; else as Home |
| Runs | "New request" |
| Run | "Review gate" while `RunDetail.waiting` is not empty; else none |
| Gate and the other screens | as their packages specify (M7-5b's `default_action`) |

The scene never approves anything (`AGENT_STUDIO.md:31`): a card deep-links, and the gate screen shows the payload whose
keyed tag the decision carries (M7-D10).

## 6. Where every number comes from

Nothing on these screens is computed by guessing; a value with no served source is not shown (§11).

| Panel | Value | Source |
|---|---|---|
| KPI strip | WORK | count of `snapshot.agents[].state` in {`working`, `thinking`, `reviewing`, `handing_off`} |
| | WAIT | count in {`queued`, `waiting`, `paused`, `waiting_owner`} |
| | STUCK | count of `blocked` |
| | REST | count in {`idle`, `done`} (WORK + WAIT + STUCK + REST = 7) |
| | YOU | `HomeView.waiting` length (`api/models.py:104-112`, `:130-136`): one item per open gate or per question batch, so it can differ from the agents at the counter (one per `waiting_owner` agent) and from the counter's sign (gates plus single questions); each of the three is labelled for what it counts |
| | $ today | `SpendView.today_usd` / `cap_usd`, amber when `warn` (`api/models.py:115-119`) |
| Live dot, clock | state and time | `openStream`'s `onState`; `snapshot.at` / `delta.at` (database clock) |
| Level rail (980 px or more), level list, floor header ("2 here") | present, waiting, blocked per level | the engine's per-level counts (`Scene.levels()`, Revision 12 §30.4's Output), from presence |
| You counter | sign; slots | the `owner` station's `label` and `attention`; the `waiting_owner` agents in slot order (§4.2, §4.5) |
| Riser | spend of the runs in view | `ledger` station `detail.used` / `detail.cap` (`projector.py:963-965`), labelled "runs in view", never "today" |
| Pegboard, dimension strings | steps per run | `dag_board` station `detail.runs[{tag, locked, steps[{id, state}]}]`; a board `id` is the step id (`projector.py:363`) |
| Dimension string label | "A · 7/10 · ~6–9 min" | done steps / all steps of that row; `RunChip.eta_p50_s`–`eta_p80_s` |
| Waiting card | agent, kind, title, age, deadline | `WaitingItem.{object, gate_kind, title, run_id, step_id, opened_at, deadline_at}`; the agent is the one whose `Activity.gate_id` equals the item's `id`, or whose `reason == "question"` on that run |
| Agent card | state, since, activities, flags, desk | `AgentPresence.{state, since, activities, flags, desk}` (`studio/models.py:35-75`) |
| Agent card step strip | done and current steps | the `dag_board` row whose `tag` is the `RunChip.tag` of `Activity.run_id`, with `step_id` highlighted. Never joined on `Activity.run_tag`: in single-run scope it is the run's title (`projector.py:1006`), while board rows keep the letter (`:958`) |
| Activity tab | the session's moves | `Transient.{at, kind, source, target, artifact_kinds, label, run_id}` as they arrive |
| Runs tab, Runs, Run | status, meter, ETA | `RunCard` (`api/models.py:82-101`), `RunDetail` (`:205-215`) |
| Banners | degradations | `snapshot.banners`, `RunDetail.banners`, `withheld` (always as named strips) |

## 7. Interaction and motion

**Gestures.** Tap an elevation mark, a level or (at 980 px or more) a rail tick: floor stop. Tap an agent dot or tag: agent
stop (hit test: the nearest engine anchor within 28 px, no raycast). Pinch zooms continuously about the fingers' midpoint;
past 2.5x at the building it enters the floor under the centre (§4.4). Above 1x one finger pans. Double tap resets a
zoomed view, else goes to the building (M7 §30.12). At a floor stop a
vertical flick of 48 px snaps to the next level. While the scene is mounted, `disableVerticalSwipes()` (Bot API 7.7) so
a drag does not close the Mini App; re-enabled when it is left.

**Navigation.** Each stop is a hash route, so `BackButton` follows history: agent, floor, building
(`static/app.js:140-147`). `?r=` and `/team`'s button open the building. Desktop keys: `0` building, `1`–`6` levels from
the lobby up, arrows move between agents, Enter opens the agent stop, Esc goes back.

**Motion grammar.**

| What | How |
|---|---|
| Badges, chips | 140 ms (`--t-fast`) |
| Pose blends, the sheet, level lights | 300 ms smoothstep (`--t-med`) |
| Camera between stops | 550 ms (`--t-slow`, `--ease-io`) |
| Floor opening (into a floor, or cut to cut) | the levels above the lower cut lift and dissolve during the 550 ms glide, and come back on the way up (§4.4) |
| Walk | 1.2 u/s; turns ≤ 0.35 s; a whole path longer than 4 s is time-scaled to 4 s, rides included |
| Lift | 0.6 s per level |
| Waiting pulse | 1 Hz, three pulses, then steady |
| Kernel lights | ≤ 2 Hz; an `oom` or `timeout` pulses once |
| Looping motion (typing, visor breathing) | only for `working`, `thinking` and `reviewing` agents, at ≤ 30 fps |

- Only state changes move things. No frame is drawn while nothing animates, while the page is hidden, or after Telegram's
  `deactivated` (Bot API 8.0) until `activated`.
- Nothing flashes more than three times a second (WCAG 2.3.1).
- Reduced motion (`prefers-reduced-motion`) or the `low` tier: positions cut instead of walking or riding, capsules appear
  at their target for their duration, the camera cuts, and a 140 ms opacity dip marks each cut.

## 8. Accessibility and the 2D fallback

- The canvas is `aria-hidden`. The meaning is carried by DOM: agent tags are buttons with names such as "Analyst,
  working: Fit GBM, run A, for 3 minutes"; the List view (`?view=list`) is the accessible equivalent, one row per agent
  and per station.
- A polite `aria-live` region announces only three things: an agent starts waiting for you, an agent becomes blocked, a
  run is delivered; at most one announcement every 5 s (`AGENT_STUDIO.md` §10).
- Touch targets are at least 44 px; colour is never the only signal (pose, icon, label, prop).
- **2D tier.** Chosen when `Appearance.studio_quality` is `2d` (`api/models.py:68`), when WebGL2 is missing, or after a
  lost context. It is an SVG front elevation of the same building built from `layout.js` with `createElementNS`: the
  same level bands, station icons, labels and agent dots, placed at the engine's anchors under the front-elevation
  camera. If the engine itself cannot run (WebAssembly refused or missing), the dots sit at their home desks and the
  named banner `studio_engine_unavailable` shows; the sheet, KPIs and List work unchanged.
- **First paint.** The DOM shell, KPI strip, sheet and the 2D section paint first (≤ 1.5 s through the tunnel); the 3D
  canvas cross-fades in when three, the engine and the first snapshot are ready (≤ 2.5 s cold). `scene.js` therefore
  imports neither three's bundle nor the engine statically: it paints the 2D section from `layout.js`, then loads both by
  dynamic `import()`. S3 tests the order with both held by `page.route`; the times are read at L16 from the footer's
  `3d <ms>` (the test server sends no compressed body, so it cannot time the tunnel).

## 9. Who computes what (summary; the contract is Revision 12 §30.4)

- **The projector** (Python, M7-8, unchanged) folds events into `StudioSnapshot` and `StudioDelta`.
- **The api** (M7-9, built as S2) serves them: `GET /api/studio`, `/api/studio/stream`, the run timeline.
- **The live client** (`stream.js` in its studio mode, `studio/ui/live.js`, the JavaScript `applyDelta`) keeps the
  current snapshot and hands snapshots and deltas to the scene.
- **The engine** (Rust, `studio-engine/`, compiled to `wasm32-unknown-unknown`, no imports) turns them, as integer
  records, into the frame: agent and capsule matrices, poses, the camera, label anchors, level lights and counts. **The
  frame is a pure function of the records and the instant `t`**, so frame rate never changes it and replay is exact.
- **three.js** renders only: it builds the static building from `layout.js` once and copies the engine's matrices into
  instanced meshes each frame.
- **The DOM** holds every word: labels, callouts, the KPI strip, the sheet, the List.

No text enters WebAssembly; text never leaves JavaScript for the GPU.

## 10. The references: what was taken, and what is not copied

The rules of `AGENT_STUDIO.md` §14a hold: ideas, never assets or a recognisable look; any copied code keeps its notice in
`static/studio/vendor/`. No code or asset of any reference is copied.

| Reference | Taken (as an idea) | Not copied |
|---|---|---|
| "GrokBot Tower" (x.com/0xRafy/status/2117722379514200479), the owner's favourite | the scene as the product; a cut-away building with every agent visible; the camera stops building, floor, agent; level chips with counts; WAITING ON ME; KPI chips; spend; an activity list; floor-move toasts; an agent close-up with a step checklist | the glass tower at night, trees, street lamps, sofas, round blob characters, the navy and saturated team palette, the left and right rail layout as drawn, per-floor star ratings, search and "Ask <bot>", Approve/Reply/Skip on cards |
| "Night Shift" (x.com/0xRafy/status/2117294167135010985) | a calm night state ("The lab is quiet"); a session activity log | the big clock and "Deep night", token counters, "decided without you", the 24 h scrubber and the morning digest (nothing serves them, §11) |
| Hermes3D (MIT) | motion derived from events by a pure reducer, the scene only reads it; procedural geometry, with one exception: since L-144 the 3D agents are a ready CC0 skinned bot (RobotExpressive, §3.5). That departs from this row's "no glTF" at the owner's request, and the ADR it needs is open (M7 §30.13); a separate 2D renderer over the same state | React Three Fiber, drei, post-processing, large shadow maps, per-item meshes |
| hermes-desktop-plugin-office-3d (MIT) | stopping the loop while hidden; a server-derived busy or idle state per desk | its canvas-2D fake isometric renderer, per-frame gradient allocation |
| The Agent Studio artifact (`mockups/agent-studio.html`) | the Studio · Roster · List switch; the theme bridge (`css(token)` cache, rematerialise on theme change); DOM labels projected from 3D anchors; on-demand rendering; exact replay scrubbing with next gate and next failure; the folded event log, now the Activity tab | three and fonts from a CDN through an inline import map (the CSP refuses both); the single seven-desk room |
| The ARGUS console | the shell's machinery (router, auth, api, stream, the kit's components) | its look: the ledger paper default, Fraunces, the nine-entry rail, the page-head layout |

Ours: the section drawing, poche, elevation marks, dimension strings, callouts with leader lines, the catalogue-order
levels, the lab cast with its props, instrument green.

## 11. Not shown, because nothing serves it

Each needs a projector or ledger field and a contract amendment before it can appear; none is guessed:

- spend per agent or per level, $/min, tokens;
- "done today", average task time, "no help needed", a 24 h night log or a morning digest (the studio's scope is
  non-terminal runs plus 10 minutes after they end, `contracts/M7.md` §9.2);
- "decided without you": an auto-approved gate is a `waiting_owner` flicker with no tell (`projector.py:42-44`);
- approving or replying from a card (the studio is not a control surface; changing that is an ADR on
  `AGENT_STUDIO.md:31` and M7-D10's "a payload the owner has seen").

## 12. Budgets

| Item | Budget | Status |
|---|---|---|
| three, tree-shaken (the names in `scripts/studio/three_entry.js`; M7 §30.4 as amended by §30.13) | ≤ 160 KB gzip, the bundle README's budget | the bundle README records the measured gzip size and the sums; the folder is `vendor/three@0.186.1-<sha8>`, named by the bundle's sha256 (L-141) |
| Studio JS (engine glue, encoder, scene, ui) | the pinned `STUDIO_BUDGET` in `tests/api/test_static.py` (the history is in M7 §30.13) | enforced by that test |
| Shell JS (index.html's scripts and their static imports) | ≤ 150 KB gzip, unchanged (`tests/api/test_static.py:160`) | |
| `engine.wasm` | ≤ 64 KB raw, target 32; stack 64 KiB (`-zstack-size=65536`) | rustc's wasm32 default is a 1 MiB stack: verified, a probe module had 17 pages by default and 2 with the flag |
| Engine time | `eng_step` ≤ 0.5 ms p95; ingesting a 24 KB snapshot ≤ 1 ms | measured by S3 |
| Frame | p95 ≤ 16 ms on high and medium, ≤ 33 ms on low, at 4x CPU throttle | `AGENT_STUDIO.md:482` |
| Scene | the draw-call and triangle pins, no textures | pinned in `tests/ui/test_studio_scene.py`, which prints the measured figures per tier (§4.1) |
| First view | DOM shell, KPIs, sheet and the 2D section ≤ 1.5 s; the 3D cross-fade ≤ 2.5 s cold | through the tunnel, the owner's phone: live check L16 (the footer's `3d <ms>`); the 2D-first order tested by S3 |
| Stream | a delta ≤ 2 KB, a snapshot ≤ 24 KB for three runs | unchanged |

## 13. Risks

1. **`'wasm-unsafe-eval'` on the owner's clients.** Supported from Chrome 97, Firefox 102 and Safari 16 (iOS mirrors
   Safari: iOS 16), per MDN's browser-compat-data, read 2026-11-19. Telegram Desktop on Windows uses a WebView whose
   engine was not checked here; live check L16 records the tier and engine each client shows. A refusal is the named
   banner and the 2D tier, never a blank stage.
2. **Legibility at 390 px.** Agents are about 20 px tall at the building stop; name tags show only at the floor and agent
   stops, dots and callouts at the building. S3's first screenshot with all seven agents busy comes before any polish.
3. **Encoder drift between JavaScript and Rust.** Covered by the committed golden records and frame hashes, checked from
   both sides (§30.6).
4. **Scope.** Four work packages re-open M7-4, M7-5a, M7-10 and M7-11; Revision 12 states each change.
