"""Hermetic tests for ds_agents.tag_key (M7 section 8.4, C8-2): read, validate and derive DSA_TAG_KEY alike."""

from __future__ import annotations

import ast
import hashlib
import hmac
import inspect
import secrets

import pytest

from ds_agents import tag_key
from ds_agents.tag_key import (
    CHAT,
    DOWNLOAD,
    GATE,
    LABELS,
    LOCAL,
    NAME,
    SLOT,
    TagKeyError,
    derive,
    read_tag_key,
)


def _assert_no_window(secret: str, exc, width: int = 4) -> None:
    """No ``width``-character window of ``secret`` may appear in the exception text (messages are fixed text)."""
    text = str(exc) + repr(exc)
    for i in range(len(secret) - width + 1):
        assert secret[i : i + width] not in text, f"window at {i} leaked"


def test_name_is_the_variable():
    assert NAME == "DSA_TAG_KEY"


def test_old_names_are_gone():
    for old in ("ENV_NAME", "LABEL_GATE", "LABEL_DOWNLOAD", "LABEL_CHAT", "LABEL_SLOT", "LABEL_LOCAL"):
        assert not hasattr(tag_key, old)


def test_read_with_no_argument_reads_os_environ(monkeypatch):
    raw = secrets.token_bytes(32)
    monkeypatch.setenv(NAME, raw.hex())
    assert read_tag_key() == raw


def test_read_with_no_argument_refuses_when_unset(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)
    with pytest.raises(TagKeyError, match=NAME):
        read_tag_key()


def test_read_with_no_argument_refuses_a_malformed_value_without_echo(monkeypatch):
    bad = secrets.token_hex(32).upper().replace("0", "A")
    monkeypatch.setenv(NAME, bad)
    with pytest.raises(TagKeyError) as exc:
        read_tag_key()
    _assert_no_window(bad, exc.value, 8)


def test_labels_are_exactly_the_five():
    assert set(LABELS) == {b"dsa:gate:v1", b"dsa:download:v1", b"dsa:chat:v1", b"dsa:slot:v1", b"dsa:local:v1"}
    assert len(LABELS) == 5
    assert GATE == b"dsa:gate:v1"
    assert DOWNLOAD == b"dsa:download:v1"
    assert CHAT == b"dsa:chat:v1"
    assert SLOT == b"dsa:slot:v1"
    assert LOCAL == b"dsa:local:v1"


def test_read_returns_the_decoded_32_bytes():
    raw = secrets.token_bytes(32)
    key = read_tag_key({NAME: raw.hex()})
    assert key == raw and isinstance(key, bytes) and len(key) == 32


def test_tag_key_error_is_a_value_error():
    assert issubclass(TagKeyError, ValueError)


def _bad_values() -> dict[str, str]:
    good = secrets.token_hex(32)
    return {
        "empty": "",
        "uppercase": good.upper().replace("0", "A"),
        "leading_space": " " + good[:63],
        "trailing_newline": good[:63] + "\n",
        "valid_plus_newline": good + "\n",
        "valid_plus_crlf": good + "\r\n",
        "valid_plus_space": good + " ",
        "padded_whitespace": " " + good + " ",
        "0x_prefix": "0x" + good[:62],
        "0x_prefix_64_plus": "0x" + good,
        "63_chars": good[:63],
        "65_chars": good + "a",
        "non_hex_letter": "g" + good[1:],
        "arabic_indic_digit": "\u0663" + good[1:],
        "fullwidth_digit": "\uff13" + good[1:],
        "non_ascii_letter": "\u00e9" + good[1:],
    }


@pytest.mark.parametrize("case", list(_bad_values()))
def test_malformed_value_is_refused_and_not_echoed(case):
    value = _bad_values()[case]
    with pytest.raises(TagKeyError) as exc:
        read_tag_key({NAME: value})
    message = str(exc.value)
    assert NAME in message
    if value:
        assert value not in message
        assert value.strip() not in message or not value.strip()
        assert repr(value) not in message
        _assert_no_window(value, exc.value)
        _assert_no_window(value, exc.value, 8)


def test_unset_is_refused(monkeypatch):
    monkeypatch.setenv(NAME, secrets.token_hex(32))         # a given mapping never falls back to the process environment
    with pytest.raises(TagKeyError, match=NAME):
        read_tag_key({})


def test_other_names_are_not_a_fallback(monkeypatch):
    monkeypatch.setenv(NAME, secrets.token_hex(32))
    with pytest.raises(TagKeyError, match=NAME):
        read_tag_key({"DSA_INITDATA_KEY": secrets.token_hex(32)})


def test_uppercase_of_a_valid_key_is_refused():
    with pytest.raises(TagKeyError):
        read_tag_key({NAME: "A" * 64})


def test_error_never_contains_any_part_of_a_generated_key():
    good = secrets.token_hex(32)
    for bad in (good.upper(), good[:63], good + "0", "0x" + good[:62]):
        with pytest.raises(TagKeyError) as exc:
            read_tag_key({NAME: bad})
        _assert_no_window(bad, exc.value)


def test_derive_matches_an_independent_hmac():
    key = secrets.token_bytes(32)
    for label in LABELS:
        expected = hmac.new(key, label, hashlib.sha256).digest()
        assert derive(key, label) == expected
        assert len(derive(key, label)) == 32


# HMAC-SHA256(0x0b * 32, label), computed once with an independent tool (openssl); a language-neutral fixture.
_GOLDEN: dict[bytes, str] = {
    GATE: "f3ae448ce491446e8fc836f1425d54d8b8f8facefae08bab88bfadd353f1c60e",
    DOWNLOAD: "6b4ebaea98382cd378d86448648ae0428bdd6e06a1dd61c7543cf1ebbf2c54fa",
    CHAT: "0f8d52ae2b719d695815042550aeb7bc6e3f259a45df7ff7f694d7cdd9ef849e",
    SLOT: "bccda845356a78bd57dda44df7af84b09fcb5a20b48e254b55c7dd72900d6a0c",
    LOCAL: "b628ff3a03e4418bd15ced3e9cdbdf788ee72e9d9e740cc9c961fb4278293981",
}


def test_derive_known_vector():
    # Independent computation fixed above: key 0x0b*32, one expected digest per label in _GOLDEN.
    key = bytes([0x0B]) * 32
    for label, expected in _GOLDEN.items():
        assert derive(key, label).hex() == expected


def test_derive_differs_per_label_and_per_key():
    k1, k2 = secrets.token_bytes(32), secrets.token_bytes(32)
    outs = {derive(k1, label) for label in LABELS}
    assert len(outs) == 5
    for label in LABELS:
        assert derive(k1, label) != derive(k2, label)


_BAD_LABELS = [
    b"",
    b"dsa:gate:v2",
    b"DSA:GATE:V1",
    b"dsa:gate:v1 ",
    "dsa:gate:v1",
    "dsa:chat:v1",
    bytearray(b"dsa:gate:v1"),
    bytearray(b"dsa:chat:v1"),
    None,
]


@pytest.mark.parametrize("label", _BAD_LABELS)
def test_derive_refuses_other_labels(label):
    key = secrets.token_bytes(32)
    with pytest.raises(ValueError) as exc:
        derive(key, label)  # type: ignore[arg-type]
    _assert_no_window(key.hex(), exc.value)
    assert repr(key) not in str(exc.value)


@pytest.mark.parametrize("n", [0, 1, 16, 31, 33, 64])
def test_derive_refuses_wrong_key_length_without_echoing_it(n):
    key = secrets.token_bytes(n)
    with pytest.raises(ValueError) as exc:
        derive(key, GATE)
    if n:
        assert key.hex() not in str(exc.value)
        assert repr(key) not in str(exc.value)
        _assert_no_window(key.hex(), exc.value)


def test_derive_refuses_the_hex_text_of_a_key_without_echoing_it():
    text = secrets.token_hex(32).encode("ascii")
    with pytest.raises(ValueError) as exc:
        derive(text, GATE)
    _assert_no_window(text.decode(), exc.value)


@pytest.mark.parametrize("key", [None, "a" * 32, bytearray(32), 32, type("B", (bytes,), {})(32)],
                         ids=["none", "str", "bytearray", "int", "bytes_subclass"])     # the type is exact (section 8.4)
def test_derive_refuses_a_key_that_is_not_bytes(key):
    with pytest.raises(ValueError):
        derive(key, GATE)  # type: ignore[arg-type]


def _violations(source: str) -> list[str]:
    """What the purity rule refuses in ``source``: ds_agents or logging or sys imports, print, and any
    environment read other than ``os.environ`` (the one allowed read, in ``read_tag_key``'s None branch)."""
    tree = ast.parse(source)
    bad: list[str] = []
    environ_reads = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if node.level != 0 or top in {"ds_agents", "logging", "sys"}:
                bad.append(f"from-import {node.module}")
            if top == "os":
                bad.append(f"from-import {node.module}")  # `from os import environ` hides the read
        elif isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]  # "os.path" and "logging.handlers" count as "os" and "logging"
                if top in {"ds_agents", "logging", "sys"} or (top == "os" and a.name != "os") or (top == "os" and a.asname):
                    bad.append(f"import {a.name}")
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                if node.attr == "environ":
                    environ_reads += 1
                else:
                    bad.append(f"os.{node.attr}")
        elif isinstance(node, ast.Name) and node.id in {"print", "getenv", "logging", "logger", "sys"}:
            bad.append(node.id)
    if environ_reads != 1:
        bad.append(f"os.environ read {environ_reads} times")
    return bad


def test_module_is_pure_and_reads_the_environment_only_in_read_tag_key():
    source = inspect.getsource(tag_key)
    assert _violations(source) == []
    # the single read sits in read_tag_key's None branch
    fn = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "read_tag_key")
    assert any(isinstance(n, ast.Attribute) and n.attr == "environ" for n in ast.walk(fn))


@pytest.mark.parametrize(
    "snippet",
    [
        "import os.path as X\nimport os\nos.environ",
        "import logging.handlers as X\nimport os\nos.environ",
        "import logging\nimport os\nos.environ",
        "import sys\nimport os\nos.environ",
        "import ds_agents.config\nimport os\nos.environ",
        "from ds_agents import config\nimport os\nos.environ",
        "from os import environ",
        "import os\nos.environ\nos.environ",
        "import os\nos.getenv('X')\nos.environ",
        "import os\nprint('x')\nos.environ",
        "import os\nos.environ",  # control: exactly one read is clean; asserted below
    ],
)
def test_purity_checker_catches_what_it_should(snippet):
    found = _violations(snippet)
    if snippet == "import os\nos.environ":
        assert found == []
    else:
        assert found, snippet
