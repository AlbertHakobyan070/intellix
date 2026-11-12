"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33, M1-D34, M1-D40): secret values from the environment, named by
their variable, longest first; then the secret-shaped patterns; deterministic; an 8-character floor for every mapping; PWD and
OLDPWD skipped; ordinary text, code and markup left alone (durable_call returns the scrubbed result, so a false positive changes
what a step receives)."""
import json
import time

import pytest

from ds_agents.redact import NOT_SECRET, SECRET_NAME, scrub, scrub_text, secret_values

BS = "\\"
KEY = "sk-AbCdEf0123456789xyzAbCdEf0123456789xyz"          # synthetic: 38 characters after "sk-", the contract's floor is 32
PLACEHOLDERS = ("{name}", "{}", "{0}", "${NAME}", "<name>", "%s", "%(name)s", "***")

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
    assert scrub_text(f"auth {KEY}", {"OPENAI_API_KEY": KEY}) == "auth [redacted:OPENAI_API_KEY]"    # KEY is long enough to match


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
    ("sk-" + "A" * 32, "[redacted:sk]"),
    ("key: sk-proj-AbCdEf0123456789_xyz-QrStUvWxYz!", "key: [redacted:sk]!"),
    ("sk-" + "A" * 31, "sk-" + "A" * 31),                                                # 31 characters: too short to be a key
])
def test_secret_shaped_patterns_are_redacted(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    (KEY, "[redacted:sk]"),                                                              # at the start of the text
    (f"OPENAI_API_KEY={KEY}", "OPENAI_API_KEY=[redacted:sk]"),                           # after "="
    (f"use {KEY} now", "use [redacted:sk] now"),                                         # after a space
    (f'{{"api": "{KEY}"}}', '{"api": "[redacted:sk]"}'),                                 # inside JSON quotes
    (f"MY_{KEY}", "MY_[redacted:sk]"),                                                   # after "_": not a letter or digit
    (f"_{KEY}", "_[redacted:sk]"),
    ("sk-proj-SyntheticKey0123456789abcdef", "[redacted:sk]"),
    ("sk-ant-api03-SyntheticKey0123456789", "[redacted:sk]"),
])
def test_an_sk_key_where_it_starts_a_word_is_redacted(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize("glue", ["abc", "a", "Z", "3", "9"])
def test_an_sk_key_glued_to_a_letter_or_a_digit_is_left_alone(glue):
    assert scrub_text(f"{glue}{KEY}", {}) == f"{glue}{KEY}"


@pytest.mark.parametrize("before", [BS + "n", BS + "r", BS + "t", BS + "u00e9", BS + "x1b", "%20", "%0A", "%3a"])
def test_an_sk_key_after_an_escape_or_a_percent_encoding_is_redacted(before):
    """JSON-encoded tool arguments carry a key behind an escape (backslash and n, a unicode or hex escape) or a percent-encoding:
    in the decoded text it starts a word, and `d08abe8` redacted it."""
    assert scrub_text(f"dataset:{before}{KEY}", {}) == f"dataset:{before}[redacted:sk]"
    assert scrub_text(f"{before}{KEY}{before}", {}) == f"{before}[redacted:sk]{before}"


def test_a_project_key_after_an_escape_or_in_a_percent_encoded_header_is_redacted():
    key = "sk-proj-Zx9_Yw8-Vu7Ts6Rq5Po4Nm3Lk2Ji1Hg0FeDcBa"                  # "_" and "-" belong to the key
    assert scrub_text("line one" + BS + "n" + key, {}) == "line one" + BS + "n[redacted:sk]"
    assert scrub_text("Authorization%3A%20Bearer%20" + key, {}) == "Authorization%3A%20Bearer%20[redacted:sk]"


def test_an_sk_key_inside_a_json_dumps_string_is_redacted():
    value = {"args": ["Load the data:\n" + KEY, "a\tb\r" + KEY, "é" + KEY, "\x1b" + KEY]}
    text = json.dumps(value)
    assert BS + "n" + KEY in text and BS + "u00e9" + KEY in text         # the escapes reach the scrubber as text
    expected = json.dumps(
        {"args": ["Load the data:\n[redacted:sk]", "a\tb\r[redacted:sk]", "é[redacted:sk]", "\x1b[redacted:sk]"]})
    assert scrub_text(text, {}) == expected


def test_an_sk_key_inside_a_repr_is_redacted():
    value = ["Load the data:\n" + KEY, "a\t" + KEY, "\x1b" + KEY, {"k": "v\r" + KEY}]
    text = repr(value)
    assert BS + "n" + KEY in text and BS + "x1b" + KEY in text
    assert scrub_text(text, {}) == repr(["Load the data:\n[redacted:sk]", "a\t[redacted:sk]", "\x1b[redacted:sk]",
                                         {"k": "v\r[redacted:sk]"}])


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
    ("https://example.org a:b@c", "https://example.org a:b@c"),                           # whitespace ends the authority: prose
    ("https://example.org/a:b@c", "https://example.org/a:b@c"),                           # "/" ends it: a path, not userinfo
    ("https://user:pw@host/a@b", "https://user:[redacted]@host/a@b"),                     # a later "@" in the path stays
    ("https://user:pw@host?next=a@b", "https://user:[redacted]@host?next=a@b"),
])
def test_a_url_password_runs_to_the_last_at_sign_of_the_authority(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("postgresql://dsa_admin:S3cr?t-pw@localhost:5432/dsa", "postgresql://dsa_admin:[redacted]@localhost:5432/dsa"),
    ("postgresql://u:SYNab?cd#efPW@dbhost:5433/db", "postgresql://u:[redacted]@dbhost:5433/db"),
    ("mysql://root:hunter#2@127.0.0.1/app", "mysql://root:[redacted]@127.0.0.1/app"),
    ("REDIS_URL=redis://:Pw9x?Qz7Lm3@cache:6379/0", "REDIS_URL=redis://:[redacted]@cache:6379/0"),
])
def test_a_url_password_holding_a_raw_question_mark_or_hash_is_redacted(text, expected):
    """libpq accepts both in a password, and `d08abe8` redacted it: the run then ends at the first "@" before a "/"."""
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize("placeholder", PLACEHOLDERS)
def test_a_url_password_that_is_one_placeholder_stays(placeholder):
    text = f"postgresql://user:{placeholder}@db.internal:5432/analytics"
    assert scrub_text(text, {}) == text


@pytest.mark.parametrize("placeholder", PLACEHOLDERS)
def test_a_query_value_that_is_one_placeholder_stays(placeholder):
    for after in ("", "&page=2", "#top", " next", '"', "'", "<", ">", "`", ")", "[", "]"):    # where a query value ends
        text = f"https://api.example.org/v1?q=cats&key={placeholder}{after}"
        assert scrub_text(text, {}) == text


@pytest.mark.parametrize("text", [
    'f"postgresql+psycopg://{user}:{password}@{host}:{port}/{dbname}"',                          # an f-string
    '"mysql+pymysql://%s:%s@%s/%s" % (user, password, host, dbname)',                            # a %-format
    '"postgresql://%(user)s:%(password)s@%(host)s/%(db)s" % cfg',                                # with names
    '"postgresql://{}:{}@{}:{}/{}".format(u, p, h, port, db)',                                   # a str.format call
    '"postgresql://{0}:{1}@{2}/{3}".format(u, p, h, db)',
    "DATABASE_URL: postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}",   # a compose file
    "postgresql://<user>:<password>@db.internal:5432/analytics",
    "Engine(postgresql+psycopg://analyst:***@db.internal:5432/analytics)",                       # SQLAlchemy's masked repr
    'f"https://maps.googleapis.com/maps/api/geocode/json?address={quote_plus(addr)}&key={api_key}"',
    'f"http://localhost:8888/lab?token={token}"',
    '"https://api.example.org/v1?api_key=%s&q=%s" % (key, q)',
])
def test_code_that_builds_a_url_reaches_the_step_as_written(text):
    """durable_call returns the scrubbed result (§9.2): code an LLM wrote must not authenticate with a literal "[redacted]"."""
    assert scrub_text(text, {}) == text


@pytest.mark.parametrize(("text", "expected"), [
    ("postgresql://u:{Tr0ub&4dor}@h/x", "postgresql://u:[redacted]@h/x"),                   # braces, but not a placeholder
    ("postgresql://u:$ecret99@h/x", "postgresql://u:[redacted]@h/x"),                       # a "$", but not "${NAME}"
    ("postgresql://u:{name}x@h/x", "postgresql://u:[redacted]@h/x"),                        # a placeholder and more
    ("postgresql://u:x{name}@h/x", "postgresql://u:[redacted]@h/x"),
    ('f"postgresql://{user}:S3cr3tpw@{host}/db"', 'f"postgresql://{user}:[redacted]@{host}/db"'),   # a literal password
    ("https://h/p?key=$ecret99&q=1", "https://h/p?key=[redacted]&q=1"),
    ("https://h/p?token={name}x&q=1", "https://h/p?token=[redacted]&q=1"),
    ("https://h/p?token=x%s&q=1", "https://h/p?token=[redacted]&q=1"),
])
def test_a_password_or_query_value_that_is_not_one_placeholder_is_redacted(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ('[{"service":"fs","url":"http://10.0.0.12:6566","owner":"ml-platform@example.com","oncall":"sre@example.com"}]',
     '[{"service":"fs","url":"http://10.0.0.12:6566","owner":"ml-platform@example.com","oncall":"sre@example.com"}]'),
    ('{"dsn":"redis://u:pw@cache:6379","owner":"ops@corp.example"}',
     '{"dsn":"redis://u:[redacted]@cache:6379","owner":"ops@corp.example"}'),
    ('{"url":"https://api.example.org/v1?key=abc123","owner":"ops@corp.example"}',
     '{"url":"https://api.example.org/v1?key=[redacted]","owner":"ops@corp.example"}'),
])
def test_a_double_quote_ends_the_url_runs_so_minified_json_keeps_its_fields(text, expected):
    assert scrub_text(text, {}) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("[Geocoding API](https://maps.googleapis.com/maps/api/geocode/json?address=Paris&key=YOUR_API_KEY) for details.",
     "[Geocoding API](https://maps.googleapis.com/maps/api/geocode/json?address=Paris&key=[redacted]) for details."),
    ("see [https://x.example/v1?token=abc123] now", "see [https://x.example/v1?token=[redacted]] now"),
    ("`https://x.example/v1?key=abc123` is the URL", "`https://x.example/v1?key=[redacted]` is the URL"),
    ("a URL's `?key=` reaching", "a URL's `?key=` reaching"),                                 # a code span names the parameter
    ("pass `?token=` or `&api_key=`", "pass `?token=` or `&api_key=`"),
    ("https://x.example/cb?code=1&access_token=eyJhbGciOiJIUzI1NiJ9.e30.abc&state=z",
     "https://x.example/cb?code=1&access_token=[redacted]&state=z"),
    ("https://h/p?key=abc123[0]", "https://h/p?key=[redacted][0]"),                         # "[" ends the value too
    ("https://h/p?key=[redacted]&q=1", "https://h/p?key=[redacted]&q=1"),                   # so a marker is not redacted again
])
def test_a_query_value_stops_at_a_backtick_a_parenthesis_and_a_bracket(text, expected):
    assert scrub_text(text, {}) == expected


SKLEARN_REPR = (      # what scikit-learn's estimator HTML repr carries in a notebook output: classes and ids named "sk-..."
    '<style>#sk-container-id-127 {color: black;}#sk-container-id-127 pre{padding: 0;}'
    '#sk-container-id-127 label.sk-toggleable__label-arrow:before {content: "▸";float: left;}'
    '#sk-container-id-127 input.sk-toggleable__control:checked~div.sk-toggleable__content {max-height: 200px;}</style>'
    '<div id="sk-container-id-127" class="sk-top-container"><div class="sk-text-repr-fallback">'
    '<pre>LogisticRegression()</pre></div><div class="sk-container" hidden><div class="sk-item">'
    '<div class="sk-estimator fitted sk-toggleable">'
    '<input class="sk-toggleable__control sk-hidden--visually" id="sk-estimator-id-127" type="checkbox" checked>'
    '<label for="sk-estimator-id-127" class="sk-toggleable__label fitted sk-toggleable__label-arrow"><div><div>LogisticRegression'
    '</div></div><div><a class="sk-estimator-doc-link fitted" rel="noreferrer" target="_blank" '
    'href="https://scikit-learn.org/1.5/modules/generated/sklearn.linear_model.LogisticRegression.html">?<span>Documentation'
    '</span></a></div></label><div class="sk-toggleable__content fitted"><pre>LogisticRegression()</pre></div>'
    '</div></div></div></div>'
)


@pytest.mark.parametrize("text", [
    "pip install flask-sqlalchemy-integration", "the risk-adjusted-returns-v2 table", "task-scheduling-improvements",
    "disk-usage-monitoring-report", "the API uses Bearer tokens for auth", "the bearer of this card",
    '<div class="sk-text-repr-fallback">', ".sk-global div.sk-toggleable__content {max-height: 0;}",
    '<a class="sk-estimator-doc-link fitted" rel="noreferrer">', '<div id="sk-container-id-127" class="sk-top-container">',
    'voice = "sk-SK-ViktoriaNeural"', "wrap the model in an sk-learn-compatible estimator",
    "The Gdańsk-University-of-Technology corpus", "C:\\builds\\tsk-nightly-pipeline-2026",
    SKLEARN_REPR,
])
def test_ordinary_text_is_left_alone(text):
    """durable_call returns the scrubbed result (§9.2): a pattern that matches prose, code or markup rewrites what a step gets."""
    assert scrub_text(text, {}) == text


@pytest.mark.parametrize("text", [
    "https://api.example.org/v1?key=abc123", "https://h/p?key=$ecret99&q=1", "see [https://x.example/v1?token=abc123] now",
    "[Geocoding API](https://maps.googleapis.com/maps/api/geocode/json?address=Paris&key=YOUR_API_KEY) for details.",
    "https://x.example/cb?code=1&access_token=eyJhbGciOiJIUzI1NiJ9.e30.abc&state=z",
    "postgresql://dsa_admin:S3cr?t-pw@localhost:5432/dsa", "https://u:p@ss@host/path", f"use {KEY} now",
    "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl", "dataset:" + BS + "n" + KEY,
])
def test_scrubbing_scrubbed_text_changes_nothing(text):
    """§9.6: the patterns are idempotent. A text passes through calls, logs and cards more than once, and a pattern that matched
    a marker would grow it on each pass ("key=[redacted]" became "key=[redacted]]" before "[" ended a query value)."""
    once = scrub_text(text, {})
    assert once != text                                                  # each case has something to redact
    assert scrub_text(once, {}) == once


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
    pytest.param("://a:{" + "b" * 200_000, id="url-password-opening-a-placeholder"),
    pytest.param("://a:" + "?" * 200_000, id="url-password-of-question-marks"),
    pytest.param("%20sk-" * 40_000, id="sk-after-a-percent-encoding"),
    pytest.param("\\nsk-" * 40_000, id="sk-after-an-escape"),
    pytest.param("&key={" * 40_000, id="query-value-opening-a-placeholder"),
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


# --- a quote after a query parameter: the escape of an escaped quote is not part of the value ---------------


def test_an_escaped_quote_after_a_query_parameter_keeps_the_json_parseable():
    text = json.dumps({"a": 'see ?token="abc" now'})
    assert json.loads(scrub_text(text, {})) == {"a": 'see ?token="abc" now'}      # nothing to redact: the value starts at a quote
    assert json.loads(scrub_text(json.dumps({"a": "?sig=abc123&b=1"}), {})) == {"a": "?sig=[redacted]&b=1"}


def test_plain_slash_and_idempotent_query_values_are_handled_as_before():
    assert scrub_text("GET /v1?token=abc123 ok", {}) == "GET /v1?token=[redacted] ok"
    assert scrub_text("?token=a" + BS + "/b/c&x=1", {}) == "?token=[redacted]&x=1"
    assert scrub_text("?token=[redacted]", {}) == "?token=[redacted]"
    assert scrub_text("?token=ab" + BS + BS + "cd#z", {}) == "?token=[redacted]#z"


def test_a_long_run_of_backslashes_and_quotes_after_a_query_parameter_is_linear():
    started = time.perf_counter()
    for text in ("?a=" + (BS + '"') * 100_000, "?token=" + (BS + '"') * 100_000, "?token=" + BS * 200_000):
        scrub_text(text, {})
    assert time.perf_counter() - started < 1


def test_a_string_ending_in_a_backslash_after_a_query_parameter_keeps_the_json_parseable():
    tab, lf = chr(9), chr(10)
    for raw in ("?token=" + tab + "X" + BS, "?token=ab" + BS, "?token=" + BS, "see ?token={t}" + lf + "C:" + BS + "logs" + BS,
                "?token=" + lf + "abc" + BS):
        json.loads(scrub_text(json.dumps({"a": raw}), {}))
