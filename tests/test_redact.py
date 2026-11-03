"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33, M1-D34): secret values from the environment, named by their
variable, longest first; then the secret-shaped patterns; deterministic; an 8-character floor for every mapping; PWD and OLDPWD
skipped; ordinary text left alone (durable_call returns the scrubbed result, so a false positive changes what a step receives)."""
import time

import pytest

from ds_agents.redact import NOT_SECRET, SECRET_NAME, scrub, scrub_text, secret_values

# --- which variables are secrets ------------------------------------------------------------------------------------------------


def test_secret_values_takes_the_secret_names_whose_values_have_at_least_8_characters():
    env = {"OPENAI_API_KEY": "sk-0123456789", "GITHUB_TOKEN": "ghp_12345678", "CLIENT_SECRET": "12345678",
           "DB_PASSWORD": "hunter2!", "LDAP_PASSWD": "passwd-1", "MYSQL_PWD": "mysql-pw1", "DBPWD": "db-pwd-1",
           "AWS_CREDENTIALS": "creds-123", "GCP_CREDENTIAL": "cred-4567", "lower_token": "lower-123",
           "SHORT_KEY": "1234567", "KEYBOARD": "us-international", "HOME": "/home/someone"}
    assert secret_values(env) == {name: value for name, value in env.items() if name not in ("SHORT_KEY", "KEYBOARD", "HOME")}


def test_pwd_and_oldpwd_hold_paths_and_are_skipped_by_name_only():
    env = {"PWD": "/c/Users/someone/project", "OLDPWD": "/c/Users/someone", "pwd": "/home/lower/case", "DBPWD": "db-pwd-1"}
    assert NOT_SECRET == {"PWD", "OLDPWD"}
    assert all(SECRET_NAME.search(name) for name in env)        # all four match the pattern; only the exclusion skips two names
    assert secret_values(env) == {"DBPWD": "db-pwd-1"}


def test_secret_values_reads_the_environment_by_default(monkeypatch):
    monkeypatch.setenv("M17_SCRUB_TOKEN", "token-value-123")
    monkeypatch.setenv("PWD", "/c/some/where/long")
    found = secret_values()
    assert found["M17_SCRUB_TOKEN"] == "token-value-123"
    assert "PWD" not in found


# --- secret values --------------------------------------------------------------------------------------------------------------


def test_each_secret_value_becomes_a_marker_that_names_its_variable():
    assert scrub_text("sent abc12345678 twice: abc12345678", {"SVC_API_KEY": "abc12345678"}) == (
        "sent [redacted:SVC_API_KEY] twice: [redacted:SVC_API_KEY]")


def test_longer_secrets_are_replaced_first():
    secrets = {"A_SHORT_KEY": "abcdefgh", "Z_LONG_KEY": "abcdefgh12345"}       # name order is the reverse of length order
    assert scrub_text("x abcdefgh12345 y abcdefgh", secrets) == "x [redacted:Z_LONG_KEY] y [redacted:A_SHORT_KEY]"


def test_equal_input_gives_equal_output_whatever_the_order_of_the_secrets():
    one = {"A_KEY": "abcdefgh", "B_KEY": "bcdefghi"}                    # equal length, overlapping in the text
    other = dict(reversed(one.items()))
    assert one == other
    text = "xabcdefghiz"
    assert scrub_text(text, one) == scrub_text(text, other) == scrub_text(text, one) == "x[redacted:A_KEY]iz"


def test_a_secret_shorter_than_8_characters_is_not_matched_by_value(monkeypatch):
    monkeypatch.setenv("M17_SHORT_KEY", "abc1234")
    monkeypatch.setenv("M17_LONG_KEY", "xyz12345")
    assert scrub_text("abc1234 xyz12345") == "abc1234 [redacted:M17_LONG_KEY]"


@pytest.mark.parametrize(("value", "matched"), [("", False), ("1234567", False), ("12345678", True)])
def test_the_8_character_floor_holds_for_a_mapping_the_caller_passes(value, matched):
    secrets = {"CALLER_KEY": value}
    text = "id 1234567 and 12345678 end"
    expected = "id 1234567 and [redacted:CALLER_KEY] end" if matched else text      # "" must not put a marker between characters
    assert scrub_text(text, secrets) == expected
    assert scrub({"a": [text, {"b": text}]}, secrets) == {"a": [expected, {"b": expected}]}


def test_an_environment_secret_is_named_before_a_pattern_could_match_it():
    key = "sk-abcdefghijklmnop1234"
    assert scrub_text(f"auth {key}", {"OPENAI_API_KEY": key}) == "auth [redacted:OPENAI_API_KEY]"


# --- secret-shaped patterns -----------------------------------------------------------------------------------------------------

QUERY_NAMES = ("key", "api_key", "apikey", "token", "access_token", "password", "secret", "sig", "signature")


@pytest.mark.parametrize(("text", "expected"), [
    ("postgresql://dsa_admin:S3cr3t-pw@localhost:5432/dsa", "postgresql://dsa_admin:[redacted]@localhost:5432/dsa"),
    ("redis://:hunter2@cache:6379/0", "redis://:[redacted]@cache:6379/0"),
    ("git clone https://bot:ghp_abc@github.com/o/r.git", "git clone https://bot:[redacted]@github.com/o/r.git"),
    ("https://user@example.org/x", "https://user@example.org/x"),                        # no password
    ("https://example.org:8443/path?q=1", "https://example.org:8443/path?q=1"),          # a port, not a password
    ("Authorization: Bearer eyJhbGciOi.eyJzdWIi.c2ln", "Authorization: Bearer [redacted]"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl", "Authorization: Bearer [redacted]"),  # a JWT
    ("authorization: bearer abcDEF0123456789xyz", "authorization: bearer [redacted]"),
    ("header 'bearer abc-DEF_123~+/xyz789==' sent", "header 'bearer [redacted]' sent"),   # the b64token alphabet and its padding
    ("Bearer " + "a" * 16, "Bearer [redacted]"),
    ("Bearer " + "a" * 15, "Bearer " + "a" * 15),                                        # too short to be a token
    ("sk-" + "A" * 16, "[redacted:sk]"),
    ("key: sk-proj-AbCdEf0123456789_xyz-Q!", "key: [redacted:sk]!"),
    ("sk-" + "A" * 15, "sk-" + "A" * 15),                                                # too short to be a key
])
def test_secret_shaped_patterns_are_redacted(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("sk-AbCdEf0123456789xyz", "[redacted:sk]"),                                         # at the start of the text
    ("OPENAI_API_KEY=sk-AbCdEf0123456789xyz", "OPENAI_API_KEY=[redacted:sk]"),           # after "="
    ("use sk-AbCdEf0123456789xyz now", "use [redacted:sk] now"),                         # after a space
    ('{"api": "sk-AbCdEf0123456789xyz"}', '{"api": "[redacted:sk]"}'),                  # inside JSON quotes
    ("MY_sk-AbCdEf0123456789xyz", "MY_[redacted:sk]"),                                   # after "_": not a letter or digit
    ("sk-proj-SyntheticKey0123456789abcdef", "[redacted:sk]"),
    ("sk-ant-api03-SyntheticKey0123456789", "[redacted:sk]"),
])
def test_an_sk_key_where_it_starts_a_word_is_redacted(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("https://u:p@ss@host/path", "https://u:[redacted]@host/path"),                       # a raw "@" in the password
    ("https://a@b:pw@host/x", "https://a@b:[redacted]@host/x"),                           # an "@" in the user name
    ("https://user:pw@host?email=a@b.com", "https://user:[redacted]@host?email=a@b.com"),  # the query's "@" stays
    ("https://host:8080/x?y=a@b", "https://host:8080/x?y=a@b"),                           # a port, and an "@" after the authority
    ("redis://:pw@host:6379", "redis://:[redacted]@host:6379"),                           # no user name
    ("https://user:pw@host#a@b", "https://user:[redacted]@host#a@b"),                     # the run stops at "#"
    ("redis://:pw@cache ops@example.com", "redis://:[redacted]@cache ops@example.com"),   # and at whitespace: the prose stays
    ("https://example.org?mailto:a@b.com", "https://example.org?mailto:a@b.com"),        # "?" ends the authority: no userinfo
    ("https://example.org#a:b@c", "https://example.org#a:b@c"),                           # and so does "#"
])
def test_a_url_password_runs_to_the_last_at_sign_of_the_authority(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize("text", [
    "pip install flask-sqlalchemy-integration", "the risk-adjusted-returns-v2 table", "task-scheduling-improvements",
    "disk-usage-monitoring-report", "the API uses Bearer tokens for auth", "the bearer of this card",
])
def test_ordinary_text_is_left_alone(text):
    """durable_call returns the scrubbed result (§9.2): a pattern that matches prose rewrites what the step receives."""
    assert scrub_text(text, {}) == text


@pytest.mark.parametrize("name", QUERY_NAMES)
def test_a_url_query_parameter_with_a_secret_name_is_redacted(name):
    assert scrub_text(f"https://api.example.org/v1?{name}=abc123&q=cats", {}) == (
        f"https://api.example.org/v1?{name}=[redacted]&q=cats")
    assert scrub_text(f"GET /v1?q=cats&{name.upper()}=abc123#top", {}) == f"GET /v1?q=cats&{name.upper()}=[redacted]#top"


def test_other_query_parameters_are_left_alone():
    text = "https://api.example.org/v1?q=token&keys=1&monkey=abc&page=2"
    assert scrub_text(text, {}) == text


def test_the_patterns_stay_linear_on_long_inputs():
    """No catastrophic backtracking: a journal body can hold a long base64 or dotted string."""
    inputs = ["a" * 200_000, "a." * 100_000, "aa-" * 70_000, "sk-" * 70_000, "://:" * 50_000, "?key" * 50_000,
              "Bearer " * 30_000, "x:y" * 70_000]
    started = time.perf_counter()
    for text in inputs:
        scrub_text(text, {})
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("text", [
    pytest.param("://a:" + "a" * 200_000, id="url-password-without-an-at-sign"),
    pytest.param("Bearer " + "a" * 200_000, id="bearer-token"),
    pytest.param("sk-" * 70_000, id="sk-key"),
    pytest.param("?key=" + "a" * 200_000, id="query-parameter"),
])
def test_each_pattern_is_linear_on_its_own_adversarial_input(text):
    started = time.perf_counter()
    scrub_text(text, {})
    assert time.perf_counter() - started < 5


# --- scrub over Json ------------------------------------------------------------------------------------------------------------


def test_scrub_copies_a_json_value_and_scrubs_every_string_value_but_no_key():
    secrets = {"SVC_TOKEN": "tok-12345678"}
    value = {"tok-12345678": ["a tok-12345678", 1, 2.5, True, None, {"k": ("tok-12345678",)}], "n": "plain"}
    assert scrub(value, secrets) == {
        "tok-12345678": ["a [redacted:SVC_TOKEN]", 1, 2.5, True, None, {"k": ("[redacted:SVC_TOKEN]",)}], "n": "plain"}
    assert value["tok-12345678"][0] == "a tok-12345678"                 # the input is left as it was
    assert scrub("x tok-12345678", secrets) == "x [redacted:SVC_TOKEN]"
    assert scrub(42, secrets) == 42


def test_scrub_reads_the_environment_by_default(monkeypatch):
    monkeypatch.setenv("M17_SCRUB_PASSWORD", "pa55word-xyz")
    assert scrub({"dsn": "user pa55word-xyz"}) == {"dsn": "user [redacted:M17_SCRUB_PASSWORD]"}
