"""Logging with redaction (docs/contracts/M2a.md §9.8, `ds_agents.logs`): the bot token and any secret-named environment value
never reach a log line, in text or json mode, in a message, a traceback or an httpx URL; the json shape; idempotent setup."""
import io
import json
import logging
import sys
import threading

import pytest

from ds_agents import logs

TOKEN = "7654321098:AAF_test-token_0123456789abcdefghijkLMN"        # shape of a real one: 10 digits, a colon, 35 characters
URL = f"https://api.telegram.org/bot{TOKEN}/getUpdates"


@pytest.fixture(autouse=True)
def _restore_logging(monkeypatch):
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    levels = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    hooks = sys.excepthook, threading.excepthook
    monkeypatch.delenv("DSA_LOG_FORMAT", raising=False)
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, value in levels.items():
        logging.getLogger(name).setLevel(value)
    sys.excepthook, threading.excepthook = hooks


def lines(stream: io.StringIO) -> list[str]:
    return [line for line in stream.getvalue().splitlines() if line]


def test_text_mode_is_the_default_and_names_the_service():
    stream = io.StringIO()
    logs.setup_logging("gateway", stream=stream)
    logging.getLogger("t").info("hello %s", "world")
    [line] = lines(stream)
    assert "gateway" in line and "INFO" in line and "t: hello world" in line


def test_the_format_comes_from_the_environment_and_a_bad_value_names_the_variable(monkeypatch):
    monkeypatch.setenv("DSA_LOG_FORMAT", "json")
    stream = io.StringIO()
    logs.setup_logging("gateway", stream=stream)
    logging.getLogger("t").info("x")
    json.loads(lines(stream)[0])
    monkeypatch.setenv("DSA_LOG_FORMAT", "yaml")
    with pytest.raises(ValueError, match="DSA_LOG_FORMAT"):
        logs.setup_logging("gateway", stream=io.StringIO())
    with pytest.raises(ValueError, match="DSA_LOG_FORMAT"):
        logs.setup_logging("gateway", fmt="xml", stream=io.StringIO())
    monkeypatch.setenv("DSA_LOG_FORMAT", "")
    logs.setup_logging("gateway", stream=io.StringIO())                 # empty = unset = text


def test_json_shape():
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt="json", stream=stream)
    logging.getLogger("a.b").warning("plain")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("a.b").exception("failed")
    plain, failed = (json.loads(line) for line in lines(stream))
    assert set(plain) == {"ts", "level", "logger", "service", "msg"}
    assert (plain["level"], plain["logger"], plain["service"], plain["msg"]) == ("WARNING", "a.b", "gateway", "plain")
    assert plain["ts"].endswith("Z") and plain["ts"][:4].isdigit()
    assert set(failed) == {"ts", "level", "logger", "service", "msg", "exc"} and "RuntimeError: boom" in failed["exc"]


def test_level_is_info_and_httpx_is_quiet():
    logs.setup_logging("gateway", stream=io.StringIO())
    assert logging.getLogger().level == logging.INFO
    assert logging.getLogger("httpx").level == logging.WARNING and logging.getLogger("httpcore").level == logging.WARNING


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_the_bot_token_never_appears(fmt):
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt=fmt, stream=stream)
    log = logging.getLogger("t")
    log.error("request to %s failed", URL)
    logging.getLogger("httpx").warning("HTTP Request: POST %s", URL)
    try:
        raise ConnectionError(f"cannot reach {URL}")
    except ConnectionError:
        log.exception("send failed")
    log.error("stack here", stack_info=True, extra={})
    out = stream.getvalue()
    assert TOKEN not in out and TOKEN.split(":")[1] not in out
    assert "bot<redacted>/getUpdates" in out


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_an_environment_secret_never_appears(fmt, monkeypatch):
    monkeypatch.setenv("GATEWAY_API_KEY", "plainsecret-123456")
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt=fmt, stream=stream)
    log = logging.getLogger("t")
    log.error("key is plainsecret-123456")
    try:
        raise ValueError("bad key plainsecret-123456")
    except ValueError:
        log.exception("failed with plainsecret-123456")
    out = stream.getvalue()
    assert "plainsecret-123456" not in out and "[redacted:GATEWAY_API_KEY]" in out


@pytest.mark.parametrize("secret", ['pa"ss\\word-1234', "wörd-ЖЖЖ-Հայ-123456", 'q"\\"-ünï-99999'])
def test_a_secret_with_quotes_backslashes_or_non_ascii_is_hidden_in_json_mode(secret, monkeypatch):
    monkeypatch.setenv("ODD_SECRET", secret)
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt="json", stream=stream)
    logging.getLogger("t").error("value=%s", secret)
    try:
        raise ValueError(f"nested {secret}")
    except ValueError:
        logging.getLogger("t").exception("failed")
    out = stream.getvalue()
    for form in (secret, json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]):
        assert form not in out
    assert "[redacted:ODD_SECRET]" in out
    for line in lines(stream):
        json.loads(line)                       # still valid json


def test_setup_twice_adds_no_second_handler():
    stream = io.StringIO()
    logs.setup_logging("gateway", stream=stream)
    logs.setup_logging("gateway", stream=stream)
    owned = [h for h in logging.getLogger().handlers if getattr(h, "_dsa_log", False)]
    assert len(owned) == 1
    logging.getLogger("t").info("once")
    assert len(lines(stream)) == 1


def test_uncaught_exceptions_are_logged_through_the_scrubber():
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt="json", stream=stream)
    try:
        raise RuntimeError(f"fatal {URL}")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    [entry] = (json.loads(line) for line in lines(stream))
    assert entry["level"] == "CRITICAL" and TOKEN not in json.dumps(entry) and "RuntimeError" in entry["exc"]


def test_a_thread_exception_is_logged():
    stream = io.StringIO()
    logs.setup_logging("gateway", fmt="json", stream=stream)

    def boom():
        raise RuntimeError("in a thread")

    thread = threading.Thread(target=boom, name="worker-1")
    thread.start()
    thread.join()
    [entry] = (json.loads(line) for line in lines(stream))
    assert entry["level"] == "CRITICAL" and "worker-1" in entry["msg"] and "in a thread" in entry["exc"]


def test_keyboard_interrupt_keeps_pythons_handling(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "__excepthook__", lambda *info: seen.append(info[0]))
    stream = io.StringIO()
    logs.setup_logging("gateway", stream=stream)
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert seen == [KeyboardInterrupt] and not lines(stream)
