"""The chat command `/team`: the Agent Studio's room in one message (docs/contracts/M7.md §9.4, §8.7, M7-D22;
docs/AGENT_STUDIO.md:323-325; M7-9).

Contract:
- `read_room(conn)` folds every run in scope with M7-8's library, scoped as the api's studio service scopes them
  (`snapshot(scope = all)`): the runs of core.runs that are not terminal or ended less than 10 minutes ago by the database
  clock (`studio.service.KEEP_ENDED_S`), each run's events by `read_events` in seq order, then their plan revisions (read
  after the events, so every revision an event names is there; 0070 grants the gateway core.plan_revisions), and `at` the
  database clock read last, so no folded event is later than it; then `projector.project(events, plans, at, StudioScope())`.
- `render(snapshot)` is one line per agent, all seven in catalogue order: the state's glyph, the agent, the state's label
  (AGENT_STUDIO §4's icon and label, `SHOWN`) and, for an agent with an activity, its first one's run tag and title, each
  run of whitespace (line breaks included) one space, cut to 40 characters (the first activity is the one its state comes
  from, P4). Only §4's first-row fields (titles, states,
  tags): no note, prompt, summary, message or event data, under every policy. Seven lines of bounded parts: at most 4,096
  UTF-16 units (`tg_len`).
- `reply` (the `/team` callback) reads with its own connection as the gateway's role (`DSA_DB_URL`, as `/logout` and
  `/upload` do; never through GatewayStore), then sends the lines and, with `console_url` set, an "Open studio" `web_app`
  button to `menu.deep_link(console_url, "/studio")`; without it, the lines alone. A database error, or a row that does not
  validate, is logged by its type alone and told to the owner as /team's failure: never an empty or invented room.
- `commands(config)` gives `handlers.register` the command's name and its PTB callback; only the owner's private chat
  reaches it (the access handler, M2a §9.3).
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from functools import partial

import psycopg
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update, WebAppInfo
from telegram.ext import ContextTypes

from ds_agents.db.pool import connect, conninfo_from_env
from ds_agents.events.listen import read_events
from ds_agents.gateway.config import GatewayConfig
from ds_agents.gateway.menu import deep_link
from ds_agents.payloads import cut_chars
from ds_agents.plan.ir import PlanRevision
from ds_agents.studio import projector
from ds_agents.studio.models import StudioScope, StudioSnapshot
from ds_agents.studio.service import KEEP_ENDED_S

__all__ = ["SHOWN", "commands", "read_room", "render", "reply"]

log = logging.getLogger("ds_agents.gateway")

BUTTON = "Open studio"
FAILED = "⚠️ /team failed: the runs could not be read ({})."
TITLE_CHARS = 40
# AGENT_STUDIO §4's "Icon and label" column, the label being its part before " · "; idle has no icon there: a plain ring
SHOWN: dict[str, tuple[str, str]] = {
    "waiting_owner": ("✋", "Needs you"), "blocked": ("⛔", "Blocked"), "paused": ("⏸", "Paused"),
    "handing_off": ("↗", "Handing off"), "reviewing": ("🔍", "Reviewing"), "working": ("⚙", "Working"),
    "thinking": ("💭", "Thinking"), "queued": ("⏳", "Queued"), "waiting": ("⋯", "Waiting"), "done": ("✓", "Done"),
    "idle": ("○", "Idle")}
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
# studio/service.py's scope query (its _RUNS), the runs only
_RUNS = ("SELECT id FROM core.runs WHERE status NOT IN ('completed', 'failed', 'cancelled') "
         "OR COALESCE(finished_at, updated_at) > now() - make_interval(secs => %s) ORDER BY created_at, id")
_PLANS = "SELECT run_id, revision, ir FROM core.plan_revisions WHERE run_id = ANY(%s)"


async def read_room(conn: psycopg.AsyncConnection) -> StudioSnapshot:
    """The room of every run in scope, folded by M7-8's projector at the database's time (scope all)."""
    runs = [run for (run,) in await (await conn.execute(_RUNS, (KEEP_ENDED_S,))).fetchall()]
    events = [event for run in runs for event in await read_events(conn, run)]
    plans: dict[str, dict[int, PlanRevision]] = {}
    for run, revision, ir in await (await conn.execute(_PLANS, (runs,))).fetchall():
        plans.setdefault(run, {})[revision] = PlanRevision.model_validate(ir)
    (at,) = await (await conn.execute("SELECT clock_timestamp()")).fetchone()
    return projector.project(events, plans, at, StudioScope())


def render(snapshot: StudioSnapshot) -> str:
    lines = []
    for presence in snapshot.agents:
        glyph, label = SHOWN[presence.state]
        line = f"{glyph} {presence.agent} — {label}"
        if presence.activities:
            first = presence.activities[0]
            title = " ".join(first.title.split())        # free text: a line break would split the line or fake another
            line += f" · {first.run_tag} · {cut_chars(title, TITLE_CHARS)}"
        lines.append(line)
    return "\n".join(lines)


async def reply(config: GatewayConfig, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    try:
        conn = await connect(conninfo_from_env("DSA_DB_URL"), application_name="dsa-gateway-team")
        async with conn:                                 # one transaction of reads only, closed on exit
            room = await read_room(conn)
    except (psycopg.Error, OSError, ValueError) as error:   # ValueError: a row pydantic refuses; its text can quote the row
        log.error("team: the runs could not be read (%s)", type(error).__name__)
        await context.bot.send_message(chat_id, FAILED.format(type(error).__name__), link_preview_options=_NO_PREVIEW)
        return
    markup = None
    if config.console_url is not None:
        url = deep_link(config.console_url, "/studio")
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(BUTTON, web_app=WebAppInfo(url=url))]])
    await context.bot.send_message(chat_id, render(room), reply_markup=markup, link_preview_options=_NO_PREVIEW)


def commands(config: GatewayConfig) -> tuple[tuple[str, Callable[..., Awaitable[None]]], ...]:
    """The command's name and its PTB callback, for `handlers.register`."""
    return (("team", partial(reply, config)),)
