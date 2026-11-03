# Mini App app flow

> Screens, navigation, and the flows between the Telegram chat and the console. Visual rules are in
> [`CONSOLE_UX_BRIEF.md`](CONSOLE_UX_BRIEF.md); the API and event contracts in [`TRD.md`](TRD.md).
> The app is a port of the ARGUS console (hash router, `views/*.js`, `api.js`, `auth.js`, arsenal
> kit, Noetrix themes) served by the `api` service at `:8790` behind the tunnel.

## 1. Entry points

| Entry | Lands on | Mechanism |
|---|---|---|
| Chat **menu button** ("DS Agents") | `#/` Home | `setChatMenuButton(web_app=<public URL>)`, re-registered whenever the URL changes |
| **"Open in console"** on any card | the card's object: `#/run/<id>`, `#/run/<id>/gate/<gate>`, `#/artifact/<ref>` | inline `web_app` button with the hash in the URL |
| Telegram **Settings** button | `#/settings` | `SettingsButton.onClick` |
| Desktop browser | `http://127.0.0.1:8790/` | dev mode signs a local `initData` (ARGUS `scripts/webapp_dev_url.py`) |

## 2. Route map

```mermaid
flowchart TB
  HOME["#/ Home<br/>active runs, waiting gates, spend, health"]
  NEW["#/new New request"]
  RUNS["#/runs Runs"]
  RUN["#/run/:id Run<br/>tabs: Overview · Plan · Steps · Data · Artifacts · Evidence · Critic · Studio · Events · Cost"]
  GATE["#/run/:id/gate/:gid<br/>Plan gate · Approval · Question"]
  STEP["#/run/:id/step/:sid<br/>step drawer"]
  ART["#/artifact/:ref<br/>table · figure · notebook · report · model card · ERD"]
  EVB["#/evidence/:bundle"]
  PROJS["#/projects"]
  PROJ["#/project/:slug<br/>overview · data · runs · decisions · ERD · memory"]
  CB["#/cookbooks → #/cookbook/:id"]
  ENG["#/engines"]
  OPS["#/ops"]
  SET["#/settings"]
  STUDIO["#/studio Agent Studio<br/>Studio · Roster · List"]
  RECIPES["#/recipes Recipe Book<br/>browse · search · Use"]
  HOOKS["#/hooks your automations"]
  AGENT["#/studio/agent/:agent<br/>agent sheet"]
  HOME --> NEW & RUNS & PROJS & OPS
  HOME -->|presence strip| STUDIO
  STUDIO --> AGENT
  AGENT -->|open step| STEP
  AGENT -->|review gate| GATE
  RUN -->|Studio tab| STUDIO
  HOME --> RECIPES
  RECIPES -->|Use this recipe: prefilled| NEW
  SET --> HOOKS
  HOME -->|waiting gate badge| GATE
  NEW -->|submit| RUN
  RUNS --> RUN
  RUN --> GATE & STEP & ART & EVB
  STEP --> ART
  ART -->|tap a number| STEP
  EVB -->|tap-to-verify| ART
  PROJS --> PROJ --> RUN
  PROJ --> ART
  CB -->|compile preview| NEW
```

Navigation rules: Telegram `BackButton` shows on every route except `#/` and calls `history.back()`
(falling back to `#/`); a new route scrolls to top, a refresh keeps the place (ARGUS `app.js`); a
view still loading when a newer route arrives is discarded (route sequence counter).

## 3. Key flows

### F1 — Open and sign in

```mermaid
sequenceDiagram
  participant U as Owner
  participant TG as Telegram WebView
  participant API as api service
  U->>TG: tap menu button
  TG->>API: GET / (index.html, static)
  TG->>API: POST /api/session  [Authorization: tma initData]
  API->>API: HMAC check, auth_date ≤ max age, user == allowed id
  API-->>TG: {token, expires_at}  (12 h, kept in memory only)
  TG->>API: GET /api/me  [Authorization: Bearer token]
  API-->>TG: {user, appearance, health, waiting_gates}
  TG->>TG: apply theme, render Home, open live stream (Bearer)
```

Every call after `POST /api/session`, the stream included, sends the session token: `initData` expires after
3,600 s, and a console on Telegram Desktop stays open longer (TRD Mini App API). Failure states: `expired` → "Session expired — reopen from the menu button"; `wrong_user` → "This
console belongs to someone else"; network → the Connection panel with retry.

### F2 — New request (console) with a dry run

1. `#/new`: request text, attachments (resumable chunked upload), project picker, optional tier.
2. As the owner types (debounced), `POST /api/requests/dry_run` returns `{tier, confidence,
   cookbooks, missing_params, estimate: {usd_p50, usd_p80, eta_p50_s, eta_p80_s}, data_policy}`:
   shown as "T2 · `ml.tabular_classification` · ~$1.40 · ~25 min (prior)".
3. MainButton **Start** → `POST /api/runs` → navigate to `#/run/<id>`; the chat receives the progress card.

### F3 — Plan gate (from chat or console)

```mermaid
sequenceDiagram
  participant O as Owner
  participant C as Chat card
  participant M as Mini App
  participant API as api
  participant E as run engine
  E->>API: gate.opened(plan, revision 1)
  API-->>C: plan gate card (Approve · Edit · Reject · Open plan)
  O->>M: Open plan → #/run/:id/gate/:gid
  M->>API: GET /api/runs/:id/plan?revision=1 (+ diff, critic notes, pre-registration)
  alt approve
    O->>M: MainButton "Approve plan"
    M->>API: POST /api/gates/:gid {action: approve}
    API->>E: commands row → run re-enqueued
  else edit
    O->>M: method alternative / parameter / feedback text
    M->>API: POST /api/gates/:gid {action: edit, changes, feedback}
    E-->>M: plan revision 2 + diff → back to the gate
  else reject
    M->>API: POST /api/gates/:gid {action: reject, reason}
  end
```

Either surface can answer; the other updates (the card is edited to "Approved in console ✓").
Auto-approval within policy shows as an event, never silently.

### F4 — Watching a run

- Overview tab: page head (kicker `RUN · T2 · project`), KPI row (ETA band, budget meter, steps
  done/total, checks pass/warn/fail), DAG (phone: depth-grouped list), live timeline.
- Live updates: `GET /api/runs/:id/stream` (fetch stream, `Last-Event-ID`) → events by `seq`;
  fallback `GET /api/runs/:id/events?after=<seq>` every 2 s.
- Tap a step → `#/run/:id/step/:sid` (drawer/bottom sheet): inputs/outputs, calls with cost, checks,
  notebook cells, events. Actions: **Retry step**, **Fork from here** (→ new run, parameters
  editable, upstream artifacts reused by hash).

### F4b — Watching the team (Agent Studio)

Full design in [`AGENT_STUDIO.md`](AGENT_STUDIO.md).

1. Home's presence strip ("3 working · 1 needs you"), `/team` in chat or the Run tab *Studio* opens `#/studio`
   (all active runs) or the studio scoped to one run.
2. `GET /api/studio` draws the room at once; `GET /api/studio/stream` (fetch stream, `Last-Event-ID`) moves the
   characters as events arrive; polling `GET /api/studio?after=<cursor>` every 2 s is the fallback.
3. The segmented control switches **Studio** (shared room), **Roster** (each agent in its own tile) and **List**
   (text). Run chips filter the room to one run; each activity carries its run tag (A, B, …).
4. Tap an agent → `#/studio/agent/:agent`: the camera eases to its desk and the sheet lists its activities, flags,
   desk artifacts and last events, with **Open step** and **Open gate**. MainButton **Review gate** when that agent
   waits for the owner; with nothing focused, **Review 1 gate** opens the oldest open gate.
5. Stream lost → the room desaturates and freezes under "Live view paused — reconnecting"; it resumes from the cursor.
6. A finished run's *Studio* tab replays its event log (1×–600×, scrubber, next gate / next failure).

### F5 — Answering a question card

The run raised `question.asked` with batched questions + defaults → chat card and
`#/run/:id/gate/:gid` (kind `question`) → MainButton **Send answers** → `POST /api/gates/:gid
{action: answer, answers}`. Timeout policy (stated on the card): defaults are applied after the
configured wait, recorded as `question.defaulted`.

### F6 — Verify a number or a citation

- In the report reader, numbers carry `[a:<artifact>#<cell>]` chips and citations `[n]`.
- Tap a number → popover: value, the notebook cell that computed it, its output excerpt, the check
  results → "Open cell" (`#/run/:id/step/:sid?tab=notebook&cell=…`).
- Tap a citation → popover: verbatim quote (Fraunces italic), locator (file p. 12 / URL), provenance,
  credibility, route → "Open evidence bundle".

### F7 — Artifacts

`#/artifact/<ref>` chooses the viewer by `kind`: **Table** (schema, column stats, 50 masked rows
from a server-side DuckDB preview; data policy applies), **Figure** (PNG + interactive spec with
table toggle), **Notebook** (sanitised HTML), **Report**, **Model card**, **ERD** (SVG + DDL).
Actions: **Send to chat**, **Download**, **Pin to project memory**.

### F8 — Cancel, continue, fork

- Cancel (card or console, confirm dialog) → `run.draining` → the current step finishes, state is kept.
- Continue → `POST /api/runs/:id/continue` → re-enqueued from the next ready step.
- Fork → `POST /api/runs/:id/fork {at_step, params}` → a new run linked to the source.

### F9 — Engines and settings

`#/engines` (ARGUS screen ported): active profile, per-tier models, per-role overrides, judge-diversity
warning, provider health, data-policy constraints → `PUT /api/engines` (validated before it applies).
`#/settings`: appearance, auto-approve thresholds, budgets and caps, notification verbosity, default
data policy, question timeout.

## 4. Screens

| Screen | Purpose | Data | Primary action (MainButton) | Other actions |
|---|---|---|---|---|
| **Home** `#/` | what needs me now | `/api/home`: active runs, waiting gates/questions, spend today vs cap, health strip, presence strip (`/api/studio`) | — | open run, open gate, open studio |
| **New** `#/new` | start work | dry run as you type | **Start** | attach, choose project/tier |
| **Runs** `#/runs` | history | `/api/runs?filter=` | — | filter by status/tier/project |
| **Run** `#/run/:id` | one run | `/api/runs/:id`, stream | context-dependent: **Approve plan** when a gate waits | cancel, continue, fork, send results |
| **Studio** `#/studio` (+ `/agent/:agent`) | who is doing what, now | `/api/studio`, studio stream (timeline for replay) | **Review gate** when an agent waits for the owner, else hidden | switch Studio/Roster/List, filter by run, open step, replay |
| **Recipes** `#/recipes` (+ `/:id`) | how to ask the crew | `/api/recipes` | **Use this recipe** (→ `#/new` prefilled) | search, filter by area and fit |
| **Hooks** `#/hooks` | automations | `/api/hooks` | **Save** | pause, delete, see firings |
| **Gate** `#/run/:id/gate/:gid` | decide | plan revision + diff + critic notes / question set | **Approve plan** / **Send answers** / **Approve action** | edit, reject |
| **Step** `#/run/:id/step/:sid` | inspect a step | `/api/runs/:id/steps/:sid` | — | retry, fork from here |
| **Artifact** `#/artifact/:ref` | look at output | `/api/artifacts/:ref` | — | send to chat, download, pin |
| **Evidence** `#/evidence/:bundle` | why we believe it | `/api/evidence/:bundle` | — | open source, mark conflict resolved (owner) |
| **Projects** / **Project** | durable context | `/api/projects`, `/api/projects/:slug` | **New run in project** | edit data policy, view ERD, decisions log |
| **Cookbooks** | what the team knows how to do | `/api/cookbooks`, `/:id` | — | compile preview with sample params |
| **Engines** | which model does what | `/api/engines` | — | switch profile, override tiers |
| **Ops** | is it healthy, what does it cost | `/api/ops` | — | open Phoenix/MLflow (desktop) |
| **Settings** | preferences | `/api/settings` | **Save** | theme preview |

## 5. Chat ↔ console hand-off

| Chat event | Card | Console deep link |
|---|---|---|
| run created | progress card | `#/run/:id` |
| plan gate opened | gate card | `#/run/:id/gate/:gid` |
| L3/L4 approval needed | approval card (side effect spelled out) | `#/run/:id/gate/:gid` |
| question asked | question card | `#/run/:id/gate/:gid` |
| run finished | result card + attachments | `#/run/:id` (Overview → report) |
| run failed / paused (quota) | problem card | `#/run/:id/step/:sid` |
| health change (tunnel/Noetrix/ARGUS) | one DM, one "back up" DM | `#/ops` |

## 6. API used by the Mini App (summary)

`GET /api/me` · `GET /api/home` · `POST /api/requests/dry_run` · `GET|POST /api/runs` ·
`GET /api/runs/:id` · `GET /api/runs/:id/stream` · `GET /api/runs/:id/events?after=` ·
`GET /api/runs/:id/plan?revision=` · `GET /api/runs/:id/steps/:sid` · `POST /api/runs/:id/{cancel,continue,fork}` ·
`POST /api/gates/:gid` · `GET /api/artifacts/:ref` (+ `/preview`, `/download`) · `POST /api/artifacts/:ref/send` ·
`GET /api/evidence/:bundle` · `GET /api/projects[/:slug]` · `GET /api/cookbooks[/:id]` ·
`POST /api/cookbooks/:id/compile_preview` · `GET|PUT /api/engines` · `GET /api/ops` · `GET|PUT /api/settings` ·
`POST /api/uploads` (+ chunk `PUT`, `finish`, `DELETE`, ported from ARGUS media uploads) ·
`GET /api/studio` · `GET /api/studio/stream` · `GET /api/runs/:id/studio/timeline` (Agent Studio). ·
`GET /api/recipes[/:id]` · `GET|POST|PUT|DELETE /api/hooks` (Recipe Book).

Every response error is `{error: {code, message}}` and renders as an explicit problem panel
(codes: `expired`, `missing_field`, `hash_mismatch`, `wrong_user`, `not_found`, `conflict`,
`busy`, `budget`, `policy`, `bad_request`, `internal`, `network`).
