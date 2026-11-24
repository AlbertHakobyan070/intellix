# ADR-0018: The owner's experience of asking, answering and trusting

| | |
|---|---|
| Status | **Accepted by the owner 2026-11-24** (every proposed answer taken; see Questions for the owner). In force as the lead freezes the contract revisions listed under Consequences (M7, M5a §2.4, M4b §3.4) |
| Date | 2026-11-24 |
| Decides | where the owner answers questions and gates (a Mini App form; the chat card becomes a short summary); what the owner sees of a file before choosing what to do with it (a data card); where plain and technical explanations live (cookbook metadata); what the owner can open during a run. Reverses no CONSENSUS decision. Adds one front-matter key (`explain`) and two param keys to D10's cookbook file, and plans amendments to `contracts/M7.md`, M5a §2.4 (cookbook schema) and M4b §3.4 (ingest) |
| Sources | the owner's words of 2026-11-24 (below); the lead's notes from that live session; the files and lines cited, each re-read in this worktree at `8fdafaa`; the Telegram pages under Verified |

## Summary (one page)

**What you said.** Questions arrive as raw text with codes. You wanted forms, buttons that explain choices in plain or
technical words, and to see what is inside a file before deciding what to do with it. You want simplicity, quality and
trust that the same inputs give the same result.

**Where we are.** The foundations you trust are in place and stay as they are: plans are data, compilation is
deterministic, methods come from decision tables, every number traces to an artifact, and your data policy decides what
any AI sees. What you met on 2026-11-24 were the parts that are not built yet (the New, Upload and Recipes screens) and
card wording written for engineers. The form for answering questions exists already (the gate screen); the cards just
never led you to it. This ADR fixes the wording and the route, and puts the data before the choice.

**What changes, in plain words.**

1. **You answer in a form, not in chat code.** A question card in Telegram becomes one plain sentence ("The crew needs
   2 answers before drawing your chart"), with quick buttons where a tap is enough (an option, "Use the defaults") and,
   on top, one button: **Answer in the form**. The form shows each question with a plain name, a one-line explanation,
   a **Technical** toggle, the default already selected, and the right control: a list of your file's columns, Yes/No,
   a number box with its limits. No parameter ids, no `name=value`, no `not_sure`: "I don't know: stop here" is a plain
   choice that says what it does.
2. **You see the data first.** When you send a table without saying what to do, the crew profiles it with code (no AI,
   no AI spending) and sends a **data card**: rows by columns, column types, how much is missing, and warnings (personal
   data, every value different, one value only, a time column). In the Mini App the full card adds a per-column summary
   and the first and last rows; columns the scanner flagged as personal data, in the profile's sample or in the rows
   shown, are `***`. Seeing rows is recorded: if you then run a confirmatory test on that file, the report says the rows
   were seen before the plan was locked. Below it, **What can I do with it?** lists the recipes that fit the file.
3. **Every choice is explained.** Each recipe and each setting inside it carries two explanations that we write and
   review: plain and technical. Defaults are shown with what they mean. Before **Start** you see the preview: the steps,
   the methods the decision tables can pick before seeing your data and why not the others, and for choices that depend
   on your data ("chosen after the run profiles your data") the table rows still in play, plus the budget and the time.
   Only Start spends money.
4. **Context when you need it.** At any question or approval, a **Data** button opens the same card for the run's files.
   These are saved results. Nothing is computed or written by an AI when you open them. For a confirmatory test, the
   rows stay hidden until you approve the plan, so your choices stay blind to the result.
5. **One limit, on purpose.** For a `local_only` project the data never leaves the PC, so the phone shows "withheld:
   open it on the PC" instead of the card. That is the guarantee working, not a fault.

**Order.** First the plain cards and the labelled form (what bothered you most), then the data card, then the New and
Recipes screens. Five short questions for you close this file.

## Context

**The owner, 2026-11-24 (verbatim):** "I guess this will come in later, but I would like HITL interactions to happen
with mini-app message forms (the latest telegram update related stuff implementation), because the message format of
the Q&A looks too raw text-like with some tech-y codes, etc." and "maybe it is me who wants recipe books with buttons
to explain in detail with either technical and/or non-technical jargon; maybe it is me who'd like to at least see what
the tail, the description related stuff inside a dataset looks like; [...] I want simplicity, quality, trust in the
underlying processes and process related determinism for most things; maybe I don't know if those data
info/description/head/tail/summary/other_relevant_stuff should be shown to me or the intake agent or some other agent to
communicate the findings to me in some chat with optional offering of those data query outputs for providing me on
demand HITL context during some processes."

**What the owner saw, and where it comes from:**

- Param ids in questions: the question text is built as `f"{q.cookbook}.{q.param}: ..."` (`agents/intake.py:584`,
  `agents/planner.py:252`); the reply name is then parsed back from that `name:` lead (`gateway/gate_cards.py:340-343`).
- The sentinel `not_sure` and "not sure: the run stops" are the option and consequence of a question with no default
  (`intake.py:585-587`, `planner.py:253-255`; M4b-D4: an unknown param stops the run, never guessed). The option's label
  is its id (`engine/questions.py:170`), although `core.questions.options` stores `{id, label}`
  (`db/migrations/0001_core_tables.sql:201`).
- "Reply to this card with name=value lines" (`gate_cards.py:390`, `:413`; `EDIT_HELP`, `:90-91`).
- "Step viz.chart.plot failed (budget). Retry, skip or abort?" is a fixed f-string with the step id and failure code
  (`engine/schedule.py:579`).
- The form exists: `views/gate.js` answers a question batch ("Send answers", typed values) and every gate kind; it shows
  the raw `item.text` (`gate.js:423`), and the plan gate's Edit asks for a typed JSON object (`gate.js:386`). The cards
  get an `[Open in console]` row as their **last** row, only when `console_url` is set (`gateway/outbox_consumer.py:218`,
  `:354-361`, route by `console_route`, `:224-238`).
- Not built: `views/new.js`, `recipes.js`, `upload.js` (the views folder lists none of them); the upload, catalogue and
  recipe routes are W0g stubs (`api/uploads.py`, `api/routes/catalogue.py`, `api/routes/recipes.py`); M7-2b's catalogue
  routes are being built in another lane tonight.
- The data was never shown: an ingest with no caption "saves the file and tells the owner" (`engine/ingest.py:13-14`).

**What the specs already plan (each re-read):**

- `MINIAPP_APP_FLOW.md:87-93` (F2: `#/new`, attachments, project picker, dry run as you type, MainButton Start),
  `:150-155` (F5: question card to `#/run/:id/gate/:gid`, MainButton Send answers), `:167-169` (F7: the Table viewer,
  50 masked rows from a server-side preview, data policy applies), `:194` (Recipes: Use this recipe opens `#/new`).
- `CONSOLE_UX_BRIEF.md:128` (Data profile: dtype, missing %, cardinality, distribution, flags PII, leakage candidate,
  constant, ID-like) and `:129` (Table viewer: 50 masked rows and column stats).
- `RECIPE_BOOK.md:19` (template fragments for audiences, "for a non-technical manager"), `:72` (Use this recipe, slots as
  fields, then the dry run and Start). Recipe files already carry plain text (`recipes/stats/compare_groups.md`:
  `title`, `good_for`, `not_for`, `you_get`, `example_request`) and name their cookbook.
- `contracts/M7.md` §4 (`:1284-1347`, what the api shows under each policy), §7.3 (`:1726-1747`, the table preview: the
  api parses no table; columns and stats from the profile; rows only from a kernel-written `TablePreviewDoc`), the
  `ColumnView`, `TablePreview` and `TablePreviewDoc` models (`:1144-1163`), `CompilePreviewIn/Out` (`:1079-1087`), M7-14
  (`:2838-2850`, the kernel preview writer, its contract still to be frozen).
- `services/profiler.py:89-152`: `DataProfile` (n_rows, per column dtype, role incl. `id`, n_null, n_unique, quartiles,
  pii; time index, groups, high cardinality), computed by a fixed cell in the keyless kernel. `cookbooks/eda/profile.md`
  wraps it with an agent `describe` step held to `report.numbers_traced`.
- Guarantees: PRD G2 (`PRD.md:34`), FR-2 one batched question card with defaults (`:77`), FR-11 decision tables (`:86`);
  SPEC deterministic compilation (`SPEC.md:78-79`), raw rows not in prompts (`:150`), the three data policies
  (`:197-198`); CONSENSUS D7 (digest over recorded choices), D10 (cookbook files), D17 (data policy).

**Telegram, as of 2026-11-24** (Bot API changelog and Mini Apps page, read today; see Verified):

| Feature | Bot API | Use here |
|---|---|---|
| `web_app` on `InlineKeyboardButton` (open the Mini App from a card) | 6.0, 2022-04-16 | **Yes**, already used (`outbox_consumer.py:182`, `menu.py:152`); becomes the card's first button |
| BottomButton / MainButton (renamed 7.10) | 6.0 / 7.10 | **Yes**, already used: Send answers, Approve, Start |
| `SecondaryButton` | 7.10, 2024-09-06 | **Yes**: "Use the defaults" beside Send answers |
| `showPopup`, `showConfirm`, `enableClosingConfirmation` | 6.2, 2022-08-12 | **Yes**: confirm "stop the run"; warn before closing a form with unsent answers |
| `HapticFeedback` | 6.1, 2022-06-20 | small polish, optional |
| `hideKeyboard` | 9.1, 2025-07-03 | small: hide the phone keyboard on submit |
| `style` (button colours) on inline buttons | 9.4, 2026-02-09 | optional: the primary button coloured; PTB 22.8 support not checked |
| `DeviceStorage`, `SecureStorage` | 9.0, 2025-04-11 | **No**: answers must not linger on the phone |
| Rich Messages (`sendRichMessage`, blocks) | 10.1, 2026-06-11; `RichMessageButton`, compact tables 10.3, 2026-08-24 | **Not now**: a counts-only data card could be a table here later, after a per-client live check |
| `DisabledButton`, `force_reply` on inline markup | 10.3, 2026-08-24 | **No**: settled cards are already edited; free-text replies are what we remove |
| Widgets (`sendWidget`, `widget_query`) | 10.4, 2026-11-09 | **Not as forms**: buttons only, "inputs, selects and text areas are removed", 1 to 64 bytes per request; kept for the progress card |
| Ephemeral callback replies; `callback_query_mode` | 10.4; 10.5, 2026-11-22 | **No** |
| `sendData` | (no version given) | **No**: works only from a keyboard-button launch and closes the app; our form posts to `/api/gates/{gid}` |

So "the latest Telegram update" offers no in-chat form with text inputs. The Mini App is Telegram's form surface, and it
is the one this ADR uses.

## Decision

### 1. Questions, gates and approvals are answered in the form; the chat card is a summary with quick answers

**1.1 Structured questions.** A question item records what it asks, not only its text: a new nullable
`core.questions.ask jsonb`, written by the builders when the question is created, one of `{"kind": "param", "cookbook",
"version", "cookbook_digest", "param", "type", "min", "max", "values", "value_labels", "label", "explain"}` (`intake._item`,
`planner._item`, which hold the catalogue at that moment), `{"kind": "step_failed", "step_id", "failure", "error_code"}`
(`schedule.exhausted`'s ask) or null (any other ask, shown as today). The field is resolved once, at creation, and
stored: the catalogue keeps one version per cookbook id (`plan/catalogue.py:43`), so a later version bump must not change
what an open or replayed question shows. The default always comes from the row's existing `default_option`
(`engine/questions.py:170`), never from the catalogue. The stored `question` text, the option ids, `not_sure` and its
meaning (M4b-D4) do not change, so answers, commands and replays are unchanged.

**1.2 The form** (`views/gate.js`, the existing `#/run/:id/gate/:gid`). `QuestionView` gains `field: FieldView | None`,
which the api builds only from the stored row (`ask` and `default_option`; no catalogue lookup): `label`, `plain`,
`technical`, `type`, `min`, `max`, `values` with their labels, the default and its label, and for `column_ref` /
`column_list` the column names from the run input's profile (M7 §7.3's lookup), or the named state `withheld:<policy>` /
`not_profiled`. A row with `ask` null shows today's text. A golden mounts a bumped cookbook version and gets an unchanged
`FieldView` for the open question. **Columns under `redacted`:** the list shows a flagged column as its filter alias
`col_<hash8>` (`policy/data_policy.py:605`) labelled "personal-data column (name hidden)". The gate route and `StartRunIn`
map a submitted `col_<hash8>` back server-side by recomputing `_hash8` over the raw profile's names (the api already
reads the raw profile for §7.3); exactly one match is required, otherwise `invalid_payload: column_ref_ambiguous`. The
answer stored in the database is the real name, and the real name never crosses the tunnel. An API golden covers both
directions (alias out, real name stored). Under `cloud_ok` nothing changes; under `local_only` the field is
`withheld:local_only`. The form
shows the label and the plain line, and under **Technical** the technical line, the stored text and the param id. The
control follows the type, all native: enum as radio buttons with value labels, bool as Yes/No, columns as a select (or a
multi-select), int and float as a number box with min and max, date as `<input type="date">`, anything else as today's
text box with `typed()`. MainButton "Send answers", SecondaryButton "Use the defaults" when every open item has one,
`enableClosingConfirmation` while answers are unsent, `showConfirm` before a stop. The plan gate's Edit becomes the same
typed fields over the plan's cookbook params (it still sends `changes: {params}`), not a JSON box.

**1.3 Plain labels for the sentinel.** The option `not_sure` gets the label "I don't know: stop the run here" and the
consequence "The run stops here; nothing more is spent. Start again when you know." Option labels already have a column;
only the builders change.

**1.4 The chat card** (`gate_cards.py`): the first line is a plain sentence (what is needed, for which step title); each
item shows its label and its default by label; the run header (`#<6> · rev <n> · <step>`, M4b-D17) moves to the last
line. The first button row is **Answer in the form** (gates: **Review in the form**), the existing deep link moved from
the last row and renamed. Quick answers stay in the chat where one tap is a complete answer: option buttons (the
existing rule, `_question_buttons`), "Use defaults", and a gate's Approve, Reject, Acknowledge or Stop. Free text, Edit,
column choices and anything needing a look goes to the form. **No card prints `name=value`** when the console is
configured. The reply route (`on_card_reply`) keeps working, unadvertised. Without a console URL (development) the card
keeps today's hint, because a reply is then the only way to answer. The builder takes that as an explicit argument, so
the condition is visible and tested, not a silent fallback.

**1.5 Failure asks say why in words.** A fixed table keyed by the failure code and the last attempt's error code (both
deterministic, from the run's rows) gives one plain sentence and what Retry, Skip and Abort each do; the step is named by
its title. The lead's note that this ask said `budget` while acceptance checks could not run is a classification question
for a bug report, not decided here.

FR-2 holds: still one batched card per batch, with defaults. F3's "either surface can answer" holds.

### 2. Data first: a data card after every tabular upload, shown by code

**2.1 Trigger.** An ingest of a CSV, TSV or Parquet file (M7 §7.3's media types) with no request (a Telegram file with no
`/plan` caption, the console's Upload with no request) stores the file as today and starts a **data card run**: the
cookbook `eda.data_card` (new; T1; one tool step `profiler.profile`, outcome-blind, no target; no agent step, no model
call; a kernel-seconds budget only), pinned (3.2), so no classification runs. A file sent with a request goes to that
request's run as today; its own profile step feeds the same card.

**2.2 The flags, one function.** A pure function over `DataProfile` (a new `render/data_card.py`) returns the card's
numbers and flags by fixed rules, fixed in the M4b §3.4 contract. Each flag is one of `true`, `false`, `not_computed`,
and its label states the rule, not a guess:

| Flag | Rule | Label |
|---|---|---|
| `personal_data` | `pii` non-empty | "looks like personal data (masked)" |
| `all_missing` | `n_non_null == 0` | "empty" |
| `mostly_missing` | `n_rows > 0` and `n_null / n_rows >= 0.5` (a contract constant; a display convention, not inference) | "mostly empty" |
| `gaps` | `n_null > 0`; the share shown as an integer percent rounded half-up; the card's "worst" is the maximum | "has gaps (<p> %)" |
| `constant` | `n_unique == 1` and `n_null == 0` | "one value only" |
| `one_value_with_gaps` | `n_unique == 1` and `n_null > 0` | "one value, the rest empty (may be a yes/no flag)" |
| `all_distinct` | `role == "id"` | "every value is different (may be an ID)" |
| `many_levels` | `role == "categorical"` and `n_unique > 50`, the 50 copied from the kernel's `HIGH_CARDINALITY_LEVELS` (`dsa_kernel/profile.py:51`) with a parity test, as `aggregate_ok` does (`policy/data_policy.py:13-14`) | "many distinct values" |
| `time_column` | `name == time_index.column` | "time column" |
| `repeated_entities` | `name == groups.column` | "repeated entities" |

A flag whose source is None is `not_computed` and shows "not checked for this file": `n_unique` None, a `long` or `wide`
profile (which carries no `time_index`, `groups` or `categoricals`, `profile.py:222-223`), wide-layout value columns
(`numeric` and `n_unique` null by design, `:145-148`). So a file profiled inside a request's run never shows "no time
column" when nothing was computed. If `n_rows == 0` the card says "no rows" and shows no percentages. Goldens: a free-text
column and an all-distinct amount column (both `role == "id"`, so `all_distinct`, not "ID"), `['Y', None, None, 'Y',
None]` (`one_value_with_gaps`, not `constant`), and a `long`-layout profile whose `time_column` is `not_computed`, not
`false`. The chat card and the api's `TablePreview` (a new `flags` field) both call it, so the chat and the console never
disagree. Each number on the card is a profile field or a count over its columns. The card links the dataset's table
preview (`#/artifact/<dataset ref>`), whose columns and stats come from the same profile: `profile.json` itself is never
served by the artifact or download routes under any policy (M7 §4, `M7.md:1340`, `:1736-1737`), and the lead checks the
profile in the CAS.

**2.3 The chat card** carries counts only, never a value or a column name: "sales.csv · 12,340 rows × 9 columns · 2
dates, 4 numbers, 3 text · 3 columns have gaps (worst 12 %) · 1 column looks like personal data (masked)". The type
buckets over the 13 `DtypeFamily` values (`services/profiler.py:71-72`) are fixed in the contract: int, float, decimal →
numbers; date, time, timestamp, duration → dates; string, dictionary → text; bool → yes/no; binary, null, other → other.
A golden builds the card from a profile whose column names are sentinel strings and asserts the text contains none of
them and no numeric summary value. Then **Open the data card** and **What can I do with it?**. Under `local_only`:
"saved and profiled; details withheld under local_only: open them on the PC" (M7 §4 unchanged).

**2.4 The card in the Mini App** is the Table viewer of F7 (`#/artifact/<ref>`), fed by `GET /api/artifacts/{ref}/preview`
(M7 §7.3): the top strip, one row per column (glyph, name, type, role, missing %, unique, quartiles, flags) and the rows.
**Head and tail:** M7-14's `TablePreviewDoc` (still to be frozen) holds `head` and `tail` rows with their row numbers,
each at most 25 so the 50-row cap stands, cells cut at 64 characters, bound to the blob by sha256, written only by the
kernel's fixed cell, and read by no prompt builder. **Masking covers the rows shown, not only the profile's sample.**
`pii.scan` reads only the first `profile.pii_sample_rows` non-null strings of a column and skips numeric columns
(`dsa_kernel/pii.py:10-11`, `:55-63`), so the tail was never scanned. The preview writer therefore runs `pii.scan` over
exactly the cells it emits (head and tail, every column, numeric cells cast to `str`, k = the number of emitted rows) and
adds every column with a hit to `masked`: `masked` ⊇ profile-flagged ∪ emitted-flagged; the api's §7.3 validation keeps
requiring `masked` ⊇ profile-flagged. The card's words are "columns the scanner flagged in the profile sample or in the
rows shown are `***`", no stronger. A hermetic golden (fake_pii engine): a 12,340-row CSV whose `notes` column is null in
the first 12,000 rows with an email in row 12,339, and a `phone` column read as int64; both end up in `masked`. "Read by
no prompt builder" is pinned by a test: `DataPolicyFilter().filter_text` on the source `input:table_preview.json:x`
returns `[withheld: egress_rule_missing:...]` under `cloud_ok` and `redacted` (`policy/data_policy.py:5-6`). Rows are
served only under `cloud_ok`; `redacted` shows columns and stats from the filtered profile; `local_only` shows nothing
through the tunnel (the §4 table, unchanged). Duplicate rows and histograms are not in `data_profile.v1`, so the card
names them "not computed yet" rather than inventing them.

**Seeing rows is recorded.** Rows showing an outcome beside its arm, seen before the owner sets locked fields (`sided`,
`alpha`, `null_value`, the outcome type, the primary metric), are a forking path the plan cannot see; the profiler
deliberately stores no outcome-by-arm statistic before the lock (`cookbooks/stats/hypothesis_test.md:169`, V017 at
`plan/validator.py:367-372`; Simmons, Nelson & Simonsohn 2011; Gelman & Loken 2013; Nosek et al. 2018). So the preview
route writes the event `data.rows_viewed {project_id, sha256, n_rows_shown}` whenever it serves rows (code, no AI). When
a run binds a blob that has such an event dated before the run's lock, the compile adds the fact
`rows_seen_before_lock: true` to the pre-registration (the caller passes it as a recorded input, so the pure compiler
still reads no file and the fact is inside the digest), and `report.limitations_present` requires the line "rows of
<input> were viewed before pre-registration". Exploratory recipes (`eda.*`, `viz.*`) are unaffected.

**2.5 Who shows it.** Deterministic code only: the gateway's card builder, the api's preview, the console's view. No
agent writes the card. An agent may summarise a profile only inside a run (`eda.profile`'s `describe` step, held to
`report.numbers_traced`). The card adds nothing to any prompt: the intake agent and every other agent receive exactly
what D17's policy allows, as today.

### 3. Intent and parameters: explained buttons, defaults shown, a preview before Start

**3.1 Explanations are cookbook metadata** (D10's file, M5a §2.4 amended). A cookbook gains
`explain: {plain, technical}`. Each param gains `label` (short, plain) and `explain: {plain, technical}`, and an enum
param gains `value_labels` (a plain label per value). `description` stays for the agents. The new keys are display only:
no prompt builder and no compiler rule reads them, so they never change a plan's steps. They are digested with the rest of
the file (front matter and body, `plan/cookbooks.py:14`, `:768`), so editing one is a version bump like any other edit,
and the same files still give the same digest. Lint: a `stable` cookbook must have `explain` and, on every param, `label`
and `explain` (a new lint code). A draft without them shows the param name and its `description`, with the named note
"no plain explanation yet". A recipe's plain register is its own text (`title`, `good_for`, `you_get`); its technical
register is its cookbook's `explain.technical`. No text is duplicated.

Presence alone would let a text contradict the decision table, and the owner would trust the text over the table. So one
more lint code, with three rules, makes the contradiction classes mechanical: (i) no `explain` or `label` text (cookbook or
param) contains a method token, that is any value of `out.test`, `out.fallback`, `out.effect_size`, `out.ci_method` or
`out.options` in the tables the cookbook's `tables.evaluate` steps reference (matched case-insensitively, with `_`, `-` and space
equivalent, so "t-test" matches the table's `t_test`); a method is shown only from its table row (`rule_id`, `out.test`, `why_not`, `source`); (ii) a param's
`explain` does not contain the literal of its own default, min or max, which the form renders from the spec or the stored
question; (iii) an enum's `value_labels` keys equal `values` exactly. Each rule gets a failing fixture under `tests/plan/`
(e.g. `stats.hypothesis_test` with `explain.technical` "compares the group means with a t-test", where `test_selector.csv`
can pick `two_proportion_z` or `boschloo_exact`; `alpha`'s plain text "the default 0.05 means..."). Reviewed text is still
required (under What gets harder); these three classes no longer depend on review.

**3.2 Choosing by button pins the cookbook.** "What can I do with it?" and `#/recipes` list the recipes whose cookbook's
`match.data_kinds` holds the file's kind, ordered by the recipe's `fit`, then by id (a fixed order, no ranking model).
A tap opens `#/new` with the file attached and the recipe's cookbook **pinned**: `StartRunIn`, `DryRunIn` and the
`StartRun` command gain an optional `cookbook`, and `StartRunIn` / `StartRun` an optional `params` (only with
`cookbook`). With a pin, intake skips classification and records `selection: owner_pinned` (a recorded choice, inside the
plan digest, D7). The params are validated by the compiler against `ParamSpec`. A pinned cookbook that cannot bind the
attached files is refused as `cookbook_unbindable` with the reason; it never falls back to classification. Typing a free
request still works as today. A required param left empty becomes the usual question card.

**3.3 The New screen** shows the pinned cookbook's params as the form of 1.2 (labels, explanations, defaults selected
with their meaning, columns from the data card), not the recipe's text slots. The recipe's text template stays for
copying into the chat.

**3.4 The preview before Start.** `CompilePreviewIn` (M7-2b) gains optional `uploads`, so the preview binds the files
with the same pure compiler. The compiler takes no profile and reads no file (`CompileRequest`, `plan/compiler.py:137-154`,
`:37`); a `$profile` reference compiles to a late `$steps.<profiler>` reference (`:432-434`), and stage 4 skips every
`tables.evaluate` whose inputs hold a reference (`:1053-1054`). So for each `tables.evaluate` step whose inputs are all
params or literals, New shows the compile-time pick (`rule_id`, `out.test`, `why_not`, `source`, from the
`MethodChoice`). For each step that reads `$profile`, it shows "chosen after the run profiles your data, by <table key>"
and lists the table rows that can still match (`rule_id`, `out.test`, `why_not`) without picking one; the pick appears
in the run's `method_choice.json` and at the method-choice gate. No "predicted pick" is computed over the data card's
profile: its layout (`none`) differs from the run's (`long`/`wide`), so it would be wrong. New also shows the steps by
title, the tier's budget cap and the ETA (`DryRunOut.estimate`), and the data policy. Start is the only action that
spends. A test checks that the preview and the run's first revision agree on steps, on the same compile-time
`MethodChoice` set, and on the same set of late-bound choice slots (step id and table key), for the same inputs; its
golden pins `stats.hypothesis_test` with a two-arm CSV, where `select` is a late slot. Model settings the decision tables choose are shown read-only with their rule. Changing one is the
plan gate's Edit, before the lock, as today.

### 4. On-demand context during a run

At a question or gate, **Data** opens a sheet with, for each run input: the data card (2.4), one column's detail
(`ColumnView`) and the masked rows (`cloud_ok` only). Until the plan gate's lock, the Data sheet of a run whose plan has
a confirmatory pre-registration (`confirmatory_when` true) serves columns and stats only: rows are the named state
`withheld: before_lock`, and the console shows "rows are hidden until the plan is approved, so the choices stay blind".
At a plan gate it also shows the rows of compile-time choices, plus the candidate rows of late ones (3.4). At a failed step it shows the failing check's text (`CheckRow.detail`, under §4's
rules). Everything is a stored artifact served by the routes M7 already defines, under §4. Nothing is computed when the
sheet opens and no model is called. A new query (say, a group-by) is code, so it runs only as a step of a run in the
kernel, which the owner can ask for; the form offers no free query box.

### 5. What changes where, what exists, the order

**Already built:** the gate and question form (`views/gate.js`, M7-5b); the card deep-link row (M7 §8.6); the profiler
and `DataProfile` (M4b §7); `eda.profile`; the recipe files; option `{id, label}` storage; the `TablePreview` and
`TablePreviewDoc` models (contract only).

**Not built yet:** New (M7-5a), Upload and the preview route (M7-6), Recipes (M7-12), the catalogue and compile preview
routes (M7-2b, in progress), the kernel preview writer (M7-14).

**Work packages** (each owns disjoint files; hermetic tests first; the last column is the live check):

| WP | Milestone | Owns | After | Acceptance |
|---|---|---|---|---|
| UX-0 contracts | M7 rev., M5a §2.4, M4b §3.4 | `docs/contracts/*` only | this ADR accepted | the lead freezes the revisions |
| UX-1 metadata | M5 | `plan/cookbooks.py`, its lint and tests; then the content of the cookbooks used first (cookbook-factory) | UX-0 | lint fails a stable cookbook without labels, and each of the three contradiction rules (3.1) |
| UX-2 plain cards | M4 gateway | `gateway/gate_cards.py`, `outbox_consumer.py` (button order), their tests | UX-0 | L-c below |
| UX-3 structured asks | M5/M7 | the migration for `core.questions.ask`, `engine/questions.py`, `agents/intake.py` and `planner.py` (`_item`), `engine/schedule.py` (failure ask), `api/models.py` (`FieldView`), the gate route | UX-1 | API golden of a labelled question; unchanged `FieldView` after a version bump; `col_<hash8>` both directions |
| UX-4 the form | M7 | `views/gate.js`, its UI tests | UX-3, M7-6's preview route | L-c |
| UX-5 preview rows and flags | M7-14 | as M7-14 plus head and tail and the emitted-cell scan, `render/data_card.py`, `TablePreview.flags` | M5-7p (M7-14's own rule) | flags goldens (2.2); masked head and tail incl. the late-email and int64-phone golden; the `filter_text` withheld test |
| UX-6 data card run | M4b/M7 | `engine/ingest.py`, `cookbooks/eda/data_card.md`, the gateway's data card builder | UX-5, UX-7 | L-a, L-d |
| UX-7 pin and params | M7 | `payloads.py` (`StartRun`), `api/models.py` (`StartRunIn`, `DryRunIn`, `CompilePreviewIn`), intake's pinned path | UX-3 (same files, serial) | `cookbook_unbindable` refusal; recorded choice in the digest |
| UX-8 New and Recipes | M7-5a, M7-12 | `views/new.js`, `views/recipes.js` | UX-7, M7-2b, M7-6 | L-b |
| UX-9 blind before lock | M7-6, M5 | the preview route's `data.rows_viewed` write and `withheld: before_lock` state, the run start's `rows_seen_before_lock` input, the pre-registration fact in the compiler, the `report.limitations_present` line | UX-5, M7-6's preview route | hermetic: rows withheld before lock for a confirmatory plan; fact and limitation after a recorded view; same digest twice; L-e |

UX-1, UX-2 and UX-5 can run in parallel. UX-3 and then UX-7 are serial (they share `intake.py` and `api/models.py`).
UX-4 and UX-6 follow them; UX-9 follows UX-5 and M7-6; UX-8 comes last.

**Live acceptance** (the owner's phone, `cloud_ok` unless stated):
L-a a CSV sent with no caption gives a chat data card whose numbers equal the table preview's (the lead checks the
profile in the CAS), and the Mini App card shows masked head and tail;
L-b a recipe tap, the params set with the column list, the preview, Start;
L-c a question card with no id, no `not_sure` and no `name=value`, answered in the form;
L-d the same upload in a `local_only` project shows the withheld line in the chat and in the Mini App, and no count;
L-e an A/B CSV: its rows viewed in the data card, then a `stats.hypothesis_test` run on it whose report carries "rows of
<input> were viewed before pre-registration"; and in a fresh run on an unviewed copy, the Data sheet at the plan gate
shows "rows are hidden until the plan is approved" and serves rows after approval.

**Out of scope:** Telegram widgets or rich messages as forms; a free query box; any AI-written data summary before an
intent; histograms and duplicate counts (a `data_profile` v2 decision); a PC-only view of `local_only` data (its own ADR
if wanted); drafts kept on the device; changing how failures are classified.

## Guarantees, checked

| Guarantee | Why it holds |
|---|---|
| Plans are data; compilation is deterministic | new keys are display only; a pin and params are recorded choices inside the digest; the preview is the same pure compiler |
| Method choices from decision tables | unchanged; the preview shows compile-time rows and, for profile-dependent choices, only the candidate rows (no predicted pick); explanations may not name a method (lint, 3.1); overriding stays the plan gate's Edit |
| Pre-registration locked at the plan gate | the lock is unchanged; a confirmatory run's Data sheet withholds rows until the lock, and rows viewed earlier become the recorded fact `rows_seen_before_lock` and a required report limitation |
| Every number traces | the data card's numbers are profile fields or counts over them, from one function, linked to the table preview built from the same profile |
| Raw rows never in prompts beyond policy | the card feeds no prompt (pinned by a `filter_text` test); rows are written by the kernel's fixed cell, scanned as emitted, and served only under `cloud_ok`, masked; flagged column names stay aliased under `redacted` |
| `local_only` never leaves the PC | M7 §4 unchanged: nothing through the tunnel, the chat card says withheld |
| Nothing degrades silently | `not_profiled`, `withheld:<policy>`, `withheld: before_lock`, `not_computed` flags, "no plain explanation yet", "not computed yet" and the no-console card are named states |

## Consequences

- **Contracts to revise (UX-0):** `contracts/M7.md` (QuestionView `field` and `FieldView`; `StartRunIn.cookbook` and
  `params`; `DryRunIn.cookbook`; `CompilePreviewIn.uploads`; `TablePreview.flags`; M7-14's `TablePreviewDoc` with head and
  tail and the emitted-cell scan; the card text rules of 1.4; the `col_<hash8>` mapping and `column_ref_ambiguous`; the
  `withheld: before_lock` state; the event `data.rows_viewed`); M5a §2.4 (`explain`, `label`, `value_labels`, the
  presence lint code and the contradiction lint code); M4b §3.4 (the data card run, the flag table of 2.2, the dtype
  buckets of 2.3); the pre-registration fact `rows_seen_before_lock` and its `report.limitations_present` line; M4b-D17's
  run header position; one migration (`core.questions.ask` with the resolved field).
- **Docs for the docs keeper** (not edited here): CONSENSUS D10's front-matter list gains `explain`; TRD's cookbook
  schema and Mini App sections; `MINIAPP_APP_FLOW.md` F2 and F5 (pin, data card, form fields); `CONSOLE_UX_BRIEF.md`'s Data
  profile (head and tail, the flags list); `RECIPE_BOOK.md` (recipe buttons pin their cookbook).
- **What gets harder:** every stable cookbook needs two registers of reviewed text per param, written by people or
  sessions and reviewed like code; a second run per upload (kernel time only); the question row grows (the resolved
  field is stored at creation); a confirmatory run's owner sees no rows before approving the plan.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Telegram widgets (10.4) as the form | buttons only ("inputs, selects and text areas are removed"), 1 to 64 bytes per request, no network: no column list, no text |
| A rich message (10.1/10.3) as the data card in chat | uneven client rendering (third-party reports, not verified first-hand) and PTB lags the API (D2); rows would sit in chat history. Kept as a later option for the counts-only card |
| Keep chat replies, only prettier text | you still type values with no column list; this is what you objected to |
| An agent explains the data and the choices on the fly | not deterministic, numbers untraced, and data would enter a prompt outside a run |
| A seeded random sample instead of head and tail | you asked for head and tail; a sample adds a parameter; can come later |
| The data card in the Mini App only | you never saw the data in the session; a counts-only chat card costs nothing under policy |
| Recipe text templates re-classified by intake | a button you pressed would then be guessed again from text; a pin is exact and recorded |

## Verified (2026-11-24)

- Read in this worktree at `8fdafaa`: every file and line cited above.
- Bot API changelog (core.telegram.org/bots/api-changelog): versions and dates 6.0 to 10.5 as in the table, through a
  page summariser (the 10.x bullets were not quotable in full); `is_compact` on `RichBlockTable` in 10.3 from a search
  result citing the changelog.
- Widgets (core.telegram.org/bots/widgets): QuickJS, buttons as the only control, `TelegramWidget.request` 1 to 64 bytes,
  no network, 32,768 B of HTML and 4,096 B compressed, `chat_data` 1,024 B, private chats only in production.
- Mini Apps (core.telegram.org/bots/webapps): BottomButton (renamed in 7.10), SecondaryButton 7.10, showPopup and
  showConfirm 6.2, HapticFeedback 6.1, DeviceStorage and SecureStorage 9.0, hideKeyboard 9.1, `sendData` only from a
  keyboard-button launch.
- **Not verified:** the full `RichBlockTable` schema and rich-message support per client; PTB 22.8's handling of the 9.4
  `style` field; whether the 2026-11-24 session had `console_url` set (the lead says the owner "never reached" the form).

## Questions for the owner

1. **Profile every table you send without a request?** Proposed yes: code only, no AI spend, about a minute of PC time.
2. **How many rows at the top and bottom?** Proposed 10 and 10 (the cap is 25 and 25). Shown only in `cloud_ok` projects, and in a confirmatory run only after you approve the plan.
3. **Which explanation first?** Proposed plain, with a Technical toggle.
4. **`local_only` data hidden on the phone:** fine for now? A PC-only view would be its own ADR.
5. **Quick answers in the chat** (an option, the defaults, approve): keep them, or send everything to the form? Proposed
   keep.

**The owner's answers (2026-11-24, verbatim: "1 yes, 2 10 and 10, 3 plain, 4 fine, 5 keep"):** every table is profiled without a request; head and tail 10 and 10 (cloud_ok only); plain explanation first with a Technical toggle; local_only data stays hidden on the phone; quick answers stay in the chat.

## Follow-ups

- The lead: on acceptance, UX-0 (the contract revisions), then the work packages in the order above.
- The docs keeper: the lines under Consequences.
- A bug report: the failure ask labelled `budget` while acceptance checks could not run (the lead's note), with its run id.

## Review log

- **r1, 2026-11-24, the architect.** Drafted from the owner's words, the lead's session notes and the code. Every citation
  was re-read in the worktree. The Telegram facts were read today from the pages under Verified. Not reviewed yet. Due
  before acceptance: `dsa-reviewer` (contracts and the WP split), `dsa-ds-methodologist` (the flags and their thresholds,
  the preview's method display) and `dsa-security-auditor` (the data card under each policy, the head and tail rows).
- **r2, 2026-11-24, the architect, applying a review (verdict `fix_needed`, 7 major, 1 minor).** The cited code was
  spot-checked before editing (`plan/compiler.py:1053-1054`, `plan/catalogue.py:43`, `policy/data_policy.py:605`,
  `dsa_kernel/pii.py:55-63`, `dsa_kernel/profile.py:51`, `test_selector.csv`'s header).
  1. *Major, preview promised data-dependent method picks the compiler cannot make.* 3.4 rewritten: compile-time picks
     for tables with param/literal inputs only; `$profile` tables shown as "chosen after the run profiles your data, by
     <table key>" with candidate rows and no pick; no predicted pick over the data card profile (layout `none` differs).
     The agreement test now compares the compile-time `MethodChoice` set and the late-bound slots (step id, table key),
     golden on `stats.hypothesis_test`. Summary item 3 and section 4's plan-gate line changed to match.
  2. *Major, head and tail weakened outcome-blindness before the lock.* Section 4: a confirmatory plan's Data sheet
     withholds rows until the lock (`withheld: before_lock`). 2.4: the preview route writes `data.rows_viewed`; a run
     binding a viewed blob gets `rows_seen_before_lock: true` in its pre-registration and a required limitation line.
     I added that the fact is passed to the compiler as a recorded input, so the compiler still reads no file and the
     fact is inside the digest. New WP UX-9 owns this (no existing WP did); L-e added; summary items 2 and 4 and the
     guarantees row updated.
  3. *Major, masking promise stronger than the scanner.* 2.4: the preview writer scans the emitted cells (all columns,
     numeric cast to str); `masked` ⊇ profile-flagged ∪ emitted-flagged; the wording now says "flagged in the profile
     sample or in the rows shown"; the late-email/int64-phone golden and the `filter_text` withheld test added to UX-5.
  4. *Major, FieldView resolved from a catalogue that keeps one version per id.* 1.1 now stores the resolved field in
     `core.questions.ask` at creation; 1.2 builds `FieldView` only from the stored row, default from `default_option`;
     the version-bump golden added; the "resolves catalogue metadata per question" cost dropped.
  5. *Major, `col_<hash8>` aliases under `redacted`.* 1.2: alias shown as "personal-data column (name hidden)", mapped
     back server-side by recomputing `_hash8`, exactly one match or `invalid_payload: column_ref_ambiguous`, real name
     stored; API golden both directions.
  6. *Major, explanations could contradict the tables.* 3.1: a contradiction lint code with three rules (no method
     token, no own default/min/max literal, `value_labels` keys equal `values`), each with a failing fixture. I widened
     the token match to treat `-` like `_` and space: the review's own fixture "t-test" would otherwise not match the
     table's `t_test` and the fixture would pass.
  7. *Major, data card flags misfire at edges.* 2.2 replaced by the reviewer's flag table with `true`/`false`/
     `not_computed`, the 0.5 constant, half-up percent, the 50 copied from `HIGH_CARDINALITY_LEVELS` with a parity
     test, "no rows" for `n_rows == 0`, and the goldens listed. Summary item 2's flag words follow the new labels.
  8. *Minor, link to an unservable `profile.json`; untested chat-card rule; unspecified dtype buckets.* The card links
     the table preview; L-a compares against it; the bucket map and the sentinel-name golden are in 2.3.
  Owner question 2 now says rows appear in a confirmatory run only after plan approval (from finding 2); the other
  questions are unchanged. Still due: the three reviews named in r1.
