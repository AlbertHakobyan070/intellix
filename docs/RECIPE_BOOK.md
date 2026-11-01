# Recipe Book: how to ask the DS crew for things

> **Status:** v1 design, 2026-11-01. Requested by the owner and recorded as CONSENSUS **D22**. It is built in M5
> (format and the first recipes), M7 (screens and commands), M9 (all recipes and hooks), and the visual layer after
> M10.
> **What it is:** the owner-facing companion to the engineering cookbooks ([`COOKBOOKS.md`](COOKBOOKS.md)). A
> cookbook tells the *crew* how to do a task. A recipe tells *you* how to ask for one: which requests fit the crew
> best, what to attach, which words to use, what you get back, and roughly how long it takes and what it costs.

## 1. What it contains

| Part | What it is | Example |
|---|---|---|
| **Recipes** | one per kind of request, with a fill-in prompt template, what to attach, what you get, a fit verdict and typical time and cost | "Is my A/B test result real?" → `stats.ab_test` |
| **Prompt templates** | the recipe's request with named slots, ready to send from chat or the Mini App | `Analyse the A/B test in {file}: metric {metric}, unit {unit}, test ran {dates}.` |
| **Commands guide** | every Telegram command and Mini App action, with when to use it and a worked example | `/plan`, `/task`, `/ask`, `/kb`, `/research`, `/recipes` |
| **Hooks** | your own automations: "when X happens, run recipe Y with these slots" (§4) | every Monday 09:00 → weekly revenue forecast; a CSV dropped into the inbox → profile it |
| **Fit guide** | what the crew is great at, what works with care, and what it is not for, each with the better alternative | "Train a 7B model from scratch" → not a fit; use a fine-tuning recipe or ARGUS research instead |
| **Template library** | reusable request fragments: data descriptions, constraints, report styles, audiences | "for a non-technical manager", "use only data from 2025", "local_only data" |
| **Visuals** (later, §5) | an animated walkthrough per recipe: the Agent Studio replay of its golden run, the plan's DAG, sample outputs | a 20-second studio clip of the A/B recipe running |

## 2. Recipe format

Recipes are data. Each one is a Markdown file `recipes/<area>/<id>.md` with YAML front matter, in the same
Obsidian-friendly style as the cookbooks, so Noetrix can index them too.

```yaml
---
id: ab_test_readout                    # recipe id (owner-facing)
title: "Is my A/B test result real?"
cookbook: stats.ab_test                # the cookbook it runs; must exist and pass its goldens
tier: T2
fit: great                             # great | with_care | not_a_fit
good_for: [conversion tests, two variants, one primary metric]
not_for: [multi-armed bandits, tests still running (ask for a peeking-safe interim instead)]
attach: ["assignment export (user_id, variant, timestamp)", "outcome export (user_id, converted or value)"]
template: >-
  Analyse the A/B test in {files}. Primary metric: {metric} per {unit}. The test ran {dates}.
  Minimum effect worth acting on: {mde}.
slots:
  files:   {type: attachment, required: true}
  metric:  {type: text, example: "checkout conversion"}
  unit:    {type: enum, values: [user, session, order], default: user}
  dates:   {type: date_range}
  mde:     {type: text, example: "0.5 pp", default: "the cookbook's default"}
you_get: [decision report with effect and 95% CI, SRM and power checks, notebook, forest plot]
typical: {eta: "10–20 min", cost_usd: "0.30–0.80", gates: ["plan approval"]}
example_request: "Analyse the A/B test in assignments.csv and orders.csv. Primary metric: checkout conversion per user. The test ran 2026-09-01 to 2026-09-28."
visual: {studio_clip: null, dag: auto, samples: []}     # filled in the visual phase
---
## When to use it
## How to phrase it (good and bad examples)
## What the crew will ask you
## What you get, and how to read it
## Pitfalls (peeking, several metrics, unit mismatch)
```

**Guarantees** (CI checks, M5):

- **Every example classifies correctly.** Each `example_request` goes through the real dry run
  (`POST /api/requests/dry_run`, with fake drivers in CI) and must classify to the recipe's `cookbook` and `tier`.
  A recipe that would route wrongly fails the build.
- **Recipes stay in sync with cookbooks.** `slots` must map onto the cookbook's `params`. The `typical` time and cost
  are refreshed from `step_stats` and ledger history (labelled `rough` until three runs exist), never typed by hand
  after M8.
- **No dangling recipes.** A recipe whose cookbook is retired is flagged.

## 3. Where you meet it

| Surface | Behaviour |
|---|---|
| **Mini App `#/recipes`** | browse by area and fit, search; **Use this recipe** opens `#/new` with the template filled and the slots as fields, followed by the usual dry run and Start |
| **Chat `/recipes [topic]`** | the five best-matching recipes, each with **Use** (asks for the slots one at a time) and **Open in console** |
| **Intake** | when a request is vague or a poor fit, the `intake` agent answers with the closest recipes and their fit notes instead of guessing (cheap: `intake.classify` already scores cookbook candidates) |
| **Result cards** | "Next you could…" links to recipes that commonly follow (forecast → anomaly watch, A/B → power planning for the next test) |
| **Noetrix** | recipes are indexed as a domain, so `/kb how do I ask for a churn model` finds them |

## 4. Hooks: your automations

A hook is an owner-defined rule: **trigger → recipe with fixed slots → the normal run path**. These are DS Agents
hooks, not Claude Code hooks.

| Trigger | Example |
|---|---|
| schedule (cron, owner's time zone) | every Monday 08:40 → `weekly_revenue_forecast` with last week's export |
| file arrives in the project inbox | `*.csv` in `inbox/marketing/` → `profile_new_data` |
| run event | `run.completed` of recipe X with a `check.warn` → send me a summary card |
| threshold on a monitored artifact | forecast error above the p80 band two weeks running → `refit_forecast` |

**Rules.** A hook changes no guarantee:

- **Same path as a typed request.** A hook only creates a `commands` row, exactly as a typed request would. Plan
  gates, L3/L4 approvals, data policy and budgets all apply.
- **Its own cap.** Each hook has a daily USD cap and a maximum number of runs per day. Hitting either pauses the hook
  with an event and a chat notice.
- **Approved once, then predictable.** A hook's first run always stops at the plan gate. Later runs auto-approve only
  if the compiled plan digest matches the approved one (same cookbook versions, same parameters), so changed
  behaviour never runs silently.
- **Managed in one place.** `/hooks` lists, pauses and deletes hooks; the Mini App's `#/hooks` edits them. Every
  firing is an event (`hook.fired`, `hook.paused`) and appears in the Agent Studio as an envelope through the door
  marked "hook".

## 5. Visual layer (after M10)

Each recipe gains a visual walkthrough, generated from data so it never drifts:

| Visual | Source | Notes |
|---|---|---|
| **Studio clip** | the Agent Studio replay of the recipe's golden run (`/api/runs/:id/studio/timeline`), rendered to a short webm/GIF offline with Playwright | shows who does what: handoffs, the critic, the gate; deterministic, so it re-renders when the cookbook changes |
| **Plan diagram** | `compile_preview` of the cookbook with the example slots, drawn as the DAG | the same layout as the Run screen |
| **Sample outputs** | thumbnails of the golden run's report, charts and notebook | example data, labelled as such |
| **Request animation** | the template being filled slot by slot, then the dry-run answer appearing | for the Recipes screen and onboarding |

All visuals meet the console's accessibility rules: captions, reduced motion (a still storyboard), and the text
recipe always present.

## 6. Work packages

| When | Work |
|---|---|
| **M5** | recipe format and validator (`src/ds_agents/recipes/`), the CI dry-run classification check, recipes for the eight Wave 1 cookbooks; `cookbook-factory` authors a recipe beside each cookbook |
| **M7** | `#/recipes` (browse, search, Use → prefilled New), `/recipes` in chat, intake's closest-recipe answer, "Next you could…" on result cards |
| **M8** | `typical` time and cost refreshed from history |
| **M9** | a recipe for every catalogue cookbook (per wave); the fit guide; the template library; **hooks** (`hooks` table, scheduler, inbox watcher, `/hooks`, `#/hooks`, `hook.*` events, digest-match auto-approval) |
| **after M10** | the visual layer (§5) |
