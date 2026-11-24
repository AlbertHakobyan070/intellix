"""`/team` (docs/contracts/M7.md sections 9.4 and 8.7, M7-D22; docs/AGENT_STUDIO.md:323-325; M7-9's acceptance, section 13).

The rendering and the 4,096-unit bound are pure tests over snapshots of M7-8's projector or built here. The command runs
through a real PTB `Application` over the fake Bot API (`tests/gateway/fakebot.py`) with the real registration: no Bot API
request, no real token, no network. The `pg` tests run it as `dsa_gateway` (`DSA_DB_URL` carries the role, as
tests/gateway/test_menu.py does) over runs and events an admin connection writes, with M7-8's recorded plans
(`tests/studio/scenarios.py`, imported only); every date of the scope is the database's `now()`."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from typing import get_args
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from psycopg.types.json import Jsonb
from telegram import Update
from telegram.ext import Application, CommandHandler

from ds_agents.db.pool import connect, conninfo_from_env
from ds_agents.events.listen import read_events
from ds_agents.gateway import team
from ds_agents.gateway.handlers import COMMANDS, Deps, register
from ds_agents.payloads import TG_LIMIT, tg_len
from ds_agents.plan.ir import AgentId
from ds_agents.studio import projector
from ds_agents.studio.models import Activity, AgentPresence, PresenceState, StudioScope, StudioSnapshot
from tests.gateway.fakebot import FakeBotApi, command_update, make_bot
from tests.gateway.test_app import config
from tests.studio import scenarios as sc

URL = "https://console.example.invalid"
SENTINEL = "ZQX-M7-SENTINEL"                                       # section 14.1's sentinel
AT = sc.T + timedelta(hours=1)
AGENTS: tuple[str, ...] = get_args(AgentId)                       # the catalogue's order
STATES: tuple[str, ...] = get_args(PresenceState)
R_OLD = "run_01JD" + "0" * 20 + "11"
R_NEW = "run_01JD" + "0" * 20 + "22"
R_LIVE = "run_01JD" + "0" * 20 + "33"
R_CLOUD = "run_01JD" + "0" * 20 + "44"
STEP = "stats.describe"                                            # sc.ONE_STEP's one step: the analyst's
# AGENT_STUDIO section 4's icon and label of each state (its "Icon and label" column, the part before " · "); idle has no
# icon there: a plain ring
SHOWN = {"waiting_owner": ("✋", "Needs you"), "blocked": ("⛔", "Blocked"), "paused": ("⏸", "Paused"),
         "handing_off": ("↗", "Handing off"), "reviewing": ("🔍", "Reviewing"), "working": ("⚙", "Working"),
         "thinking": ("💭", "Thinking"), "queued": ("⏳", "Queued"), "waiting": ("⋯", "Waiting"), "done": ("✓", "Done"),
         "idle": ("○", "Idle")}
IDLE_ROOM = "\n".join(f"○ {agent} — Idle" for agent in AGENTS)
FAILED = "⚠️ /team failed: the runs could not be read ({})."


def presence(agent: str, *acts: tuple[str, str, str, str | None]) -> AgentPresence:
    """The agent with activities (state, run tag, title, note), in the given order; idle without one."""
    activities = tuple(Activity(run_id=sc.RUN_A, run_tag=tag, step_id=STEP, title=title, state=state, since=AT, note=note)
                       for state, tag, title, note in acts)
    return AgentPresence(agent=agent, state=acts[0][0] if acts else "idle", since=AT, activities=activities, flags=(), desk=())


def room(**agents: AgentPresence) -> StudioSnapshot:
    """The idle room of M7-8's projector with these agents' presences in their places."""
    base = projector.project([], {}, AT, StudioScope())
    return base.model_copy(update={"agents": tuple(agents.get(agent, presence(agent)) for agent in AGENTS)})


# --- the rendering (section 9.4) -------------------------------------------------------------------------------------------


def test_the_table_of_glyphs_and_labels_covers_every_state():
    assert team.SHOWN == SHOWN and set(team.SHOWN) == set(STATES)


def test_nothing_in_scope_is_the_idle_room_one_line_per_agent_all_seven_in_catalogue_order():
    snapshot = projector.project([], {}, AT, StudioScope())
    assert [a.agent for a in snapshot.agents] == list(AGENTS)
    assert team.render(snapshot) == IDLE_ROOM


@pytest.mark.parametrize("state", [s for s in STATES if s != "idle"])
def test_an_agents_line_is_its_states_glyph_the_agent_its_label_the_run_tag_and_the_step_title(state):
    lines = team.render(room(analyst=presence("analyst", (state, "B", "Two-sample test", None)))).splitlines()
    glyph, label = SHOWN[state]
    assert lines[AGENTS.index("analyst")] == f"{glyph} analyst — {label} · B · Two-sample test"
    assert [line.split(" ")[1] for line in lines] == list(AGENTS)
    assert sum(line.endswith("— Idle") for line in lines) == 6


def test_the_step_title_is_cut_to_40_characters():
    long = "A two-sample test of the checkout button's conversion"      # 53 characters
    forty = "Compare the conversion of two variants.."                      # 40 characters: kept whole
    lines = team.render(room(analyst=presence("analyst", ("thinking", "A", long, None)),
                             critic=presence("critic", ("reviewing", "A", forty, None)))).splitlines()
    assert lines[AGENTS.index("analyst")] == "💭 analyst — Thinking · A · " + long[:39] + "…"
    assert lines[AGENTS.index("critic")] == "🔍 critic — Reviewing · A · " + forty


@pytest.mark.parametrize("brk", ["\n", "\r\n", " ", "\x85", "\x1c"], ids=["lf", "crlf", "ls", "nel", "fs"])
def test_a_title_holding_a_line_break_stays_on_its_agents_one_line(brk):
    """A step title is free text (plan/ir.py): one with a line break neither splits the agent's line nor fakes another's."""
    title = f"Load{brk}✋ planner — Needs you · A"
    lines = team.render(room(analyst=presence("analyst", ("working", "A", title, None)))).splitlines()
    assert len(lines) == 7 and lines[AGENTS.index("analyst")] == "⚙ analyst — Working · A · Load ✋ planner — Needs you · A"
    assert lines[AGENTS.index("planner")] == "○ planner — Idle"


def test_an_agent_with_several_activities_shows_its_first_the_one_its_state_comes_from():
    analyst = presence("analyst", ("reviewing", "B", "Review the results", None), ("waiting", "A", "Write the report", None))
    assert team.render(room(analyst=analyst)).splitlines()[AGENTS.index("analyst")] == (
        "🔍 analyst — Reviewing · B · Review the results")


def test_a_real_fold_renders_its_agents_states_tags_and_titles():
    """M7-8's recorded A/B test at its plan gate, then as its second step starts."""
    s = sc.SCENARIOS["t2_ab_test"]
    at_gate, second = s.checkpoints[0], s.checkpoints[1]
    lines = team.render(projector.project(s.events[:at_gate], s.plans, s.events[at_gate - 1].ts, StudioScope())).splitlines()
    assert lines[AGENTS.index("planner")] == "✋ planner — Needs you · A · Gate"
    assert lines[AGENTS.index("critic")] == "⋯ critic — Waiting · A · Review the results"
    lines = team.render(projector.project(s.events[:second], s.plans, s.events[second - 1].ts, StudioScope())).splitlines()
    assert lines[AGENTS.index("data_engineer")] == "↗ data_engineer — Handing off · A · Load the experiment table"
    assert lines[AGENTS.index("analyst")] == "💭 analyst — Thinking · A · Two-sample test"
    assert lines[AGENTS.index("intake")] == "○ intake — Idle"


@pytest.mark.parametrize("state", [s for s in STATES if s != "idle"])
def test_the_reply_is_at_most_4096_utf16_units_on_the_worst_case(state):
    """Every agent busy in the state, every title long in letters of two UTF-16 units each, a tag as long as any (a run
    title, 120 characters: the single-run scope's tag, longer than any letter tag of scope all)."""
    wide = "𝔸" * 200
    text = team.render(room(**{agent: presence(agent, (state, wide[:120], wide, None)) for agent in AGENTS}))
    assert tg_len(text) <= TG_LIMIT
    assert len(text.splitlines()) == 7 and all(line.endswith("𝔸" * 39 + "…") for line in text.splitlines())


def test_the_reply_holds_no_note_under_any_policy():
    """A note the snapshot carries (a cloud_ok run's) is not in the reply either: section 4's first-row fields only."""
    text = team.render(room(**{agent: presence(agent, ("thinking", "A", "Fit the model", SENTINEL)) for agent in AGENTS}))
    assert SENTINEL not in text


# --- the command: its BotCommand, its registration, its reply (sections 8.7, 9.4; M7-D22) --------------------------------


@pytest.fixture
async def chat(tmp_path):
    made = []

    async def make(console_url: str | None = URL) -> tuple[FakeBotApi, Application]:
        api = FakeBotApi()
        app = Application.builder().bot(make_bot(api)).updater(None).build()
        register(app, Deps(config=replace(config(tmp_path), console_url=console_url), store=None, status=None))
        await app.initialize()
        api.calls.clear()
        made.append(app)
        return api, app

    yield make
    for app in made:
        await app.shutdown()


async def ask(api: FakeBotApi, app: Application) -> dict:
    """Send /team; the one message it sent."""
    await app.process_update(Update.de_json(command_update("team"), app.bot))
    (sent,) = api.calls_to("sendMessage")
    return sent


async def test_team_is_in_the_command_list_once_and_every_listed_command_has_its_handler(chat):
    api, app = await chat()
    registered = {name for handler in app.handlers[0] if isinstance(handler, CommandHandler) for name in handler.commands}
    names = [c.command for c in COMMANDS]
    assert names.count("team") == 1 and "team" in registered
    assert set(names) <= registered                                         # M4b-D16: no command listed without its handler
    assert [name for name, _ in team.commands(config(None))] == ["team"]


async def test_a_database_error_is_logged_by_its_type_and_the_owner_told_never_an_empty_room(chat, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("DSA_DB_URL", "postgresql://gateway@db.invalid/dsa")
    asked = []

    async def refused(conninfo, **kwargs):
        asked.append((conninfo, kwargs))
        raise psycopg.OperationalError("connection to server failed: detail-of-the-server")

    monkeypatch.setattr(team, "connect", refused)
    api, app = await chat()
    sent = await ask(api, app)
    assert sent["text"] == FAILED.format("OperationalError") and "reply_markup" not in sent
    assert asked == [("postgresql://gateway@db.invalid/dsa", {"application_name": "dsa-gateway-team"})]   # its own connection
    errors = [r.getMessage() for r in caplog.records if r.name == "ds_agents.gateway" and r.levelno >= logging.ERROR]
    assert errors == ["team: the runs could not be read (OperationalError)"]
    assert "detail-of-the-server" not in caplog.text and "db.invalid" not in caplog.text


async def test_team_closes_its_own_connection_after_a_room_and_after_an_error(chat, monkeypatch):
    made = []

    class Conn:
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            self.closed = True

    async def opened(conninfo, **kwargs):
        made.append(Conn())
        return made[-1]

    async def idle(conn):
        return projector.project([], {}, AT, StudioScope())

    async def canceled(conn):
        raise psycopg.errors.QueryCanceled("canceled")

    monkeypatch.setenv("DSA_DB_URL", "postgresql://gateway@db.invalid/dsa")
    monkeypatch.setattr(team, "connect", opened)
    texts = []
    for read in (idle, canceled):
        monkeypatch.setattr(team, "read_room", read)
        api, app = await chat()
        texts.append((await ask(api, app))["text"])
    assert texts == [IDLE_ROOM, FAILED.format("QueryCanceled")]
    assert len(made) == 2 and all(conn.closed for conn in made)


@pytest.fixture
async def admin(pg_dsn, monkeypatch) -> AsyncIterator[psycopg.AsyncConnection]:
    """The admin's hands on the clone (autocommit); the gateway connects as dsa_gateway through DSA_DB_URL."""
    monkeypatch.setenv("DSA_DB_URL", pg_dsn + " options='-c role=dsa_gateway'")
    conn = await connect(pg_dsn, autocommit=True)
    try:
        yield conn
    finally:
        await conn.close()


def ended(log: sc.Log, run: str, t: float, title: str) -> None:
    """A T0 run created at t that ended at t + 9 (its events are a day old by the database clock)."""
    log.start(run, t, "T0", title=title)
    log.add(run, t + 9, "run.completed", status="completed")


def live(log: sc.Log, run: str, t: float, title: str, note: str) -> None:
    """A T1 run created at t whose one step (the analyst's) is running, with a step.progress note."""
    log.start(run, t, "T1", title=title)
    log.add(run, t + 3, "run.planned", revision=1, digest=sc.SHA, reason="initial")
    log.add(run, t + 3, "run.started", status="running")
    log.add(run, t + 4, "step.ready", STEP, revision=1, attempt=1)
    log.add(run, t + 5, "step.started", STEP, revision=1, attempt=1, resource="batch")
    log.add(run, t + 6, "step.progress", STEP, revision=1, attempt=1, note=note)


async def seed(admin: psycopg.AsyncConnection, log: sc.Log, plans: dict, runs: dict[str, tuple[str, int | None]],
               irs: dict | None = None) -> None:
    """core.runs rows (status, minutes since the end by the database clock or None), the plans' revisions (`irs` replaces
    a run's ir) and the log's events, their ts kept."""
    await admin.execute("INSERT INTO core.projects (id, title) VALUES ('demo-proj', 'demo-proj') ON CONFLICT (id) DO NOTHING")
    for run, (status, ended_min) in runs.items():
        await admin.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile, "
                            "finished_at) VALUES (%s, 'demo-proj', 'T1', %s, '{}', 'cli', 'cloud_ok', 'free-proxy', "
                            "now() - %s * interval '1 minute')", (run, status, ended_min))
    for run, revisions in plans.items():
        for n, plan in revisions.items():
            ir = (irs or {}).get(run, plan.model_dump(mode="json"))
            await admin.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                                "VALUES (%s, %s, %s, %s, 'initial', 'approved')", (run, n, sc.SHA, Jsonb(ir)))
    for e in log.rows:
        await admin.execute("INSERT INTO core.events (run_id, seq, ts, kind, step_id, attempt, call_seq, actor, data) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (e.run_id, e.seq, e.ts, e.kind, e.step_id, e.attempt, e.call_seq, e.actor, Jsonb(e.data)))


async def gateway_room() -> StudioSnapshot:
    """`read_room` on a connection of the gateway's role, as the command opens one."""
    conn = await connect(conninfo_from_env("DSA_DB_URL"), application_name="dsa-gateway-team")
    async with conn:
        return await team.read_room(conn)


def analyst(snapshot: StudioSnapshot) -> AgentPresence:
    return snapshot.agents[AGENTS.index("analyst")]


async def test_pg_the_reply_is_the_room_and_an_open_studio_button_to_the_studio_route(chat, admin):
    api, app = await chat()
    sent = await ask(api, app)
    assert sent["text"] == IDLE_ROOM                                        # nothing in scope: the idle room
    ((button,),) = sent["reply_markup"]["inline_keyboard"]
    assert button == {"text": "Open studio", "web_app": {"url": URL + "/?r=%2Fstudio"}}
    assert parse_qs(urlsplit(button["web_app"]["url"]).query) == {"r": ["/studio"]}     # section 6.3's deep link


async def test_pg_without_a_console_url_the_reply_is_the_lines_without_a_button(chat, admin):
    api, app = await chat(console_url=None)
    sent = await ask(api, app)
    assert sent["text"] == IDLE_ROOM and "reply_markup" not in sent


async def test_pg_the_scope_is_the_live_runs_and_those_ended_less_than_10_minutes_ago_by_the_database_clock(chat, admin):
    log = sc.Log()
    ended(log, R_OLD, 0, "An old question")
    ended(log, R_NEW, 10, "A recent question")
    live(log, R_LIVE, 20, "Describe sales.csv", "running a cell")
    plans = sc.index(sc.plan(R_LIVE, sc.ONE_STEP, tier="T1"))
    await seed(admin, log, plans, {R_OLD: ("completed", 11), R_NEW: ("completed", 9), R_LIVE: ("running", None)})
    snapshot = await gateway_room()
    assert [chip.run_id for chip in snapshot.runs] == [R_NEW, R_LIVE]       # ended 11 minutes ago: out; 9 minutes ago: in
    events = [event for run in (R_NEW, R_LIVE) for event in await read_events(admin, run)]
    assert snapshot == projector.project(events, plans, snapshot.at, StudioScope())     # M7-8's fold of the rows read
    (now,) = await (await admin.execute("SELECT clock_timestamp()")).fetchone()
    assert max(e.ts for e in events) <= snapshot.at <= now                  # `at` is the database clock, after every event
    api, app = await chat()
    sent = await ask(api, app)
    assert "💭 analyst — Thinking · B · Describe the table" in sent["text"].splitlines()   # B: the old run takes no tag


async def test_pg_a_local_only_runs_note_never_reaches_the_reply_nor_a_cloud_ok_runs(chat, admin):
    log = sc.Log()
    live(log, R_CLOUD, 0, "Describe churn.csv", f"{SENTINEL} cloud")       # A: the analyst's first activity
    live(log, R_LIVE, 1, "Describe sales.csv", f"{SENTINEL} local")
    plans = sc.index(sc.plan(R_LIVE, sc.ONE_STEP, tier="T1", policy="local_only"), sc.plan(R_CLOUD, sc.ONE_STEP, tier="T1"))
    await seed(admin, log, plans, {R_LIVE: ("running", None), R_CLOUD: ("running", None)})
    notes = {a.run_id: a.note for a in analyst(await gateway_room()).activities}
    assert notes == {R_LIVE: None, R_CLOUD: f"{SENTINEL} cloud"}            # withheld by the fold; the cloud_ok one is there
    api, app = await chat()
    sent = await ask(api, app)
    assert "💭 analyst — Thinking · A · Describe the table" in sent["text"].splitlines()
    assert SENTINEL not in str(api.calls)


async def test_pg_a_plan_revision_that_does_not_validate_is_told_as_a_failure_never_an_invented_room(chat, admin, caplog):
    log = sc.Log()
    live(log, R_LIVE, 0, "Describe sales.csv", SENTINEL)
    plans = sc.index(sc.plan(R_LIVE, sc.ONE_STEP, tier="T1"))
    await seed(admin, log, plans, {R_LIVE: ("running", None)}, irs={R_LIVE: {"steps": SENTINEL}})
    api, app = await chat()
    sent = await ask(api, app)
    assert sent["text"] == FAILED.format("ValidationError") and "reply_markup" not in sent
    assert "team: the runs could not be read (ValidationError)" in caplog.text and SENTINEL not in caplog.text
