"""`dsa console open` and `--probe` (docs/contracts/M7.md section 2.8, M7-D24; M7-1's acceptance, section 13; C8-1, C8-3).

The browser is a fake that keeps the URL; the initData it carries (or `--probe` prints) is posted to the api's app over
`tests.api.support.FakeDb`, whose clock is the PC's now, since the command dates its initData with the PC's clock. The keys
are support's sentinels: the env file holds the test `DSA_TAG_KEY` and, unless a test says so, no `DSA_INITDATA_KEY`."""
from __future__ import annotations

import time
from datetime import UTC, datetime
from urllib.parse import parse_qsl, unquote

import pytest

from ds_agents import cli, cli_console
from tests.api.support import (
    EDGE_HOST,
    INITDATA_KEY,
    K_LOCAL,
    KEYS,
    LOCAL_HOST,
    OWNER_ID,
    TAG_KEY,
    FakeDb,
    client_for,
    key_forms,
    make_deps,
    probe_routes,
    sign_init_data,
)

PREFIX = "#tgWebAppData="
SETTINGS = ("DSA_TAG_KEY", "DSA_TELEGRAM_ALLOWED_USER_ID", "DSA_INITDATA_MAX_AGE_S", "DSA_API_PORT", "DSA_INITDATA_KEY")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    """No setting of the command comes from the test runner's environment, and the default env file is under tmp_path."""
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))


@pytest.fixture
def browser(monkeypatch):
    """The fake browser: the URLs `webbrowser.open` was given."""
    opened: list[str] = []
    monkeypatch.setattr(cli_console.webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    return opened


def env_file(tmp_path, **over: str | None):
    """An env file with the tag key and the owner id, and no DSA_INITDATA_KEY; None drops a name."""
    values = {"DSA_TAG_KEY": TAG_KEY.hex(), "DSA_TELEGRAM_ALLOWED_USER_ID": str(OWNER_ID)} | over
    path = tmp_path / "test.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if v is not None), encoding="utf-8", newline="\n")
    return path


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = cli.main(["console", "open", *argv])
    out, err = capsys.readouterr()
    for key in KEYS:                                     # no key, read or derived, in what the command writes
        assert not any(form in out + err for form in key_forms(key))
    return code, out, err


def init_data_of(url: str) -> str:
    assert PREFIX in url
    return unquote(url.split(PREFIX, 1)[1])


async def sign_in(client, raw: str, **headers: str) -> tuple[int, dict]:
    r = await client.post("/api/session", headers={"Authorization": f"tma {raw}", "Host": LOCAL_HOST} | headers)
    return r.status, await r.json()


def api_now() -> FakeDb:
    return FakeDb(now=datetime.now(UTC))


# --- open -------------------------------------------------------------------------------------------------------------


async def test_open_opens_a_url_that_signs_in_locally_and_prints_no_init_data(tmp_path, capsys, browser):
    """From an env file with no DSA_INITDATA_KEY (C8-3): one URL on 127.0.0.1:8794, 201 with a local session; the same
    initData is 401 expired with Cf-Ray or a non-loopback Host (S2-6)."""
    before = int(time.time())
    code, out, err = run(capsys, "--env", str(env_file(tmp_path)))
    assert (code, err) == (0, "")
    assert out == "opened the console; the link signs in on this PC for 60 minutes\n"
    assert len(browser) == 1 and browser[0].startswith(f"http://127.0.0.1:8794/{PREFIX}")
    encoded = browser[0].split(PREFIX, 1)[1]
    assert "&" not in encoded and "=" not in encoded and "#" not in encoded          # url-encoded as one fragment value
    raw = init_data_of(browser[0])
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    assert [k for k, _ in pairs] == ["auth_date", "dsa_local", "user", "hash"]       # section 2.8's fields, no other
    fields = dict(pairs)
    assert fields["dsa_local"] == "1" and fields["user"] == f'{{"id":{OWNER_ID}}}'
    assert before <= int(fields["auth_date"]) <= int(time.time())
    assert raw not in out and fields["hash"] not in out and encoded not in out

    db = api_now()
    async with client_for(make_deps(db), probe_routes()) as client:
        status, body = await sign_in(client, raw)
        assert status == 201 and set(body) == {"token", "expires_at"}
        assert [s["local"] for s in db.sessions.values()] == [True]
        r = await client.get("/api/probe", headers={"Authorization": f"Bearer {body['token']}", "Host": LOCAL_HOST})
        assert r.status == 200 and (await r.json())["local"] is True
        for headers in ({"Cf-Ray": "8f1-EVN"}, {"Host": EDGE_HOST}):
            status, body = await sign_in(client, raw, **headers)
            assert (status, body["error"]["code"]) == (401, "expired")
        assert len(db.sessions) == 1


async def test_the_desktop_fields_signed_with_the_initdata_key_are_a_hash_mismatch_even_locally(tmp_path, capsys, browser):
    """C8-3: the command signs with k_local, also when the env file holds a DSA_INITDATA_KEY; the same fields under that key
    are refused on the local request."""
    code, _, _ = run(capsys, "--env", str(env_file(tmp_path, DSA_INITDATA_KEY=INITDATA_KEY.hex())))
    assert code == 0
    pairs = parse_qsl(init_data_of(browser[0]))
    fields = {k: v for k, v in pairs if k != "hash"}
    assert dict(pairs)["hash"] == dict(parse_qsl(sign_init_data(fields, key=K_LOCAL)))["hash"]
    db = api_now()
    async with client_for(make_deps(db)) as client:
        status, body = await sign_in(client, sign_init_data(fields, key=INITDATA_KEY))
        assert (status, body["error"]["code"]) == (401, "hash_mismatch")
        assert db.sessions == {}


def test_the_port_is_the_flag_then_dsa_api_port_and_the_minutes_are_the_apis_setting(tmp_path, capsys, browser):
    path = env_file(tmp_path, DSA_API_PORT="8801", DSA_INITDATA_MAX_AGE_S="600")
    assert run(capsys, "--env", str(path)) == (0, "opened the console; the link signs in on this PC for 10 minutes\n", "")
    assert run(capsys, "--env", str(path), "--port", "9001")[0] == 0
    assert [url.split("/#")[0] for url in browser] == ["http://127.0.0.1:8801", "http://127.0.0.1:9001"]


@pytest.mark.parametrize("value", [None, "", TAG_KEY.hex().upper(), TAG_KEY.hex()[:63], TAG_KEY.hex() + "0", "zz" * 32])
@pytest.mark.parametrize("probe", [False, True])
def test_a_missing_or_malformed_tag_key_exits_2_naming_it_never_its_value(tmp_path, capsys, browser, monkeypatch, value, probe):
    """Section 8.4's helper decides; nothing falls back to DSA_INITDATA_KEY, and with `--env` nothing to the process's."""
    monkeypatch.setenv("DSA_TAG_KEY", TAG_KEY.hex())                    # not read when an env file is named
    path = env_file(tmp_path, DSA_TAG_KEY=value, DSA_INITDATA_KEY=INITDATA_KEY.hex())
    code, out, err = run(capsys, "--env", str(path), *(["--probe"] if probe else []))
    assert (code, out, browser) == (2, "", [])
    assert "DSA_TAG_KEY" in err and "DSA_INITDATA_KEY" not in err
    assert not value or (value not in err and value[:8] not in err)


@pytest.mark.parametrize(("name", "value"), [
    ("DSA_TELEGRAM_ALLOWED_USER_ID", None), ("DSA_TELEGRAM_ALLOWED_USER_ID", ""), ("DSA_TELEGRAM_ALLOWED_USER_ID", "0"),
    ("DSA_TELEGRAM_ALLOWED_USER_ID", "-7"), ("DSA_TELEGRAM_ALLOWED_USER_ID", "owner-zqx"),
    ("DSA_INITDATA_MAX_AGE_S", "3601"), ("DSA_INITDATA_MAX_AGE_S", "59"), ("DSA_INITDATA_MAX_AGE_S", "hour-zqx"),
    ("DSA_API_PORT", "0"), ("DSA_API_PORT", "65536"), ("DSA_API_PORT", "port-zqx"),
])
def test_another_bad_setting_exits_2_naming_the_variable_never_its_value(tmp_path, capsys, browser, name, value):
    code, out, err = run(capsys, "--env", str(env_file(tmp_path, **{name: value})))
    assert (code, out, browser) == (2, "", [])
    assert name in err and (not value or len(value) < 5 or value not in err)


def test_a_bad_port_flag_or_a_missing_env_file_exits_2(tmp_path, capsys, browser):
    path = env_file(tmp_path)
    for port in ("0", "65536"):
        code, out, err = run(capsys, "--env", str(path), "--port", port)
        assert (code, out) == (2, "") and "--port" in err
    code, out, err = run(capsys, "--env", str(tmp_path / "absent.env"))
    assert (code, out) == (2, "") and "absent.env" in err
    assert browser == []


def test_a_browser_that_does_not_open_is_exit_1_and_the_link_is_not_printed(tmp_path, capsys, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(cli_console.webbrowser, "open", lambda url, *a, **k: opened.append(url) and False)
    code, out, err = run(capsys, "--env", str(env_file(tmp_path)))
    assert (code, out) == (1, "") and len(opened) == 1
    assert "tgWebAppData" not in err and "hash" not in err and opened[0].split(PREFIX, 1)[1] not in err


def test_without_env_the_default_env_file_is_read_and_the_process_environment_wins(tmp_path, capsys, browser, monkeypatch):
    """`dsa secrets split`'s default file, DS_AGENTS_HOME/app/.env; with no such file, the process environment alone."""
    monkeypatch.setenv("DSA_TELEGRAM_ALLOWED_USER_ID", "77")
    code, out, err = run(capsys)
    assert (code, out, browser) == (2, "", []) and "DSA_TAG_KEY" in err                  # no file, no key in the process
    app = tmp_path / "home" / "app"
    app.mkdir(parents=True)
    env_file(tmp_path, DSA_API_PORT="8802").replace(app / ".env")
    assert run(capsys)[0] == 0
    assert browser[0].startswith("http://127.0.0.1:8802/")
    assert dict(parse_qsl(init_data_of(browser[0])))["user"] == '{"id":77}'               # the process's value wins
    (app / ".env").unlink()
    monkeypatch.setenv("DSA_TAG_KEY", TAG_KEY.hex())
    assert run(capsys)[0] == 0 and browser[1].startswith("http://127.0.0.1:8794/")


# --- --probe ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("owner", [None, str(OWNER_ID)])
async def test_probe_opens_nothing_and_prints_an_init_data_that_mints_nothing(owner, tmp_path, capsys, browser):
    """C8-1: user id 0 signed with k_local: 403 wrong_user on Host 127.0.0.1:8794 with no proxy header, 401 expired with a
    Cf-Ray header; no session either way. It needs the tag key only, and an env file that names the owner (every real one
    does) changes nothing: the probe never signs for the owner."""
    path = env_file(tmp_path, DSA_TELEGRAM_ALLOWED_USER_ID=owner)
    code, out, err = run(capsys, "--env", str(path), "--probe")
    assert (code, err, browser) == (0, "", [])
    assert out.endswith("\n") and out.count("\n") == 1
    raw = out[:-1]
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    assert [k for k, _ in pairs] == ["auth_date", "dsa_local", "user", "hash"]
    assert dict(pairs)["dsa_local"] == "1" and dict(pairs)["user"] == '{"id":0}'
    assert dict(pairs)["hash"] == dict(parse_qsl(sign_init_data({k: v for k, v in pairs if k != "hash"}, key=K_LOCAL)))["hash"]

    db = api_now()
    async with client_for(make_deps(db)) as client:
        status, body = await sign_in(client, raw)
        assert (status, body["error"]["code"]) == (403, "wrong_user")
        status, body = await sign_in(client, raw, **{"Cf-Ray": "8f1-EVN"})
        assert (status, body["error"]["code"]) == (401, "expired")
        status, body = await sign_in(client, raw, Host=EDGE_HOST)
        assert (status, body["error"]["code"]) == (401, "expired")
        assert db.sessions == {}


def test_the_command_is_registered_with_its_three_options(capsys):
    assert cli.main(["console", "open", "--help"]) == 0
    text = capsys.readouterr().out
    assert all(flag in text for flag in ("--port", "--env", "--probe"))
