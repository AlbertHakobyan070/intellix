# Agent Studio: the team's live 3D workspace

> **Status:** v1 design, 2026-11-01. Requested by the owner on 2026-11-01, recorded as CONSENSUS **D21**. It is built in
> **M7** (work packages M7-8 to M7-11, [§13](#13-work-packages-m7)).
> **What it is:** a Mini App view that shows each of the seven agents as an animated 3D character. Each agent appears
> twice: alone in the **Roster**, and in a shared **Studio** room where the team works, waits, hands work to each other,
> gets reviewed and brings decisions to the owner.
> **Where it comes from:** the run's event log ([TRD §Events](TRD.md#events)) and plan revisions
> ([TRD §Plan IR](TRD.md#plan-ir)), through a pure, deterministic **presence projector**.
> **Prototype:** [`mockups/agent-studio.html`](mockups/agent-studio.html) plays a scripted A/B-test run alongside a
> forecast run, using example data. A copy is published, private to the owner, at
> (private link removed).

---

## 1. Goals and non-goals

**Goal.** One glance answers six questions: who is working, on what, for which run; who is waiting for whom; who needs
the owner; what is broken or degraded; where artifacts are flowing; and how long the run has left.

| View | What it shows | Where |
|---|---|---|
| **Studio** | the shared room: seven desks, the service stations, handoffs, reviews, the owner's window | `#/studio`, Run → *Studio* tab |
| **Roster** | each agent alone in its own tile, in its current pose and state, with its current activity | `#/studio?view=roster` |
| **List** | the text equivalent: one row per agent and station, always available | `#/studio?view=list` |
| **Strip** | seven small avatars with state icons and a one-line summary | Home (`#/`) |
| **`/team`** | the same summary as a chat message, with an "Open studio" button | Telegram chat |

**Non-goals.**

- **Not a control surface.** The studio only deep-links: decisions happen on the gate, step and run screens.
- **No invented activity.** Characters never act busy unless the log says they are.
- **Not a game.** It has no avatars to customise, no score and no sound by default.

## 2. Principles

1. **A projection, never a source of truth.** Presence is computed from events and plan revisions. The studio stores
   nothing and changes nothing; deleting it changes no run.
2. **Honest motion.**
   - Every pose maps to a state derived from the log, and the animation only interpolates between states.
   - When the stream is lost, the room desaturates, motion stops and a banner reads "Live view paused, reconnecting,
     last update 14:02:31".
   - Named degradations appear on the agent and on the station they affect (the "nothing degrades silently" guarantee).
3. **Deterministic.** The same events and the same instant always give the same presence. A replay of a finished run
   matches what was shown live.
4. **Never colour alone.**
   - An agent is identified by its colour, its name label, its silhouette and its prop.
   - A state is shown by a pose, an icon and a label.
   - Status colours are used only on badges, never on bodies.
5. **Calm by default.** An idle agent only breathes. Motion grows only with real activity, and red appears only for a
   blocked agent or a trap.
6. **Cheap and optional.** The route is lazy-loaded, renders on demand and falls back to a 2D plan. No other screen
   depends on it.

## 3. The cast and the room

**Identity colours** follow the catalogue order in the theme's validated categorical slots, `--c1` to `--c7` (see
[`CONSOLE_UX_BRIEF.md` §6](CONSOLE_UX_BRIEF.md#6-data-visualisation-conventions-validated)). The same agent has the same
colour in every chart, card and screen; a filter never repaints it. `--c8` stays free for "Other".

| Agent | Slot | Desk in the room | Silhouette and prop | What the prop shows |
|---|---|---|---|---|
| `intake` | `--c1` | front desk by the door | headset, inbox tray | a request arrives as an envelope through the door |
| `planner` | `--c2` | drafting table under the **DAG board** | stylus | the board draws the plan's steps and lights each one as it runs or ends |
| `researcher` | `--c3` | reading table between the **vault shelf** (Noetrix) and the **window** (ARGUS, light web) | glasses, open book | turns to the shelf or the window according to `knowledge.route_decided` |
| `data_engineer` | `--c4` | pipeline bench beside the **kernel rack** | hard hat, conduit to the rack | the conduit animates while its sandbox cell runs |
| `analyst` | `--c5` | the big desk with three monitors | three monitors | one monitor per running step, labelled by desk (`analyst.stats`, `analyst.ml` …) |
| `reporter` | `--c6` | writing desk beside the **outbox** | page stack | the stack grows with registered report sections |
| `critic` | `--c7` | review bench on a low dais | magnifier, stamp | walks to the desk under review and stamps the verdict |

**Stations** are services drawn as props, without characters:

| Station | Service | Signals |
|---|---|---|
| **Door** | gateway | an envelope on `run.created` |
| **DAG board** | compiler, scheduler | the steps of the focused run: pending, running, done, failed |
| **Vault shelf** | Noetrix | glows while a `noetrix.*` tool call is open; dims and shows "degraded" or "down" from `service.degraded` |
| **Window** | ARGUS, light web | busy while `argus.research` or `web.*` is open; a sign shows the `knowledge.argus_progress` stage |
| **Kernel rack** | `sandboxd`, kernels | one light column per kernel: idle, executing, queued, OOM or timeout pulse; an egress lamp while an allow-list is active |
| **Ledger meter** | budget ledger | spend against the cap, with the 80 % tick; warning and exhausted states |
| **Clock** | ETA estimator | time left for the focused run ("A done in ~6 min, latest ~9") and its current step, plus "+ your approval" while a gate waits |
| **Outbox** | publisher, outbox | a flag while an L3 action is approved but unconfirmed; deliveries pass through it |
| **Your window** ("You") | the owner | the count of open gates and questions; agents waiting for the owner queue here (three slots, then "+n") |

**Layout.** The room is a cut-away diorama seen from a fixed three-quarter camera. Work flows around it from the door
to the owner:

```text
            back wall:  [DAG board]   [vault shelf]  [window: ARGUS/web]   [ledger] [clock]
   ┌───────────────────────────────────────────────────────────────────────────────────┐
   │   planner ▱                researcher ▱                         critic ▣ (dais)   │
   │                                                                                   │
   │ [kernel rack]   data_engineer ▱      analyst ▣▣▣                                  │
   │                                                                                   │
   │ ▯ door   intake ▱                                        reporter ▱   [outbox]    │
   │                                                                [You: your window] │
   └───────────────────────────────────────────────────────────────────────────────────┘
                                       camera (the owner's point of view)
```

- An aisle loop runs around the analyst's desk. Characters walk along it between desk exits and never through furniture.
- The owner's window faces the camera, so an agent presenting a gate looks at the owner.

## 4. Presence states

Each agent has one **state**, the highest-precedence state among its **activities**. An activity is one running or
pending step of that agent, or a run phase such as classifying or drafting the plan. **Flags** are added on top of the
state.

| # | State | Meaning | Derived from | Pose and motion | Icon and label |
|---|---|---|---|---|---|
| 1 | `waiting_owner` | a decision of the owner blocks this agent's work | open `gate.opened` or `question.asked` for its step or phase | walks to "You", holds up a card, faces the camera, sways gently | ✋ "Needs you · plan gate" |
| 2 | `blocked` | its step failed and nothing has resumed it yet | `step.failed` (attempts exhausted), until a later attempt or repair starts, or the run ends | slumped at the desk, hand on head | ⛔ "Blocked · step failed: timeout" |
| 3 | `paused` | its run is paused | `run.paused` (reason "by you") or `run.paused_quota` (reason "quota, resumes 14:05") | head resting on folded arms | ⏸ "Paused · quota" |
| 4 | `handing_off` | it passes an artifact to another agent (transient, 1.6 s) | `step.ready` of a consumer step whose inputs it produced | stands, turns to the receiver, a parcel arcs between the desks | ↗ "Handing off · Table → analyst" |
| 5 | `reviewing` | the critic runs a review step | `step.started` of a `critic.*` step | walks to the desk under review, leans in with the magnifier | 🔍 "Reviewing · results of analyst" |
| 6 | `working` | a tool or a non-LLM step is running | an open `tool.call` (no `tool.result` yet), or a running step of kind `tool`, `map` or `reduce` | types; the monitor shows the tool glyph; for `sandbox.exec.*`, the kernel's column lights | ⚙ "Working · running a cell" |
| 7 | `thinking` | its step is in an LLM turn | a running agent step with no open tool call | hand to chin, thought dots; the bubble shows the served model | 💭 "Thinking · Sonnet 5.5" |
| 8 | `queued` | its step is ready but waits for a worker slot or a resource gate | `step.ready` without `step.started` | sits back looking at a ticket | ⏳ "Queued · batch lane" |
| 9 | `waiting` | it has steps in active runs whose inputs do not exist yet | the plan: pending steps whose dependencies are not completed | sits and glances at the agent it waits for; a dashed thread appears when focused | ⋯ "Waiting · for data_engineer" |
| 10 | `done` | it just finished its last activity (transient, 4 s) | `step.completed` or `run.completed`, with no other activity left | a short nod, a check mark | ✓ "Done · 3 steps" |
| 11 | `idle` | nothing in scope | — | seated, slow breathing | "Idle" |

**Precedence:** the table order, 1 first. When an agent has several activities (the analyst often runs desks in
parallel), the state is the highest one, a counter shows "×3", and the monitors light one per running step. The agent
sheet lists every activity.

| Flag | From | Badge |
|---|---|---|
| `degraded:<name>` | `step.degraded` (for the rest of the run) | status-serious, "~" icon, the degradation name (e.g. `unreviewed_output_banner`) |
| `retrying n/m` | `step.retry`, until the next `step.started` | "↻ retry 2/3" |
| `provider_degraded` | `service.degraded` for the provider bound to its current activity | "~ Claude API degraded" |
| `check_failed` / `check_warned` | `check.fail` / `check.warn` on its step (count, plus a 3 s flag) | trap icon or warning icon with the check id |
| `injection_suspect` | `security.injection_suspect` on its step | trap icon, "suspicious text ignored" |

**Status colours** (`--status-good`, `-warning`, `-serious`, `-critical`) appear only on badges, always with an icon and
a label: `waiting_owner` is warning, `blocked` critical, `degraded` serious and `done` good. The other states use ink
icons.

**Runs** are not coloured, because colour belongs to the agents. Each active run in scope gets a **tag letter** (A, B,
C …) in the order of its `run.created`, shown with its title in the scope chips and on every activity. A single-run
scope (Run → Studio) shows the run's title instead.

## 5. Event → presence mapping

The projector consumes `core.events` rows (`id, run_id, seq, ts, kind, step_id, attempt, actor, data`) together with
each run's current plan revision (steps with `agent`, `kind`, `desk`, `title`, `depends_on`, `inputs`, `outputs`).

| Event kind | Effect |
|---|---|
| `run.created` | envelope transient (door → intake); intake activity "Reading the request", `thinking` |
| `run.classified` | intake `done`. T0: intake keeps "Answering", `thinking`, until the run ends. T1: no planner, and the compiled step's agent gets a handoff from intake. T2/T3: handoff intake → planner, and the planner starts "Drafting the plan" |
| `run.planned` · `plan.revision_proposed` · `plan.revision_applied` | the planner's phase ends; the DAG board redraws from the new revision; the projector reloads that run's plan view |
| `plan.locked` | a lock icon on the DAG board, transient |
| `plan.deviation` | a note on the agent's activity; the gate that follows sets `waiting_owner` |
| `gate.opened` | the gate's agent becomes `waiting_owner` with reason `gate:<kind>`, and "You" gains a count. Which agent: the gated step's agent; the planner for plan and phase gates; the reporter for `review` gates on deliverables |
| `gate.decided` · `gate.expired` | that activity is cleared; a stamp on "You" (approve ✓, reject ✕, expired "default: reject"), 1.5 s |
| `question.asked` | the asking agent (`actor` = `agent:<id>`, else the step's agent) becomes `waiting_owner` with reason `question` |
| `question.answered` · `question.defaulted` | that activity is cleared |
| `step.ready` | the step's agent becomes `queued`; for each input bound to `<step_id>.<output>` produced by another agent, a **handoff** transient from that agent with the artifact kind (a service producer hands off from its station) |
| `step.started` | `thinking` for kinds `agent_task` and `knowledge`; `working` for `tool`, `map` and `reduce`; `reviewing` for the critic, with targets = the producers of the step's inputs. `attempt` is shown |
| `tool.call` | the step goes to `working` with the tool name; station effects by tool (`sandbox.exec.*` → kernels, `noetrix.*` → vault, `argus.research` / `web.*` → window, an L3 tool → outbox flag) |
| `tool.result` | back to `thinking` for agent steps; the station returns to idle when no call is open |
| `llm.call` | updates the served model shown in the bubble; the state does not change |
| `step.progress` | the activity's note (≤ 140 characters) appears in the bubble |
| `step.completed` | the activity ends; an artifact token for each output (by kind) appears on the desk, showing the last five; `done` if nothing else is active |
| `step.failed` | `blocked` with the error class |
| `step.retry` | flag `retrying` |
| `step.degraded` | flag `degraded:<name>`; the run's banner list gains the name |
| `step.skipped` · `step.cancelled` | the activity ends silently; the sheet keeps a row |
| `critic.verdict` | a stamp over the desk under review for 3 s: ✓ pass, ! flags, "✂ n numbers cut" |
| `check.pass` · `check.warn` · `check.fail` | warn and fail flag the step's agent |
| `knowledge.route_decided` | the researcher turns to the vault (Noetrix) or the window (ARGUS or web) |
| `knowledge.evidence_added` | the vault glows; an EvidenceBundle token appears on the researcher's desk |
| `knowledge.conflict` | a trap icon on the researcher: "conflict between sources" |
| `knowledge.argus_progress` | the window sign shows the stage |
| `artifact.registered` | a desk token by kind |
| `artifact.published` | a **delivery** transient: reporter → outbox → "You" (2.4 s) |
| `budget.warning_80` · `budget.exhausted` | ledger meter warning or critical; agent states follow from the run and step events that come after |
| `eta.updated` | the clock |
| `sandbox.kernel_started` · `queued` · `oom` · `timeout` · `reaped` · `egress` | kernel columns; OOM and timeout show one red pulse, never a strobe |
| `service.degraded` · `service.recovered` | the station overlay (Noetrix → vault, ARGUS → window, sandboxd → rack); an engine provider → `provider_degraded` flags plus a header chip |
| `run.paused` · `run.paused_quota` · `run.resumed` | `paused` for every agent with an activity in the run; on resume, states are derived again |
| `run.completed` | that run's activities end; every agent that took part shows `done`; the toast "Run A delivered" (`aria-live`) |
| `run.failed` · `run.cancelled` | that run's activities end; its `blocked` agents return to idle after 6 s; the run chip keeps the status |
| `run.forked` | the new run gets its tag |
| `run.started` · `run.draining` · `budget.reserved` · `security.*` (other than above) | no visual effect |
| unknown kind | ignored and counted (`studio_unknown_kinds`), so new kinds never break the view |

**Waiting targets.** An agent in `waiting` points at the agents (or stations, for service steps) whose steps feed its
pending steps directly (`depends_on` and input sources) and are not yet completed.

## 6. Presence projector (backend contract)

The package is `src/ds_agents/studio/`: `models.py` (pydantic, `frozen=True, extra="forbid"`), `projector.py` (pure)
and `service.py` (the api-side cache and listener). The contracts are frozen in `docs/contracts/M7.md`.

```python
PresenceState = Literal["waiting_owner", "blocked", "paused", "handing_off", "reviewing", "working",
                        "thinking", "queued", "waiting", "done", "idle"]          # precedence order
StationId = Literal["door", "dag_board", "vault", "window", "kernels", "ledger", "clock", "outbox", "owner"]

class Activity(Frozen):
    run_id: str
    run_tag: str                          # "A", "B" … within the scope; the title in single-run scope
    step_id: str | None                   # None for run phases (classify, plan draft)
    title: str                            # Step.title or the phase label
    state: PresenceState
    since: datetime                       # ts of the event that entered this state (database clock)
    desk: str | None = None               # Step.desk, e.g. "analyst.stats"
    tool: str | None = None               # the open tool call
    model: str | None = None              # served model of the step's latest llm.call
    note: str | None = None               # latest step.progress note (≤ 140)
    attempt: int = 1
    reason: str | None = None             # gate:<kind> | question | by_owner | quota | <error class>
    gate_id: str | None = None
    targets: tuple[str, ...] = ()         # agents or stations: under review / waited for / receiving
    eta_p50_s: float | None = None
    eta_p80_s: float | None = None

class Flag(Frozen):
    kind: Literal["degraded", "retrying", "provider_degraded", "check_failed", "check_warned", "injection_suspect"]
    label: str
    run_id: str | None
    step_id: str | None
    since: datetime

class ArtifactChip(Frozen):
    alias: str                            # art:// alias
    kind: ArtifactKind
    run_tag: str

class AgentPresence(Frozen):
    agent: AgentId
    state: PresenceState                  # highest precedence over activities, else "idle"
    since: datetime
    activities: tuple[Activity, ...]      # precedence order, then since
    flags: tuple[Flag, ...]
    desk: tuple[ArtifactChip, ...]        # the last five artifacts it registered in scope

class Transient(Frozen):
    id: str                               # f"{event_id}:{n}", deterministic
    kind: Literal["handoff", "verdict", "delivery", "gate_decided", "envelope", "check_flag"]
    run_id: str
    source: str | None                    # AgentId or StationId
    target: str | None
    artifact_kinds: tuple[ArtifactKind, ...] = ()
    label: str
    at: datetime
    duration_ms: int

class StationState(Frozen):
    station: StationId
    state: Literal["idle", "busy", "attention", "degraded", "down"]
    label: str                            # e.g. "Kernels 2/4", "ARGUS · judging", "$0.84 / $3.00"
    detail: dict[str, Json] = {}          # kernels [{id, state, egress_host?}], ledger {used, cap}, clock {p50_s, p80_s, owner_wait}

class RunChip(Frozen):
    run_id: str
    tag: str
    title: str
    status: str
    tier: Tier
    eta_p50_s: float | None
    eta_p80_s: float | None
    usd: float
    cap_usd: float | None

class StudioSnapshot(Frozen):
    v: Literal[1] = 1
    at: datetime                          # the projection instant (database clock)
    cursor: int                           # the highest core.events.id folded
    scope: StudioScope                    # {run_id: str | None, project: str | None}
    agents: tuple[AgentPresence, ...]     # all seven, catalogue order
    stations: tuple[StationState, ...]
    transients: tuple[Transient, ...]     # those active at `at`
    runs: tuple[RunChip, ...]
    banners: tuple[str, ...]              # named degradations in scope
```

**Pure core.**

```python
def fold(state: StudioState, event: EventRow, plans: PlanIndex) -> tuple[StudioState, tuple[Delta, ...]]: ...
def snapshot(state: StudioState, at: datetime, scope: StudioScope) -> StudioSnapshot: ...
def project(events: Iterable[EventRow], plans: PlanIndex, at: datetime, scope: StudioScope) -> StudioSnapshot: ...
```

**Invariants**, each with a test:

| # | Invariant |
|---|---|
| P1 | **Determinism:** `project(E, at)` equals the live fold's snapshot at `at` for any chunking of `E` |
| P2 | **Idempotence:** folding an event id a second time is a no-op (redelivery after a reconnect) |
| P3 | **Order:** events apply in `(run_id, seq)` order; the cursor is the highest `core.events.id` folded |
| P4 | **Precedence:** an agent's state is the highest-precedence state among its activities, else `idle` |
| P5 | **Transients:** a transient is in a snapshot exactly when `at ∈ [t, t + duration)`; the `done` window works the same way |
| P6 | **Allow-list:** the only text that passes from events is step titles, notes (≤ 140), tool names, served model names, artifact aliases and kinds, gate kinds, degradation names and check ids. No prompt, row, tool argument or output ever appears |
| P7 | **Totality:** every kind in `events/kinds.py` has a mapping, even if the mapping is "ignore"; adding a kind without one fails a test |
| P8 | **No clock:** the projector never reads the wall clock. The api passes `at` from the database clock, using an offset sampled every 60 s |

**Service** (inside `api`, which already listens to `NOTIFY run_events` for the SSE stream):

- **Start:** folds the events of every non-terminal run, plus runs that ended in the last 10 minutes. Memory is bounded
  by dropping a run 10 minutes after it ends.
- **Updates:** on each `NOTIFY`, reads `core.events WHERE id > cursor` and folds them, so a payload is only a hint. It
  pushes deltas to studio subscribers.
- **Replay:** rebuilt on demand by folding one run's events, cached by `(run_id, last_seq)`.

## 7. API

All routes follow [TRD §Mini App API](TRD.md#mini-app-api): the same authentication, error envelope and stream
protocol.

| Route | Returns |
|---|---|
| `GET /api/studio?run=&project=` | a `StudioSnapshot` |
| `GET /api/studio/stream?run=&project=` | **SSE**: `id: <events.id>`; `event: snapshot` first (and after a gap), then `presence` (an `AgentPresence`), `station`, `transient`, `run` and `banner` deltas; `: hb` every 15 s; recycled after 30 min; `Last-Event-ID` resumes from the in-memory window, else a fresh `snapshot` |
| `GET /api/runs/:id/studio/timeline?from=&to=` | `{start, end, keyframes: [{at, cursor, agents (changed only), stations, transients}]}` for replay |

- **Polling fallback:** `GET /api/studio?after=<cursor>` every 2 s, used after three failed reconnects or behind a quick
  tunnel. The client applies the same diffs.
- **Telegram `/team`:** the gateway calls `snapshot(scope = all)` from the same library and sends one line per agent
  (state glyph, agent, state label, run tag, step title of at most 40 characters) and an "Open studio" `web_app`
  button to `#/studio`.

## 8. Client

**Routes.** `#/studio` (view switch: Studio · Roster · List), `#/studio/agent/:agent` (focus plus sheet) and the Run tab
`#/run/:id?tab=studio` (scoped to that run, with replay controls once the run has finished).

**Files** (M7-10, M7-11):

- `static/views/studio.js`: the route
- `static/studio/scene/`: renderer, room, characters, rig, choreography, theme bridge, quality tiers, 2D fallback
- `static/studio/ui/`: roster, sheet, list, strip, replay
- `static/studio/vendor/`: `three.min.js`, `LICENSE`, `README.md`

**Three.js.**

- **Vendoring:** a pinned release, re-checked at implementation. r186.1 (2026-09-24) is current as of this design;
  r187.0 shipped on 2026-10-30. The npm `build/` folder ships unminified `three.module.js` (663 KB) and `three.core.js`
  (1.46 MB). M7-10 bundles only the classes the studio imports into one `static/studio/vendor/three.min.js` with
  esbuild. The tarball's npm integrity hash is recorded in `vendor/README.md`. Minified, the two whole files measure
  194 KB gzip; the tree-shaken bundle should be smaller.
- **CSP:** it stays exactly as in [TRD §Security](TRD.md#security). Nothing is loaded at runtime from a CDN; there is no
  `eval` and no inline script. WebGL shaders need no CSP grant.
- **Assets:** no Draco or meshopt decoders, because they need `wasm-unsafe-eval`. glTF assets in v2 use
  `KHR_mesh_quantization`, which needs no decoder.

**Characters (v1, procedural).**

- **Construction:** built in code from capsules, spheres and boxes: hips, torso, head, two-segment arms and legs, a role
  prop, neutral eye dots. The torso is the identity colour; the rest is neutral ink tones.
- **Size:** under 25 KB of code for the whole cast, with no textures.
- **Poses:** a target set of joint rotations per state, with small looping oscillations (breathing, typing, swaying).
  Transitions blend with exponential smoothing over about 300 ms.
- **Walking:** along the aisle loop at 1.4 units/s. A path longer than 2.5 s fades out and in instead.
- **v2:** CC0 glTF characters, once the owner has given feedback on v1. Each asset's licence is verified and recorded,
  and the whole cast stays within 300 KB.

**Camera and input.**

- **Spectator mode.** The room opens on a three-quarter view (35° field of view) that frames it. Drag rotates the
  camera around the room, pinch or the wheel zooms (4–40 units), and two fingers or a right-drag pans. Rotation is
  limited to the room's open, cut-away sides (azimuth −0.35 to 1.55 rad, polar 0.15 to 1.2 rad), so the camera never
  ends up behind a wall or under the floor. Double-tap or *Reset view* returns to the framed view; focusing an agent
  eases the camera to it over `--t-slow`. A drag never counts as a tap, and dragging never selects label text.
- While the studio is open, the Mini App calls `Telegram.WebApp.disableVerticalSwipes()` (Bot API 7.7) so a drag does
  not close the app. It re-enables swipes on leave.
- **Hit testing:** a tap picks the nearest agent or station anchor in screen space within 28 px (a target of at least
  44 px), with no raycasting.

**Labels and bubbles** are DOM elements positioned each frame from projected anchors, not WebGL text, so they stay
crisp, accessible and in the ink tokens.

- **Name tags:** always visible, as an identity dot plus the name, at least 13 px on an opaque panel chip with a
  shadow (state chips and notes at least 12.5 px), so they stay readable over any part of the room.
- **State chips:** shown for agents that are not idle.
- **Note bubbles:** shown for the focused agent, and for `waiting_owner` and `blocked`.
- **Text:** inserted with `textContent`.

**One WebGL context.** The Studio renders into the stage rectangle. The Roster renders seven scissored viewports, one
camera per agent, from the same renderer and scene, plus the Services tile.

**Theme bridge.**

- **Tokens read:** `--ground`, `--panel`, `--panel-2`, `--sunk`, `--line`, `--ink*`, `--c1` to `--c7`, `--status-*`
  and `--accent`.
- **When:** at start, and again on Telegram `themeChanged` or a `data-theme` change. The materials update in place,
  with no reload.

**Quality tiers**, chosen at start and stepped down when the first second of frames has a p90 over 24 ms. The owner can
override the tier in Settings.

| Tier | Pixel ratio | Shadows | Frame cap | Motion |
|---|---|---|---|---|
| high | ≤ 2 | one soft directional shadow map (1024) | 60 | full |
| medium | ≤ 1.5 | blob shadows | 60 | full |
| low | 1 | blob shadows | 30 | moves fade instead of walking; no arcs |
| 2d | — | — | — | SVG plan of the same room, the same icons and labels |

- **Start tier:** `2d` without WebGL; `low` under `prefers-reduced-motion`; `medium` when `hardwareConcurrency` ≤ 4 or
  `deviceMemory` ≤ 4; `high` otherwise.

**Render loop.**

- **On demand:** a frame is drawn only while something moves (a transition, a transient, a walk, or idle breathing at
  30 fps).
- **Stops:** on `visibilitychange` (hidden) and on Telegram `deactivated` (Bot API 8.0). Resumes on `activated`.
- **Leaving the route:** geometries and materials are disposed after 2 minutes away.

**The agent sheet** (a bottom sheet on phones, a side panel on desktop) shows:

- name, identity dot, state chip and how long it has lasted;
- every activity: title, run tag, desk, tool, model, note, attempt and its ETA band;
- flags;
- desk artifacts as chips that open the artifact viewer;
- the last eight events;
- buttons: *Open step*, *Open gate*.

**MainButton.** "Review gate" for a focused agent in `waiting_owner`. With no agent focused, "Review 1 gate" opens the
oldest open gate when one exists; otherwise the button is hidden.

**Roster.**

- **Layout:** two columns of eight tiles, the seven agents in catalogue order (fixed, never sorted by state) plus
  Services.
- **Each tile:** the live 3D figure (a 2D glyph in the low and 2d tiers), name, state chip, activity line, run tag and a
  mini ETA band.

**Home strip.** Seven flat SVG avatars with state icons and "3 working · 1 needs you"; no WebGL on Home. Tap → `#/studio`.

**Replay** (Run → Studio once the run has finished):

- **Controls:** play and pause; speeds 1×, 10×, 60× and 600×; a scrubber with event ticks (gates and failures marked);
  "next gate" and "next failure".
- **Header:** "Replay · 14:02:31" instead of the live dot.
- **Speed:** transients keep their real-time duration and are shortened when the next change comes sooner. Above 60×
  only gates, verdicts and failures are animated.

## 9. Choreography

| Moment | Sequence | Reduced motion |
|---|---|---|
| **Envelope** | the door opens, an envelope glides to the intake tray (1.2 s), intake looks up | an envelope icon on the tray |
| **Handoff** | the producer stands and turns; the parcel leaves its hand on an arc 1.2 units high (1.2 s, ease in-out); the receiver reaches out. The parcel shape follows the artifact kind (box: Table, DataProfile, DQReport; sheet: ReportMD, Spec, MethodChoice, CriticVerdict; card: Chart; ring binder: Notebook; diamond: EvidenceBundle; roll: ERD, DDL; sphere: Model, Forecast, TestResult, CausalEstimate). Several inputs are staggered 250 ms apart | the parcel appears on the receiver's desk |
| **Review** | the critic steps off the dais, follows the aisle to the desk's side slot and leans in with the magnifier; on `critic.verdict` the stamp lands; the critic walks back | the critic's chip moves to the target's label |
| **Gate** | the agent walks to "You", raises the card and faces the camera; on the decision the card flips (✓ or ✕) and it walks back | the card icon appears at "You" |
| **Delivery** | the reporter's page stack lifts into the outbox; the flag rises; the parcel slides to "You" (2.4 s) | an outbox badge |
| **Failure** | slump; for an OOM, one red pulse on the kernel column | badge only |
| **Pause** | the head lowers onto the arms | badge only |
| **Done** | a nod and a check mark (4 s) | the check mark |

- **Walking:** an agent finishes the walk it started unless a higher-precedence state arrives, in which case it
  re-routes. Each agent walks one path at a time, and parcels never wait for walkers.
- **Queueing at "You":** waiting agents take three slots; a fourth shows "+1".
- **Gates during a review:** a gate opening during a review leaves the critic where it is, because the gate belongs to
  the gated step's agent.

## 10. Accessibility

- **List view and live region:** the List view is the accessible equivalent. A polite `aria-live` region announces only
  three things: an agent starts waiting for the owner, an agent becomes blocked, a run is delivered. It waits 2 s
  between updates and makes at most one announcement every 5 s.
- **Screen readers and keyboard:**
  - The canvas is `aria-hidden`; the DOM labels and tiles carry the meaning, e.g. "Analyst, working: running a cell,
    run A, for 2 minutes".
  - Arrow keys move between agents, Enter opens the sheet and Esc closes it.
- **Motion:** respects `prefers-reduced-motion` (see [§9](#9-choreography)). Nothing flashes more than three times a
  second (WCAG 2.3.1); kernel lights blink at 2 Hz or less, and the OOM pulse fires once.
- **Contrast and targets:** labels use ink tokens on panel surfaces (WCAG AA in every theme); touch targets are at
  least 44 px.

## 11. Performance and privacy

| Budget | Target |
|---|---|
| Studio JS, excluding three | ≤ 60 KB gzip, lazy-loaded with the route |
| three (tree-shaken bundle) | ≤ 160 KB gzip, cached immutably |
| First frame after opening the route | ≤ 1.0 s warm, ≤ 2.5 s cold through the tunnel, on a mid-range phone |
| Frame time | p95 ≤ 16 ms (high/medium), ≤ 33 ms (low) |
| Scene | ≤ 60 draw calls, ≤ 40 k triangles, no textures in v1 |
| Stream | a delta ≤ 2 KB; a snapshot ≤ 24 KB for three active runs |
| Battery | no frames while nothing moves; none while hidden or `deactivated` |

**Privacy.** Presence carries only the allow-listed fields (P6). It uses the same owner-only authentication as every
`/api/*` route, loads no third-party assets and leaves the CSP unchanged. `data_policy` is not affected, because no
presence field ever reaches a model.

## 12. Tests

- **Projector** (hermetic, M7-8):
  - Golden snapshots over recorded event logs:
    - a T0 question
    - a T1 step
    - a T2 A/B test with plan gate, critic passes and delivery
    - a step that retries and then fails
    - a quota pause and resume
    - Noetrix degraded mid-run
    - an L3 gate through the outbox
    - two concurrent runs
  - P1–P8 as property tests: seeded random chunking and duplicate redelivery, plus a kinds-coverage test.
- **API** (M7-9):
  - snapshot schema;
  - SSE resume by `Last-Event-ID` inside and outside the window;
  - applying stream deltas to snapshot *n* gives snapshot *n + 1*;
  - polling equivalence;
  - `/team` rendering.
- **Client** (M7-10, M7-11), Playwright with WebGL through SwiftShader:
  - **Rendering:** the route renders the fixtures; with WebGL disabled it falls back to 2D; reduced motion is respected.
  - **Accessibility:** axe is clean; the List equals the snapshot.
  - **Hygiene:** no console errors; the CSP header is present.
  - **Visual baselines:** screenshots at 390×844 in ledger, dark and one Noetrix theme.
  - **Performance:** frame-time p95 under the budget at 4× CPU throttle on the busy fixture.
  - **Memory:** entering and leaving the route ten times leaves `renderer.info` stable.
- **Live acceptance (M7)**, during a live T2 run on the phone:

| # | Check | Pass |
|---|---|---|
| 1 | the plan gate opens | the planner is at "You" within 2 s and the MainButton reads "Review gate" |
| 2 | a sandbox cell runs | the agent is `working` and a kernel column is lit |
| 3 | `critic.results` | the critic walks to the analyst; the verdict stamp matches the Critic tab |
| 4 | the report is published | the reporter delivers through the outbox to "You" |
| 5 | stop `cloudflared` for 20 s | the "Live view paused" banner appears; motion stops; it recovers on reconnect |
| 6 | replay the finished run | every state at five chosen instants matches the run timeline |

## 13. Work packages (M7)

These follow the plan's WP schema ([`IMPLEMENTATION_PLAN.md` §M7](IMPLEMENTATION_PLAN.md#m7--mini-app-v1)), with owned
paths disjoint from M7-1…M7-7.

| WP | Title | Kind | Owned paths | Depends on |
|---|---|---|---|---|
| M7-8 | Presence projector: models, pure fold, snapshot, service | backend | `src/ds_agents/studio/**`, `tests/studio/**` | M1 (Plan IR), M2/M3 (event kinds) |
| M7-9 | Studio API (snapshot, presence SSE, timeline) and `/team` | backend | `src/ds_agents/api/studio.py`, `src/ds_agents/gateway/team.py`, `tests/api/test_studio_api.py`, `tests/gateway/test_team.py` | M7-1, M7-3, M7-8 |
| M7-10 | Studio scene: vendored three, room, procedural cast, rig, choreography, theme bridge, quality tiers, 2D fallback | frontend | `src/ds_agents/api/static/studio/scene/**`, `src/ds_agents/api/static/studio/vendor/**` | M7-4 (it can start against the fixture snapshots) |
| M7-11 | Studio views: route, Roster, List, agent sheet, Home strip, replay, UI tests | frontend | `src/ds_agents/api/static/views/studio.js`, `src/ds_agents/api/static/studio/ui/**`, `tests/ui/test_studio_ui.py` | M7-9, M7-10 |

**Integration points**, frozen in `docs/contracts/M7.md`:

- the route table entries `#/studio` and `#/studio/agent/:agent` (M7-4, `app.js`);
- Home mounting the strip with `mountPresenceStrip(el)` (M7-5a, `home.js`);
- the Run *Studio* tab calling `mountStudio(el, {run})` (M7-5a, `run.js`).

## 14. Prototype

[`mockups/agent-studio.html`](mockups/agent-studio.html) is a single page using three r186.1 from jsDelivr.

- **Script:** run A, a checkout A/B test with a plan gate, critic reviews and a delivery, and run B, a weekly revenue
  forecast with an OOM and a retry. The events are folded by a JS port of §5.
- **Views:** Studio, Roster and List, plus the event log being folded.
- **Controls:** play, pause, speed and scrub; light and dark; a "drop connection" switch that shows the stale state.
- **Data:** example data only.

The production client follows §8, not the prototype's code.

## 14a. Design references (owner, 2026-11-10)

The owner pointed at three references for the Studio's look and motion. They inform M7-10 and M7-11; none is copied.

| Reference | What to take | Status |
|---|---|---|
| x.com/0xRafy/status/2117722379514200479 (video) | the owner's favourite: a zoomed-out view of the whole agent workspace, every agent visible at once | not yet viewed (x.com video); M7-10 starts by viewing it |
| x.com/0xRafy/status/2117294167135010985 (video) | an animated Telegram Mini App agent workspace, closer in | not yet viewed |
| github.com/iamlukethedev/Hermes3D (MIT) | an open-source 3D engine for Hermes agents: scene, agent rigs, how events drive motion | licence verified MIT on 2026-11-10; code not read yet |
| github.com/oslook/hermes-desktop-plugin-office-3d (MIT) | an isometric office where each profile is a person at a desk, with live session, token and cost stats | licence verified MIT on 2026-11-10; code not read yet |

Rules for using them:
- Take ideas (camera framing, isometric layout, desk metaphor, live stats on a desk), not assets or a recognisable look.
  Any code or asset that is copied keeps its MIT notice in `static/studio/vendor/` and is listed in the licence file.
- The zoomed-out framing becomes the Studio's default camera; §3's room and §9's choreography stay the source of truth.
- Live stats on a desk come only from the presence projector (§6) and the budget ledger, never from the client guessing.
- M7-10 records what it took from each reference in its WP report.

## 15. Open questions

| Question | Decided by |
|---|---|
| glTF characters (v2) or keep the procedural cast | the owner's feedback after M7, then an ADR |
| Does the projector move out of `api` into a `studio` worker when the control plane moves to a VPS (D19 Stage 2)? | load measured at Stage 2 |
| WebGL in Telegram Desktop's WebView on Windows | the M7 live check on three clients; 2D fallback meanwhile |
