"""The run-status widget (docs/contracts/M2a.md §16 Revision 1): the state and its fit, the widget file's limits, the two Bot
API calls over the fake, the configuration variable, and the card follower's widget branch.

The follower runs here on an in-memory pool (`FakeDb` answers the follower's own SQL constants), so these tests need no
database: the widget branch adds no SQL statement. `contracts/golden/widget_progress.v1.json` and
`contracts/schemas/widget_progress_state.v1.json` are written by `DSA_WRITE_SCHEMAS=1` and compared otherwise."""
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import zlib
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram.error import BadRequest

from ds_agents.gateway import outbox_consumer as oc
from ds_agents.gateway import widgets
from ds_agents.gateway.cards import STEP_GLYPH, CardEvent, CardState, RunView, fold, render_progress
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.gateway.outbox_consumer import CardFollower, ChatGate, markup
from ds_agents.gateway.widgets import ProgressState, check_widget_html, progress_html, progress_view
from ds_agents.plan.canonical import digest
from tests.gateway.fakebot import OWNER_ID, TOKEN, FakeBotApi, make_bot

ROOT = Path(__file__).resolve().parents[2]
CARDS = json.loads((ROOT / "contracts" / "golden" / "progress_card.v1.json").read_text(encoding="utf-8"))["cases"]
GOLDEN = ROOT / "contracts" / "golden" / "widget_progress.v1.json"
SCHEMA = ROOT / "contracts" / "schemas" / "widget_progress_state.v1.json"
HTML = (ROOT / "src" / "ds_agents" / "gateway" / "widget_progress.html").read_text(encoding="utf-8")
RUN, OTHER = "run_01JF0000000000000000000001", "run_01JF0000000000000000000002"
WRITE = os.environ.get("DSA_WRITE_SCHEMAS") == "1"


def folded(run_id, events):
    state = CardState.empty(run_id)
    for e in events:
        state = fold(state, CardEvent(e["seq"], e["kind"], e.get("step_id"), e.get("attempt"), e.get("data")))
    return state


def view_of(case):
    run = RunView(**case["run"])
    state = folded(run.id, case["events"])
    spend = None if case["spend_usd"] is None else Decimal(case["spend_usd"])
    return progress_view(run, state, spend, render_progress(run, state, spend, console_url=case["console_url"]).buttons)


def dump(buttons):
    return [[b.model_dump(mode="json", exclude_none=True) for b in row] for row in buttons]


def cases():
    out = []
    for case in CARDS:
        view = view_of(case)
        out.append({"name": case["name"], "chat_data": view.chat_data, "caption": view.caption, "buttons": dump(view.buttons),
                    "sha256": view.sha256})
    return out


# --- the state, the caption and the golden ----------------------------------------------------------------------------------


def test_the_golden_is_the_builders_output_and_names_the_widget_files_sha():
    built = {"source": "docs/contracts/M2a.md section 16, Revision 1. For each case of progress_card.v1.json: the widget's "
                       "chat_data, caption, buttons and render sha; html_sha256 is the sha256 of gateway/widget_progress.html. "
                       "Written by DSA_WRITE_SCHEMAS=1 from gateway/widgets.py and read through against the revision.",
             "html_sha256": hashlib.sha256(HTML.encode("utf-8")).hexdigest(), "cases": cases()}
    if WRITE:
        GOLDEN.write_bytes((json.dumps(built, indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == json.loads(json.dumps(built))


def test_the_schema_file_is_the_models_schema():
    expected = (json.dumps(ProgressState.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if WRITE:
        SCHEMA.write_bytes(expected)
    assert SCHEMA.read_bytes() == expected


@pytest.mark.parametrize("case", CARDS, ids=[c["name"] for c in CARDS])
def test_a_state_validates_fits_and_shows_nothing_the_text_card_does_not(case):
    view = view_of(case)
    assert len(view.chat_data.encode("utf-8")) <= widgets.STATE_MAX_BYTES
    state = ProgressState.model_validate_json(view.chat_data)             # extra keys are forbidden
    assert view_of(case).chat_data == view.chat_data                      # the same inputs give the same bytes
    assert view.caption.split("\n")[:2] == case["text"].split("\n")[:2]   # the text card's first two lines
    assert dump(view.buttons) == case["buttons"]
    assert view.sha256 == digest({"caption": view.caption, "chat_data": view.chat_data, "buttons": case["buttons"]})
    for value in (state.title, state.eta, state.spend, state.note, state.err, *(s.d for s in state.steps)):
        assert value is None or value in case["text"]
    if not state.more:                                                    # every step of the card, in its order
        ids = [s.i for s in state.steps]
        assert ids[-20:] == [i for i, _ in folded(case["run"]["id"], case["events"]).steps][-20:]


def test_a_secret_shaped_error_is_scrubbed_in_the_state_and_the_caption():
    secret = "Bearer " + "b" * 40
    state = fold(CardState.empty(RUN), CardEvent(1, "run.failed", data={"reason": f"upstream said {secret}"}))
    view = progress_view(RunView(RUN, "Churn", "T1", "failed"), state, None, ())
    assert "b" * 40 not in view.chat_data and "b" * 40 not in view.caption
    assert view.caption.count("\n") == 2 and "⚠️ upstream said" in view.caption


def long_run(steps: int, *, title: str = "Churn 🚀 Հայերեն", step: str = "analyst.very_long_step_name_{:02d}") -> CardState:
    state = CardState.empty(RUN)
    for n in range(steps):
        state = fold(state, CardEvent(n + 1, "step.started", step.format(n), 1))
    return fold(state, CardEvent(steps + 1, "step.progress", data={"note": "fitting the model " * 8}))


def test_a_long_run_fits_by_dropping_the_note_then_the_oldest_steps_and_counts_them():
    view = progress_view(RunView(RUN, "Churn 🚀 Հայերեն", "T2", "running"), long_run(25), None, ())
    state = ProgressState.model_validate_json(view.chat_data)
    assert len(view.chat_data.encode("utf-8")) <= widgets.STATE_MAX_BYTES
    assert state.note is None and state.title == "Churn 🚀 Հայերեն"
    assert state.more == 25 - len(state.steps) > 0
    assert state.steps[-1].i == "analyst.very_long_step_name_24"          # the newest stay


def test_more_steps_than_the_widget_shows_are_counted_before_the_fit():
    view = progress_view(RunView(RUN, "x", "T2", "running"), long_run(widgets.MAX_WIDGET_STEPS + 5, step="s{}"), None, ())
    state = ProgressState.model_validate_json(view.chat_data)
    assert len(state.steps) + state.more == widgets.MAX_WIDGET_STEPS + 5
    assert state.steps[-1].i == f"s{widgets.MAX_WIDGET_STEPS + 4}"


def test_the_fit_ends_for_degenerate_inputs():
    wide = "🚀" * 300                                                      # 4 bytes each: cutting the error is enough
    state = fold(long_run(3, step=wide + "{}"), CardEvent(9, "run.failed", data={"reason": wide}))
    view = progress_view(RunView(RUN, wide, "T1", "failed"), state, None, ())
    parsed = ProgressState.model_validate_json(view.chat_data)
    assert len(view.chat_data.encode("utf-8")) <= widgets.STATE_MAX_BYTES
    assert parsed.steps == () and parsed.more == 3 and len(parsed.err) == 100 and len(parsed.title) == 80
    escaped = "\x01" * 300                                                # 6 bytes each in JSON: the title is cut too
    state = fold(CardState.empty(RUN), CardEvent(1, "run.failed", data={"reason": escaped}))
    view = progress_view(RunView(RUN, escaped, "T1", "failed"), state, None, ())
    parsed = ProgressState.model_validate_json(view.chat_data)
    assert len(view.chat_data.encode("utf-8")) <= widgets.STATE_MAX_BYTES
    assert len(parsed.err) == 100 and len(parsed.title) == 30


# --- the widget file -------------------------------------------------------------------------------------------------------


def test_the_widget_file_is_within_telegrams_limits_and_progress_html_returns_it():
    raw = HTML.encode("utf-8")
    assert 1 <= len(raw) <= 32768 and len(zlib.compress(raw, 9)) <= 4096 and "\x00" not in HTML
    assert (widgets.HTML_MAX_BYTES, widgets.HTML_MAX_ZLIB_BYTES, widgets.STATE_MAX_BYTES, widgets.CAPTION_MAX) == (
        32768, 4096, 1024, 1024)
    assert progress_html() == HTML


@pytest.mark.parametrize("html, word", [("", "bytes"), ("x" * 32769, "bytes"), ("a\x00b", "NUL"),
                                        (os.urandom(6000).hex(), "compressed")])
def test_check_widget_html_names_the_broken_limit(html, word):
    with pytest.raises(ValueError, match=word):
        check_widget_html(html)


@pytest.mark.parametrize("banned", ["innerHTML", "eval", "Function(", "request(", "openLink", "openTelegramLink", "wallet",
                                    "localStorage", "sessionStorage", "fetch", "XMLHttpRequest", "http", "Date", "setInterval",
                                    "setTimeout", "<script src", "<link", "@import", "url("])
def test_the_widget_only_draws(banned):
    assert banned not in HTML


SCRIPT = HTML[HTML.index("<script>") + len("<script>"):HTML.rindex("</script>")]


def test_the_widgets_script_uses_only_the_names_it_uses_today():
    """An allowlist, not a denylist: a new member, global or computed access (`W["req" + "uest"]`) fails here."""
    assert HTML.count("<script") == 1 and not re.search(r"<a[\s>]|href|src\s*=|\bon\w+\s*=", HTML, re.IGNORECASE)
    members = {"getElementById", "textContent", "hidden", "parse", "chatData", "filter", "join", "forEach", "createElement",
               "className", "appendChild", "createTextNode", "onEvent", "ready", "TelegramWidget",
               "v", "title", "ref", "tier", "label", "steps", "s", "i", "a", "d", "more", "eta", "spend", "note", "err"}
    assert set(re.findall(r"\.([A-Za-z_]\w*)", SCRIPT)) <= members
    free = {"Boolean", "JSON", "MARK", "W", "document", "window", "draw", "el", "put", "d", "e", "id", "li", "list", "mark",
            "node", "step", "text", "title", "null", "catch", "function", "if", "return", "try", "typeof", "var", *STEP_GLYPH}
    assert set(re.findall(r"(?<![.\w])([A-Za-z_]\w*)", re.sub(r'"[^"]*"', "", SCRIPT))) <= free
    assert re.findall(r"([\w)\]\"'])\s*\[", SCRIPT) == ["K", "K"] and SCRIPT.count("MARK[") == 2    # MARK[step.s] only


# Runs the widget's <script> against a DOM that records every HTML, attribute, link or network sink it is handed.
DOM_STUB = """
const log = {created: [], sinks: [], nodes: {}};
function node(tag) {
  const n = {tag, children: [], hidden: false, _text: "", _class: ""};
  for (const bad of ["innerHTML", "outerHTML", "src", "href", "onclick", "onerror"]) {
    Object.defineProperty(n, bad, {set(v) { log.sinks.push([tag, bad, v]); }, get() { return ""; }});
  }
  n.setAttribute = (k, v) => log.sinks.push([tag, "setAttribute:" + k, v]);
  n.insertAdjacentHTML = (p, v) => log.sinks.push([tag, "insertAdjacentHTML", v]);
  Object.defineProperty(n, "textContent", {set(v) { n._text = String(v); n.children = []; }, get() { return n._text; }});
  Object.defineProperty(n, "className", {set(v) { n._class = String(v); }, get() { return n._class; }});
  n.appendChild = (c) => { n.children.push(c); return c; };
  return n;
}
const ids = {};
globalThis.document = {
  getElementById(id) { return ids[id] || (ids[id] = node("#" + id)); },
  createElement(tag) { log.created.push(tag); return node(tag); },
  createTextNode(t) { return {tag: "#text", _text: String(t)}; },
  write(v) { log.sinks.push(["document", "write", v]); },
};
const handlers = {};
globalThis.window = {TelegramWidget: {chatData: CHAT_DATA, onEvent(n, f) { handlers[n] = f; }, ready() {}},
                     open(u) { log.sinks.push(["window", "open", u]); }};
for (const net of ["fetch", "XMLHttpRequest", "WebSocket"]) globalThis[net] = () => log.sinks.push(["global", net]);
new Function(SCRIPT)();
function dump(n) { return {tag: n.tag, text: n._text, cls: n._class, hidden: n.hidden, children: (n.children || []).map(dump)}; }
for (const id of Object.keys(ids)) log.nodes[id] = dump(ids[id]);
log.events = Object.keys(handlers);
process.stdout.write(JSON.stringify(log));
"""
HOSTILE = "<img src=x onerror=alert(1)></script><script>fetch(\"https://evil\")</script>javascript:alert(1)"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("status", ["running", "failed"])
def test_hostile_state_reaches_the_dom_only_as_text(status):
    state = fold(CardState.empty(RUN), CardEvent(1, "step.started", HOSTILE[:40], 2))
    state = fold(state, CardEvent(2, "step.degraded", "s2", 1, {"degradation": HOSTILE}))
    state = fold(state, CardEvent(3, "step.progress", data={"note": HOSTILE}))
    if status == "failed":
        state = fold(state, CardEvent(4, "run.failed", data={"reason": HOSTILE}))
    view = progress_view(RunView(RUN, HOSTILE, "T1", status), state, Decimal("1.5"), ())
    program = DOM_STUB.replace("CHAT_DATA", json.dumps(view.chat_data)).replace("SCRIPT)", json.dumps(SCRIPT) + ")")
    out = subprocess.run(["node", "-"], input=program, capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    log = json.loads(out.stdout)
    assert log["sinks"] == [] and set(log["created"]) <= {"li", "b"} and log["events"] == ["chatDataChanged"]
    assert log["nodes"]["t"]["text"] == json.loads(view.chat_data)["title"] and len(log["nodes"]["s"]["children"]) == 2


def test_the_widget_knows_every_step_state_and_reads_only_the_states_keys():
    for state in STEP_GLYPH:
        assert f"{state}:" in HTML
    for key in ("title", "ref", "tier", "label", "steps", "more", "eta", "spend", "note", "err"):
        assert key in ProgressState.model_fields and f"d.{key}" in HTML
    assert "textContent" in HTML and "chatDataChanged" in HTML


# --- the configuration variable --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw, expected", [(None, frozenset()), ("", frozenset()), (" off ", frozenset()), ("OFF", frozenset()),
                                           ("progress", frozenset({"progress"})), (" Progress ", frozenset({"progress"}))])
def test_the_widgets_variable(raw, expected, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    env = {"DSA_TELEGRAM_BOT_TOKEN": "tok:en", "DSA_TAG_KEY": secrets.token_hex(32)} | (
        {} if raw is None else {"DSA_TELEGRAM_WIDGETS": raw})
    assert GatewayConfig.from_env(env).widgets == expected


def test_a_bad_widgets_value_is_refused_by_name_never_by_value(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    with pytest.raises(GatewayConfigError) as refused:
        GatewayConfig.from_env({"DSA_TELEGRAM_BOT_TOKEN": "tok:en", "DSA_TELEGRAM_WIDGETS": "everything"})
    assert "DSA_TELEGRAM_WIDGETS" in str(refused.value) and "everything" not in str(refused.value)


# --- the Bot API calls -----------------------------------------------------------------------------------------------------


@pytest.fixture
def api():
    return FakeBotApi()


@pytest.fixture
async def bot(api):
    async with make_bot(api) as bot:
        yield bot


def a_view(status="running", note=None, console=None):
    run = RunView(RUN, "Churn model", "T1", status)
    state = fold(CardState.empty(RUN), CardEvent(1, "step.started", "profile", 1))
    if note:
        state = fold(state, CardEvent(2, "step.progress", data={"note": note}))
    return progress_view(run, state, None, render_progress(run, state, None, console_url=console).buttons)


async def test_send_progress_posts_send_widget_and_returns_the_message_id(api, bot):
    view = a_view(console="https://console.example.com")
    message_id = await widgets.send_progress(bot, OWNER_ID, HTML, view, markup(view.buttons))
    (sent,) = api.calls_to("sendWidget")
    assert (OWNER_ID, message_id) in api.messages
    assert sent["chat_id"] == OWNER_ID and sent["html"] == HTML and sent["chat_data"] == view.chat_data
    assert sent["caption"] == view.caption and str(sent["protect_content"]).lower() == "true"
    assert [b["text"] for b in sent["reply_markup"]["inline_keyboard"][0]] == ["⏹ Cancel", "Open in console"]
    assert not {"allow_queries", "is_shared", "public_data", "parse_mode"} & set(sent)


async def test_edit_progress_edits_only_what_changed_and_a_card_from_the_database_gets_both(api, bot):
    first = a_view()
    message_id = await widgets.send_progress(bot, OWNER_ID, HTML, first, markup(first.buttons))
    shown = (first.chat_data, first.caption_sha256)
    assert await widgets.edit_progress(bot, OWNER_ID, message_id, first, shown, markup(first.buttons)) is True
    assert api.calls_to("editMessageWidgetData") == api.calls_to("editMessageCaption") == []
    noted = a_view(note="fitting")
    assert await widgets.edit_progress(bot, OWNER_ID, message_id, noted, shown, markup(noted.buttons)) is True
    (data,) = api.calls_to("editMessageWidgetData")
    assert data == {"chat_id": OWNER_ID, "message_id": message_id, "chat_data": noted.chat_data}
    assert api.calls_to("editMessageCaption") == []                       # the caption and the buttons are the same
    done = a_view(status="completed")
    assert await widgets.edit_progress(bot, OWNER_ID, message_id, done, (noted.chat_data, noted.caption_sha256), None) is True
    (caption,) = api.calls_to("editMessageCaption")
    assert caption["caption"].startswith("✅ Churn model") and "reply_markup" not in caption
    api.calls.clear()                                                     # unknown what is shown: both, "not modified" is fine
    assert await widgets.edit_progress(bot, OWNER_ID, message_id, done, None, None) is True
    assert len(api.calls_to("editMessageWidgetData")) == len(api.calls_to("editMessageCaption")) == 1


async def test_edit_progress_says_gone_for_a_missing_message_and_raises_for_a_text_message(api, bot):
    view = a_view()
    message_id = await widgets.send_progress(bot, OWNER_ID, HTML, view, None)
    api.forget_message(OWNER_ID, message_id)
    assert await widgets.edit_progress(bot, OWNER_ID, message_id, a_view(note="x"), None, None) is False
    assert api.calls_to("editMessageCaption") == []
    text = await bot.send_message(OWNER_ID, "a text card")
    with pytest.raises(BadRequest):
        await widgets.edit_progress(bot, OWNER_ID, text.message_id, view, None, None)


# --- the card follower's widget branch, on an in-memory pool ---------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    async def fetchall(self):
        return list(self._rows)


class FakeDb:
    """What the follower reads and writes, keyed by its SQL constants; `connection()` is the pool's."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.events: dict[str, list] = {}
        self.cards: dict[str, list] = {}          # run_id -> [message_id, sha, gone]

    def connection(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def add_run(self, run_id=RUN, *, tier="T1", status="running", title="Churn model", policy="cloud_ok"):
        self.runs[run_id] = {"title": title, "tier": tier, "status": status, "policy": policy}
        self.events[run_id] = []

    def event(self, kind, step_id=None, attempt=None, run_id=RUN, **data):
        events = self.events[run_id]
        events.append(SimpleNamespace(seq=len(events) + 1, kind=kind, step_id=step_id, attempt=attempt, data=data))

    def _by_message(self, message_id):
        return next(card for card in self.cards.values() if card[0] == message_id)

    async def execute(self, sql, params=()):
        if sql is oc._RUN:
            run = self.runs.get(params[0])
            return _Rows([(run["title"], run["tier"], run["status"], len(self.events[params[0]]), None, run["policy"])]
                         if run else [])
        if sql is oc._CARD:
            card = self.cards.get(params[1])
            return _Rows([tuple(card)] if card else [])
        if sql is oc._NEW_CARD:
            self.cards[params[2]] = [params[1], params[3], False]
        elif sql is oc._EDITED:
            self._by_message(params[2])[1] = params[0]
        elif sql is oc._GONE:
            self._by_message(params[1])[2] = True
        elif sql is oc._POLL:
            return _Rows([(run_id, len(events)) for run_id, events in self.events.items()])
        else:
            raise AssertionError(f"a statement the fake does not know: {sql}")
        return _Rows([])


@pytest.fixture
def db(monkeypatch):
    db = FakeDb()

    async def read_events(_conn, run_id, *, after_seq):
        return [e for e in db.events[run_id] if e.seq > after_seq]

    monkeypatch.setattr(oc, "read_events", read_events)
    return db


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def follower(db, bot, clock):
    return CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock, widgets=True)


async def step(follower, clock, run_id=RUN, seconds=5.0):
    clock.t += seconds
    follower.mark(run_id)
    await follower.tick()


async def shown_widget(follower, db, api, clock):
    db.add_run()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    (sent,) = api.calls_to("sendWidget")
    return sent, db.cards[RUN][0]


async def test_with_the_flag_off_no_widget_method_is_called(db, bot, api, clock):
    follower = CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock)
    db.add_run()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    db.event("step.completed", "profile", 1)
    await step(follower, clock)
    assert [name for name, _ in api.calls if name != "getMe"] == ["sendMessage", "editMessageText"]
    assert db.cards[RUN][1] == render_progress(RunView(RUN, "Churn model", "T1", "running"), follower._cards[RUN].state, None,
                                               console_url=None).sha256


async def test_the_first_fold_sends_one_widget_recorded_as_the_progress_card(follower, db, api, clock):
    sent, message_id = await shown_widget(follower, db, api, clock)
    state = ProgressState.model_validate_json(sent["chat_data"])
    assert sent["html"] == HTML and sent["chat_id"] == OWNER_ID and str(sent["protect_content"]).lower() == "true"
    assert sent["caption"] == "🔄 Churn model\n…000001 · T1 · running"
    assert [(s.i, s.s) for s in state.steps] == [("profile", "running")] and state.label == "running"
    assert sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"run:cancel:{RUN}"
    assert api.calls_to("sendMessage") == []
    assert db.cards[RUN] == [message_id, digest({"caption": sent["caption"], "chat_data": sent["chat_data"],
                                                 "buttons": [[{"text": "⏹ Cancel", "callback_data": f"run:cancel:{RUN}"}]]}),
                             False]


async def test_an_event_edits_the_data_only_and_a_status_change_edits_the_caption_too(follower, db, api, clock):
    _, message_id = await shown_widget(follower, db, api, clock)
    sha = db.cards[RUN][1]
    db.event("step.completed", "profile", 1)
    await step(follower, clock)
    (data,) = api.calls_to("editMessageWidgetData")
    assert data["message_id"] == message_id and '"s":"succeeded"' in data["chat_data"]
    assert api.calls_to("editMessageCaption") == [] and db.cards[RUN][1] != sha
    await step(follower, clock)                                           # nothing changed: no call
    assert len(api.calls_to("editMessageWidgetData")) == 1
    db.runs[RUN]["status"] = "completed"
    db.event("run.completed")
    await step(follower, clock)
    (caption,) = api.calls_to("editMessageCaption")
    assert caption["caption"] == "✅ Churn model\n…000001 · T1 · done" and "reply_markup" not in caption    # Cancel is gone
    assert len(api.calls_to("editMessageWidgetData")) == 2 and RUN not in follower._cards
    assert api.calls_to("editMessageText") == [] and api.calls_to("sendMessage") == []


async def test_updates_inside_the_window_are_coalesced_into_one_widget_edit(follower, db, api, clock):
    await shown_widget(follower, db, api, clock)
    for name in ("a", "b", "c"):
        db.event("step.started", name, 1)
        await step(follower, clock, seconds=0.5)
    assert api.calls_to("editMessageWidgetData") == []
    clock.t += 3
    await follower.tick()
    (data,) = api.calls_to("editMessageWidgetData")
    assert all(f'"i":"{name}"' in data["chat_data"] for name in "abc")


async def test_a_t0_run_keeps_the_text_card(follower, db, api, clock):
    db.add_run(tier="T0")
    db.event("step.started", "answer", 1)
    await step(follower, clock)
    assert len(api.calls_to("sendMessage")) == 1 and api.calls_to("sendWidget") == []


FAILURE = "error: KeyError: 'ZQX-ERR-SENTINEL-4417' in column email"


@pytest.mark.parametrize("policy", ["local_only", "redacted", "cloud_ok"])
async def test_a_failed_runs_widget_shows_its_failure_message_only_under_cloud_ok(follower, db, api, clock, policy):
    # round 4, ruling 3 (A3-4): the widget's state and caption follow the problem card's rule, as the text card does
    db.add_run(policy=policy)
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    db.runs[RUN]["status"] = "failed"
    db.event("run.failed", reason=FAILURE)
    await step(follower, clock)
    (data,) = api.calls_to("editMessageWidgetData")
    (caption,) = api.calls_to("editMessageCaption")
    kept = f"The details stay on the PC under {policy}: open the run in the console or the logs."
    shown = FAILURE if policy == "cloud_ok" else kept
    assert ProgressState.model_validate_json(data["chat_data"]).err == shown
    assert caption["caption"].splitlines() == ["❌ Churn model", "…000001 · T1 · failed", f"⚠️ {shown}"]
    assert ("ZQX" in data["chat_data"] + caption["caption"]) == (policy == "cloud_ok")


async def test_a_gone_widget_gets_gone_and_is_never_edited_again(follower, db, api, clock):
    _, message_id = await shown_widget(follower, db, api, clock)
    api.forget_message(OWNER_ID, message_id)
    for name in ("a", "b"):
        db.event("step.started", name, 1)
        await step(follower, clock)
    assert len(api.calls_to("editMessageWidgetData")) == 1 and db.cards[RUN][2] is True
    assert len(api.calls_to("sendWidget")) == 1 and api.calls_to("sendMessage") == []


async def test_retry_after_blocks_the_chat_and_the_widget_is_edited_once_it_ends(follower, db, api, clock):
    await shown_widget(follower, db, api, clock)
    api.fail("editMessageWidgetData", "retry_after", retry_after=30)
    db.event("step.completed", "profile", 1)
    await step(follower, clock)
    await step(follower, clock, seconds=20)
    assert len(api.calls_to("editMessageWidgetData")) == 1                # blocked
    await step(follower, clock, seconds=11)
    assert len(api.calls_to("editMessageWidgetData")) == 2 and api.calls_to("sendMessage") == []


@pytest.mark.parametrize("kind", ["bad_request", "not_faked"])
async def test_a_refused_send_is_widgets_unavailable_one_notice_then_text_cards(follower, db, api, clock, caplog, kind):
    if kind == "bad_request":
        api.fail("sendWidget", "bad_request", description="WIDGET_HTML_INVALID", times=5)
    else:
        api._m_sendWidget = None                                          # a Bot API that does not know the method: 404
    with caplog.at_level(logging.WARNING, logger="ds_agents.gateway"):
        db.add_run()
        db.event("step.started", "profile", 1)
        await step(follower, clock)
        db.add_run(OTHER, title="Second")
        db.event("step.started", "a", 1, run_id=OTHER)
        await step(follower, clock, OTHER)
        db.event("step.completed", "profile", 1)
        await step(follower, clock)
    texts = api.texts(OWNER_ID)
    error = "BadRequest" if kind == "bad_request" else "EndPointNotFound"
    assert texts[0] == widgets.UNAVAILABLE.format(error=error) and texts[0].startswith("⚠️ widgets_unavailable")
    assert texts[1].startswith("🔄 Churn model") and texts[2].startswith("🔄 Second") and len(texts) == 3
    assert len(api.calls_to("sendWidget")) == 1 and len(api.calls_to("editMessageText")) == 1
    assert sum("widgets_unavailable" in r.message for r in caplog.records) == 1
    assert db.cards[RUN][1] == follower._cards[RUN].sha and TOKEN not in caplog.text


async def test_a_refused_edit_of_a_widget_is_one_notice_and_the_run_is_dropped(follower, db, api, clock, caplog):
    await shown_widget(follower, db, api, clock)
    api.fail("editMessageWidgetData", "bad_request", description="WIDGET_DATA_INVALID")
    with caplog.at_level(logging.WARNING, logger="ds_agents.gateway"):
        for name in ("a", "b"):
            db.event("step.started", name, 1)
            await step(follower, clock)
    assert api.texts(OWNER_ID) == [widgets.UNAVAILABLE.format(error="BadRequest")]
    assert len(api.calls_to("editMessageWidgetData")) == 1 and api.calls_to("editMessageText") == []
    assert sum("dropped until the next start" in r.message for r in caplog.records) == 1
    db.add_run(OTHER, title="Second")                                     # later runs get text cards
    db.event("step.started", "a", 1, run_id=OTHER)
    await step(follower, clock, OTHER)
    assert api.texts(OWNER_ID)[-1].startswith("🔄 Second") and len(api.calls_to("sendWidget")) == 1


async def test_a_widget_already_shown_stays_a_widget_after_widgets_unavailable(follower, db, api, clock):
    _, message_id = await shown_widget(follower, db, api, clock)
    api.fail("sendWidget", "bad_request", description="WIDGET_HTML_INVALID")
    db.add_run(OTHER, title="Second")
    db.event("step.started", "a", 1, run_id=OTHER)
    await step(follower, clock, OTHER)                                    # refused: the notice, then Second's text card
    db.event("step.completed", "profile", 1)
    await step(follower, clock)
    (data,) = api.calls_to("editMessageWidgetData")
    assert data["message_id"] == message_id and api.calls_to("editMessageText") == []
    api.fail("editMessageWidgetData", "bad_request", description="WIDGET_DATA_INVALID")
    db.event("step.started", "b", 1)
    await step(follower, clock)                                           # refused too: dropped, and no second notice
    assert sum(t.startswith("⚠️ widgets_unavailable") for t in api.texts(OWNER_ID)) == 1


async def test_a_widget_file_that_breaks_a_limit_is_widgets_unavailable_before_any_send(follower, db, api, clock, monkeypatch):
    def broken():
        raise ValueError("the widget HTML is 5000 bytes compressed; Telegram takes at most 4096")

    monkeypatch.setattr(widgets, "progress_html", broken)
    db.add_run()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    assert api.calls_to("sendWidget") == []
    notice, card = api.texts(OWNER_ID)
    assert notice == widgets.UNAVAILABLE.format(error="ValueError") and card.startswith("🔄 Churn model")


async def test_a_text_card_from_before_the_flag_is_edited_as_text_without_a_notice(follower, db, api, bot, clock):
    old = await bot.send_message(OWNER_ID, "an old text render")
    db.add_run()
    db.cards[RUN] = [old.message_id, "stale", False]
    api.calls.clear()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    db.event("step.completed", "profile", 1)
    await step(follower, clock)
    assert [name for name, _ in api.calls] == ["editMessageWidgetData", "editMessageText", "editMessageText"]
    assert "✅ profile" in api.calls_to("editMessageText")[-1]["text"] and api.calls_to("sendMessage") == []
    assert follower._widgets is True and db.cards[RUN][1] == follower._cards[RUN].sha


async def test_a_widget_from_before_a_restart_gets_both_edits_once(db, bot, api, clock):
    first = CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock, widgets=True)
    await shown_widget(first, db, api, clock)
    db.event("step.completed", "profile", 1)
    second = CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock, widgets=True)
    await step(second, clock)
    assert len(api.calls_to("editMessageWidgetData")) == len(api.calls_to("editMessageCaption")) == 1
    assert len(api.calls_to("sendWidget")) == 1 and db.cards[RUN][1] == second._cards[RUN].sha
    await step(second, clock)
    assert len(api.calls_to("editMessageCaption")) == 1                   # nothing changed: no call


def notices(api):
    return [t for t in api.texts(OWNER_ID) if t.startswith("⚠️ widgets_unavailable")]


async def test_a_rate_limited_notice_blocks_the_chat_and_is_sent_once_the_block_ends(follower, db, api, clock):
    api.fail("sendWidget", "bad_request", description="WIDGET_HTML_INVALID", times=100)
    api.fail("sendMessage", "retry_after", retry_after=30)                # the notice is the first sendMessage
    db.add_run()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    assert len(api.calls_to("sendMessage")) == 1                          # no text card into the rate limit
    await step(follower, clock, seconds=20)
    assert len(api.calls_to("sendMessage")) == 1 and 0 < follower._next_wait() <= 10
    await step(follower, clock, seconds=11)
    texts = api.texts(OWNER_ID)
    assert texts[1] == widgets.UNAVAILABLE.format(error="BadRequest") and texts[2].startswith("🔄 Churn model")
    assert len(texts) == 3 and len(notices(api)) == 2                     # the refused attempt and the delivered notice
    await step(follower, clock, seconds=40)
    assert len(notices(api)) == 2


async def test_a_notice_lost_to_the_network_is_retried_with_the_backoff(follower, db, api, clock):
    api.fail("sendWidget", "bad_request", description="WIDGET_HTML_INVALID", times=100)
    api.fail("sendMessage", "network")
    db.add_run()
    db.event("step.started", "profile", 1)
    await step(follower, clock)
    assert len(notices(api)) == 1 and api.texts(OWNER_ID)[-1].startswith("🔄 Churn model")    # the card does not wait
    await step(follower, clock, seconds=4)
    assert len(notices(api)) == 1
    await step(follower, clock, seconds=1)                                # §6.3: the first retry is 5 s later
    assert len(notices(api)) == 2 and follower._notice is None


async def test_a_widget_from_the_database_stays_a_widget_after_widgets_unavailable(db, bot, api, clock):
    first = CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock, widgets=True)
    _, message_id = await shown_widget(first, db, api, clock)
    second = CardFollower(db, bot, owner_id=OWNER_ID, console_url=None, gate=ChatGate(clock), clock=clock, widgets=True)
    await step(second, clock)                                             # a restart: its sha matches, nothing is sent
    api.fail("sendWidget", "bad_request", description="WIDGET_HTML_INVALID")
    db.add_run(OTHER, title="Second")
    db.event("step.started", "a", 1, run_id=OTHER)
    await step(second, clock, OTHER)                                      # widgets_unavailable, Second is a text card
    db.event("step.completed", "profile", 1)
    await step(second, clock)
    (data,) = api.calls_to("editMessageWidgetData")
    assert data["message_id"] == message_id and api.calls_to("editMessageText") == [] and RUN not in second._dropped
    db.event("step.completed", "a", 1, run_id=OTHER)                      # Second's text card is edited as text, at once
    await step(second, clock, OTHER)
    assert len(api.calls_to("editMessageText")) == 1 and len(api.calls_to("editMessageWidgetData")) == 1


async def test_t1_run_reclassified_t0_keeps_its_widget_to_the_end(follower, db, api, clock):
    await shown_widget(follower, db, api, clock)
    db.runs[RUN]["tier"] = "T0"
    db.event("step.completed", "profile", 1)
    db.runs[RUN]["status"] = "completed"
    db.event("run.completed")
    await step(follower, clock)
    assert RUN not in follower._dropped
