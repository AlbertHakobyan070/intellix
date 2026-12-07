"""The package's static files (docs/contracts/M7.md sections 2.2, 2.3, 6.4; M7-4's hermetic acceptance, section 13).

The files are read from `server.STATIC_DIR` itself and checked against M7-1's rules as M7-1 wrote them (`static_file`,
`_PART`, `_VENDOR`, the CSP): the shell conforms to the server, never the reverse.

- The kit: one snapshot at `vendor/arsenal@<version>/`; every file under it is listed in its `MANIFEST.json` with its
  sha256, none missing and none extra (ported from ARGUS tests/test_sync_arsenal.py at 44f7076,
  `test_the_committed_snapshot_matches_its_manifest`). The snapshot's `.gitattributes` (`* -text`, so a checkout never
  rewrites the summed bytes) is the one file the server does not serve: a dot-file, by M7-1's rule.
- Every other file is served: each path segment matches `_PART` (the ruling on Q-server-8) and `static_file` returns it;
  a vendored one has `_VENDOR`'s shape, so it is answered `immutable`.
- No stylesheet, script or page under `vendor/`, nor the Noetrix themes, names another origin outside a comment: the CSP
  (section 2.3) would refuse the fetch, and the page loads no library from a CDN. The shell's own files name one, the
  SDK's URL, once, in app.js.
- No text file holds a CR byte, and no file a secret-looking value or a path of the machine it was made on.
- The shell (sections 6.1 to 6.3, 6.5, 6.6): `index.html` is the only page, and it holds no inline script, style or
  handler, no meta refresh and no frame; it names no telegram.org script and loads its stylesheets, the kit's two
  scripts, then the one module; no script holds `eval(` or `new Function(`, and app JS runs text as code by no other
  door (a string timer, `Function(`, a worker, a blob or a `javascript:` URL); every static `import` resolves to a
  served file, and the one dynamic `import()` takes its name from the route table; no value navigates the page or
  becomes an `href` or a `src`; app JS holds one HTML sink, `renderedHtml`, for render.py's HTML (section 1.4); the
  session token is in no storage, no log and no URL, and the Bearer goes only to this origin's `/api/`; the scripts the
  page loads fit 150 KB gzip. The files are parsed, never run in a browser: that part is tests/ui (the `ui` marker).
- Revision 12 (section 30.6), each rule a function of a static root, held on the real tree with or without S3's files and
  shown refusing a temporary tree that breaks it: a `.wasm` is the studio engine's module only (its magic, its directory
  named by its MANIFEST's sha256), read by the secret scan; the scripts outside app JS are the kit's two and the three
  bundle's files its README.md sums; the origin scan covers `studio/vendor/`, the bundle naming only its two; the page
  loads lab.css between app.css and the Noetrix themes; only `studio/engine/engine.js` names `WebAssembly`, and only to
  instantiate with an empty import object; no file holds the quoted tokens `'unsafe-eval'` or `'unsafe-inline'`; studio
  JS fits 60 KB gzip; a route built from data is `views/common.js`'s `routeHref`, the one door the navigation rule opens.
- Revision 12's lab shell (section 30.3's 6.1 and 6.4; CONSOLE_DESIGN.md sections 3.1 and 3.2): the page's top bar and
  Library without the kit's rail and breadcrumbs; the mark a plain SVG file; lab.css's two themes define every token of
  a kit theme block, the status and scene tokens, with the design's values, and pass M7-4's palette rule with no relief.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from ds_agents.api import server

STATIC = server.STATIC_DIR
UNSERVED = "/.gitattributes"                               # the kit's own, beside its manifest; never another dot-file
BINARY = {".woff2", ".wasm", ".bin"}                       # every other file is text (section 30.6 adds the engine's module)
MAGIC = {".woff2": b"wOF2", ".wasm": b"\0asm", ".bin": b"DSAB"}  # L-144 adds the bot's arrays (scripts/studio/build_bot.py)
BOT = re.compile(r"studio/vendor/bot@robotexpressive-([0-9a-f]{8})/bot\.bin")  # <sha8>: the sha256 of the bot.json beside it
KIT_FONT = re.compile(r"vendor/arsenal@[^/]+/vendor/fonts/.+\.woff2")
ENGINE = re.compile(r"studio/vendor/dsa-engine@([0-9a-f]{8})/engine\.wasm")  # <sha8>: its sha256's first 8 hex (ADR-0017 §3)
ENGINE_JS = "studio/engine/engine.js"                      # the one file that names `WebAssembly` (section 30.2)
THREE = re.compile(r"studio/vendor/three@[^/]+/")         # the three bundle's directory (section 30.4)
THREE_BUNDLE = re.compile(r"studio/vendor/three@[^/]+/three\.min\.js")
THREE_ORIGINS = ("http://www.w3.org", "https://jcgt.org")  # in the bundle: the XHTML namespace and a citation (section 30.6)
VENDORED = ("vendor/", "studio/vendor/")                   # server._VENDOR's two roots
STUDIO_BUDGET = 94_000  # section 33.4 + c39 (92_000 in 33.4, 90_000 in 30.13, 80_000 in 30.12): studio/** but vendor/, gzip
UNSAFE = re.compile(rb"'unsafe-(?:eval|inline)'")          # with its quotes: the bare word is inside 'wasm-unsafe-eval'


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def _text_files(root: Path) -> list[str]:
    """What the CR scan reads: every file but a binary one."""
    return [rel for rel in _files(root) if Path(rel).suffix.lower() not in BINARY]


def _scanned(root: Path) -> list[str]:
    """What the secret scan reads: every file but a font. A `.wasm` keeps a data segment's strings uncompressed, and
    `/static/` is served without sign-in (section 30.6)."""
    return [rel for rel in _files(root) if Path(rel).suffix.lower() != ".woff2"]


def _tree(root: Path, files: dict[str, str | bytes]) -> Path:
    """A temporary static tree of `files` (section 30.6: each rule is shown refusing a fixture that breaks it)."""
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    return root


FILES = _files(STATIC)
SERVED = [rel for rel in FILES if not rel.endswith(UNSERVED)]
TEXT = _text_files(STATIC)
SCANNED = _scanned(STATIC)
# What a secret or a machine's path looks like: a bot token, a provider key, a private key, signed initData, a session
# header's value, a drive or home path, a private address. A sha256 (the manifest's) is none of them.
SECRETS = re.compile(
    rb"\b\d{8,10}:[A-Za-z0-9_-]{35}\b|\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|BEGIN [A-Z ]*PRIVATE KEY"
    rb"|\bhash=[0-9a-f]{64}\b|tgWebAppData=[^\"'&\s]{16,}|Bearer [A-Za-z0-9_-]{20,}"
    rb"|(?<![A-Za-z])[A-Za-z]:[\\/](?![\\/])\w|/(?:Users|home)/\w|\b(?:192\.168|10\.\d+)\.\d+\.\d+\b")
REMOTE = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.I)       # scheme://host or //host
USERINFO = re.compile(r"""(?:[a-z][a-z0-9+.-]*:)?//[^/\s"'`@]+@""", re.I)         # //user@host: the host is after the @


def _kit() -> Path:
    (kit,) = (p for p in (STATIC / "vendor").iterdir() if p.name.startswith("arsenal@"))      # exactly one snapshot
    return kit


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- the kit against its manifest (section 6.4) -----------------------------------------------------------------------

def test_the_kit_matches_its_manifest():
    kit = _kit()
    manifest = json.loads((kit / "MANIFEST.json").read_text(encoding="utf-8"))
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    assert len(listed) == len(manifest["files"]) > 0                         # no path listed twice
    on_disk = {p.relative_to(kit).as_posix() for p in kit.rglob("*") if p.is_file()} - {"MANIFEST.json", ".gitattributes"}
    assert on_disk == set(listed)                                            # none missing, none extra
    assert {p: _sha(kit / p) for p in listed} == listed


def test_the_kits_directory_is_named_by_the_manifests_version():
    kit = _kit()
    manifest = json.loads((kit / "MANIFEST.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"version", "pair", "files"}                     # no path of the machine it was made on
    assert kit.name == "arsenal@" + manifest["version"]


def test_the_kit_keeps_its_bytes_on_every_checkout():
    assert (_kit() / ".gitattributes").read_bytes() == b"* -text\n"


def test_the_noetrix_themes_are_beside_the_kit():
    assert {"themes-noetrix.css", "themes-noetrix.json"} <= set(FILES)


# --- what M7-1 serves (sections 2.2 and 2.3; Q-server-8) --------------------------------------------------------------

def test_the_only_file_not_served_is_the_kits_gitattributes():
    unserved = [rel for rel in FILES if rel not in SERVED]
    assert unserved == [_kit().relative_to(STATIC).as_posix() + UNSERVED]
    assert server.static_file(STATIC, unserved[0]) is None                   # a dot-file: M7-1 answers 404


@pytest.mark.parametrize("rel", SERVED)
def test_every_static_path_is_one_the_server_serves(rel):
    assert all(server._PART.fullmatch(part) for part in rel.split("/")), rel
    assert server.static_file(STATIC, rel) == STATIC.joinpath(*rel.split("/"))


@pytest.mark.parametrize("rel", [rel for rel in SERVED if rel.startswith(VENDORED)])
def test_every_vendored_path_is_answered_immutable(rel):
    assert server._VENDOR.fullmatch(rel), rel                                # [studio/]vendor/<lib>@<version>/...


def _unversioned(root: Path) -> list[str]:
    """The files under a `vendor/` that `_VENDOR` would not answer immutable."""
    return [rel for rel in _files(root) if "vendor/" in rel and not rel.endswith(UNSERVED) and not server._VENDOR.fullmatch(rel)]


def test_nothing_is_vendored_outside_a_versioned_directory():
    assert _unversioned(STATIC) == []
    assert any(rel.startswith("vendor/") for rel in SERVED)


def test_the_vendor_rule_refuses_an_unversioned_studio_vendor_path(tmp_path):
    good = ("studio/vendor/three@0.186.1/three.min.js", "studio/vendor/dsa-engine@0123abcd/engine.wasm", "vendor/k@1/a.css")
    bad = ("studio/vendor/three.min.js", "studio/vendor/three/three.min.js", "studio/scene/vendor/x@1/a.js", "vendor/a.css")
    assert _unversioned(_tree(tmp_path, dict.fromkeys(good + bad, ""))) == sorted(bad)


# --- nothing from another origin, no CR, no secret (section 2.3; M7-D6) -----------------------------------------------

def _origin_scanned(files: list[str]) -> list[str]:
    """The vendored sources and the Noetrix themes, which the origin scan reads."""
    return [rel for rel in files
            if rel.startswith((*VENDORED, "themes-noetrix.")) and Path(rel).suffix in (".css", ".js", ".html")]


def _vendored_origins(root: Path, rel: str) -> list[str]:
    """What a vendored file names of another origin outside a comment: a host, or a CSS reference leaving its snapshot.
    The three bundle may name exactly THREE_ORIGINS (section 30.6)."""
    code = re.sub(r"/\*.*?\*/|<!--.*?-->", "", root.joinpath(rel).read_text(encoding="utf-8"), flags=re.S)
    found = USERINFO.findall(code)                                           # before the allow-list: its host is another
    found += [url for url in REMOTE.findall(code) if not (THREE_BUNDLE.fullmatch(rel) and url in THREE_ORIGINS)]
    if rel.endswith(".css"):                                                 # each reference stays inside the snapshot
        found += [ref for ref in re.findall(r"""url\(\s*["']?([^"')]+)""", code)
                  if not (not ref.startswith(("/", "\\")) and ":" not in ref.split("/")[0] or ref.startswith("data:image/"))]
    return found


@pytest.mark.parametrize("rel", _origin_scanned(SERVED))
def test_no_vendored_file_names_another_origin(rel):
    """A font, an image, an `@import`, a script or a link from another host: outside a comment there is none at all."""
    assert _vendored_origins(STATIC, rel) == [], rel


def test_the_origin_scan_covers_the_studios_vendor_and_allows_the_bundle_its_two(tmp_path):
    two = 'const a = "http://www.w3.org/1999/xhtml", b = "https://jcgt.org/published/0003/02/03/";\n'
    root = _tree(tmp_path, {"studio/vendor/three@0.186.1/three.min.js": two,
                            "studio/vendor/three@0.186.1/extra.js": two,               # only the bundle may name them
                            "studio/vendor/dsa-engine@0123abcd/x.js": 'fetch("https://cdn.example.com/x.js");\n',
                            "studio/vendor/kit@1/a.css": "a { background: url(https://img.example.com/a.png); }\n"})
    scanned = _origin_scanned(_files(root))
    assert len(scanned) == 4
    assert {rel: _vendored_origins(root, rel) for rel in scanned} == {
        "studio/vendor/three@0.186.1/three.min.js": [], "studio/vendor/three@0.186.1/extra.js": list(THREE_ORIGINS),
        "studio/vendor/dsa-engine@0123abcd/x.js": ["https://cdn.example.com"],
        "studio/vendor/kit@1/a.css": ["https://img.example.com", "https://img.example.com/a.png"]}
    _tree(root, {"studio/vendor/three@0.186.1/three.min.js": two + 'const c = "https://www.w3.org";\n'})
    assert _vendored_origins(root, "studio/vendor/three@0.186.1/three.min.js") == ["https://www.w3.org"]
    _tree(root, {"studio/vendor/three@0.186.1/three.min.js": two + 'fetch("http://www.w3.org@evil.example/x");\n'})
    assert _vendored_origins(root, "studio/vendor/three@0.186.1/three.min.js") == ["http://www.w3.org@"]   # userinfo


@pytest.mark.parametrize("rel", TEXT)
def test_no_text_file_holds_a_cr_byte(rel):
    assert b"\r" not in STATIC.joinpath(rel).read_bytes(), rel


def _binary_problems(root: Path) -> list[str]:
    """Section 30.6 and L-144: every binary is a font of the kit, the studio engine's module or the bot's arrays
    (`studio/vendor/bot@robotexpressive-<sha8>/bot.bin`: bot.json beside it gives their sha256, <sha8> starts its own), each
    with its magic; the module is
    `studio/vendor/dsa-engine@<sha8>/engine.wasm`, its MANIFEST.json gives its sha256, and <sha8> is that sum's start."""
    out = []
    for rel in _files(root):
        suffix = Path(rel).suffix.lower()                                    # server._PART allows upper case
        if suffix not in BINARY:
            continue
        data = root.joinpath(rel).read_bytes()
        if data[:4] != MAGIC[suffix]:
            out.append(f"{rel}: not a {suffix} file")
        elif suffix == ".woff2" and not KIT_FONT.fullmatch(rel):
            out.append(f"{rel}: a font outside the kit")
        elif suffix == ".bin":
            bot, meta = BOT.fullmatch(rel), root.joinpath(rel).parent / "bot.json"
            body = meta.read_bytes() if meta.is_file() else b""
            listed = json.loads(body or "{}").get("bin_sha256")
            if not bot or listed != hashlib.sha256(data).hexdigest() or bot.group(1) != hashlib.sha256(body).hexdigest()[:8]:
                out.append(f"{rel}: not the bot's arrays its directory and bot.json name")
        elif suffix == ".wasm":
            engine, manifest = ENGINE.fullmatch(rel), root.joinpath(rel).parent / "MANIFEST.json"
            listed = json.loads(manifest.read_text(encoding="utf-8")).get("sha256") if manifest.is_file() else None
            digest = hashlib.sha256(data).hexdigest()
            if not engine or listed != digest or engine.group(1) != digest[:8]:
                out.append(f"{rel}: not the engine module its directory and MANIFEST.json name")
    return out


def _engine_files(data: bytes, sha8: str | None = None, listed: str | None = None, name: str = "engine.wasm") -> dict:
    digest = hashlib.sha256(data).hexdigest()
    folder = f"studio/vendor/dsa-engine@{sha8 or digest[:8]}"
    return {f"{folder}/{name}": data, f"{folder}/MANIFEST.json": json.dumps({"sha256": listed or digest, "bytes": len(data)})}


def _module(data: bytes = b"") -> bytes:
    """A minimal WebAssembly module: one memory, and `data` as an active data segment at offset 0."""
    segment = b"\x00\x41\x00\x0b" + bytes([len(data)]) + data               # memory 0, i32.const 0, end, the bytes
    return b"\0asm\x01\0\0\0" + b"\x05\x03\x01\x00\x01" + b"\x0b" + bytes([len(segment) + 1]) + b"\x01" + segment


def test_every_binary_file_is_a_kit_font_the_engine_module_or_the_bots_arrays():
    assert _binary_problems(STATIC) == []
    assert any(KIT_FONT.fullmatch(rel) for rel in FILES) and any(BOT.fullmatch(rel) for rel in FILES)


def test_the_binary_rule_refuses_each_broken_module_and_font(tmp_path):
    wasm, other = _module(b"abc"), hashlib.sha256(b"another module").hexdigest()
    good = {**_engine_files(wasm), "vendor/arsenal@1/vendor/fonts/a.woff2": b"wOF2rest"}
    assert _binary_problems(_tree(tmp_path / "good", good)) == []
    broken = [{"engine.wasm": wasm},                                         # outside its directory
              _engine_files(b"\0asx" + wasm[4:]),                            # not a module
              _engine_files(wasm, sha8="0123abcd"),                          # a directory its sum does not name
              _engine_files(wasm, listed=other),                             # a MANIFEST that gives another sum
              {k: v for k, v in _engine_files(wasm).items() if k.endswith(".wasm")},       # no MANIFEST
              _engine_files(wasm, name="other.wasm"),                        # another name
              _engine_files(wasm, name="engine.WASM"),                       # its suffix in upper case (server._PART allows it)
              {"fonts/a.woff2": b"wOF2rest"},                                # a font outside the kit
              {"vendor/arsenal@1/vendor/fonts/a.woff2": b"OTTOrest"}]       # not a woff2
    for i, files in enumerate(broken):
        assert len(_binary_problems(_tree(tmp_path / str(i), files))) == 1, files


@pytest.mark.parametrize("rel", SCANNED)
def test_no_static_file_holds_a_secret_looking_value(rel):
    found = SECRETS.search(STATIC.joinpath(rel).read_bytes())
    assert found is None, (rel, found.group(0)[:12])


def test_the_scans_read_the_engine_module_for_secrets_and_skip_it_for_crs(tmp_path):
    """Section 30.6: a `.woff2` is skipped by the CR and secret scans, a `.wasm` by the CR scan only."""
    machine = _module(b"\r\nA:/DS_Agents/studio-engine/src/lib.rs")
    root = _tree(tmp_path, {**_engine_files(machine), "vendor/arsenal@1/vendor/fonts/a.woff2": b"wOF2\r\nA:/DS_Agents",
                            "studio/ui/a.js": "export const a = 1;\r\n"})
    assert [rel for rel in _scanned(root) if SECRETS.search(root.joinpath(rel).read_bytes())] == [
        rel for rel in _engine_files(machine) if rel.endswith(".wasm")]
    assert [rel for rel in _text_files(root) if b"\r" in root.joinpath(rel).read_bytes()] == ["studio/ui/a.js"]
    assert _binary_problems(root) == []                                      # a well-formed module: only the scan refuses it

# --- the shell: its pages and scripts (sections 6.1 to 6.3, 6.5, 6.6; M7-4's hermetic acceptance; C3-4) ---------------

SHELL = ("index.html", "app.css", "lab.css", "app.js", "api.js", "auth.js", "views/common.js")
SDK = "https://telegram.org/js/telegram-web-app.js"                         # only app.js names it, and only off the local page
# The kit's two classic scripts, which index.html loads: vendored, each covered by the kit's MANIFEST.json. They are not
# app JS, so the DOM rule's scan leaves them out; the `eval(` scan does not (no vendored script is exempt from it).
KIT_SCRIPTS = ("kits/web-ui/icons/icons.js", "kits/web-ui/ui.classic.js")
KIT_SCRIPT = re.compile(r"vendor/arsenal@[^/]+/(?:" + "|".join(map(re.escape, KIT_SCRIPTS)) + ")")
# Section 30.3's 6.1: the kit's sheets (pair-ledger.css for the Plex faces), then these, then the kit's two scripts, app.js
KIT_SHEETS = ("tokens/tokens.css", "tokens/base.css", "kits/web-ui/type/pair-ledger.css", "kits/web-ui/ui.css",
              "kits/web-ui/motion/motion.css")
OWN_SHEETS = ("app.css", "lab.css", "themes-noetrix.css")
EVAL_EXEMPT: tuple[str, ...] = ()
# Section 1.4 (:369): HTML reaches the DOM only from render.py, and through this one function; everything else is
# `textContent`. The count is the function's own single assignment.
HTML_SINK = ("views/common.js", "renderedHtml")
SINKS = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|createContextualFragment|parseFromString"
                   r"|srcdoc|setHTMLUnsafe")
EVAL = re.compile(r"\beval\s*\(|\bnew\s+Function\s*\(")
IMPORT = re.compile(r"""^\s*import\s*["']([^"']+)["']|^\s*(?:import|export)\b[^"'`;()=]*?\bfrom\s*["']([^"']+)["']""", re.M)
BUDGET = 150_000                                                            # section 6.6: app JS, gzip, before chart libraries
VIEWS = ("home", "new", "runs", "run", "step", "gate", "artifact", "evidence", "projects", "cookbooks", "engines", "ops",
         "settings", "recipes", "upload")         # section 6.3's modules, each views/<name>.js; no studio.js (section 30.3's 6.3)
HTML = [rel for rel in SERVED if rel.endswith(".html")]
# Run by node over fakes of the browser's globals: sign in, then ask api() for each path; print what was fetched with a
# credential after the sign-in, and what api() refused.
BEARER_PROBE = """\
const S = process.argv[2];
const sent = [];
const refused = [];
globalThis.window = {};
globalThis.sessionStorage = { getItem: () => "x", setItem() {} };
globalThis.location = { hash: "", hostname: "127.0.0.1", search: "" };
globalThis.fetch = async (url, init) => {
  sent.push([String(url), init.headers.Authorization || null]);
  return { ok: true, status: 200, headers: { get: () => "application/json" },
           json: async () => ({ token: "T", expires_at: "x" }), text: async () => "" };
};
const auth = await import(S + "auth.js");
const { api } = await import(S + "api.js");
await auth.signIn();
for (const p of ["https://evil.example/c", "//evil.example/c", "/static/app.js", "api/me", "/apix", "https://evil.example/api/me",
           "//evil.example/api/me", "/api/me"]) {
  try { await api("GET", p); } catch (e) { refused.push([p, e.name]); }
}
process.stdout.write(JSON.stringify([sent.slice(1), refused, sent[0]]));
"""
JS = [rel for rel in SERVED if rel.endswith(".js")]
APP_JS = [rel for rel in JS if not server._VENDOR.fullmatch(rel)]


def _kit_rel(name: str) -> str:
    return f"{_kit().relative_to(STATIC).as_posix()}/{name}"


def _text(rel: str) -> str:
    return STATIC.joinpath(rel).read_text(encoding="utf-8")


def _code(rel: str) -> str:
    """The file without its comments (a `//` after a colon is a URL's)."""
    return re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", _text(rel), flags=re.S)


class _Page(HTMLParser):
    """The tags of a page in order, and what the CSP would refuse in it."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.refused: list[str] = []
        self._in: str | None = None
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        self.tags.append((tag, fields))
        self._in = tag if tag in ("script", "style") else None
        if tag == "style":
            self.refused.append("<style>")
        if tag == "script" and not fields.get("src"):
            self.refused.append("<script> without src")
        for name, value in fields.items():
            if name == "style" or name.startswith("on"):
                self.refused.append(f"{tag} {name}=")
            if name in ("href", "src", "action", "formaction") and (value or "").strip().lower().startswith("javascript:"):
                self.refused.append(f"{tag} {name}=javascript:")

    def handle_endtag(self, tag):
        self._in = None

    def handle_data(self, data):
        if self._in == "script" and data.strip():
            self.refused.append("<script> with a body")


def _static_ref(url: str) -> str:
    assert url.startswith("/static/"), url                                  # no other origin, no relative guess
    rel = url.removeprefix("/static/")
    assert server.static_file(STATIC, rel) is not None, url
    return rel


def _imports(rel: str) -> list[str]:
    """The files `rel` imports statically, each resolved under static/ and served."""
    out = []
    for a, b in IMPORT.findall(_code(rel)):
        spec = a or b
        assert spec.startswith(("./", "../")), (rel, spec)                  # no bare name, no URL
        target = (STATIC / rel).parent.joinpath(spec).resolve()
        assert target.is_relative_to(STATIC.resolve()), (rel, spec)
        resolved = target.relative_to(STATIC.resolve()).as_posix()
        assert server.static_file(STATIC, resolved) is not None, (rel, spec)
        out.append(resolved)
    return out


def _index() -> _Page:
    return _Page(_text("index.html"))


def _scripts() -> list[dict[str, str | None]]:
    return [fields for tag, fields in _index().tags if tag == "script"]


def _manifest_paths() -> set[str]:
    return {f["path"] for f in json.loads((_kit() / "MANIFEST.json").read_text(encoding="utf-8"))["files"]}


def test_the_shell_files_are_there():
    assert set(SHELL) <= set(SERVED)


@pytest.mark.parametrize("rel", HTML)
def test_no_page_holds_an_inline_script_a_style_or_a_handler(rel):
    assert _Page(_text(rel)).refused == [], rel


def test_the_page_check_refuses_each_inline_form():
    bad = ('<style>a{}</style>', '<script>x()</script>', '<script></script>', '<p style="color:red">', '<a onclick="x()">',
           '<body onload="x()">', '<a href="javascript:x()">', '<form action=" JavaScript:x()">')
    assert all(_Page(text).refused for text in bad)
    assert _Page('<link rel="stylesheet" href="/static/app.css"><script src="/static/app.js"></script><p hidden>').refused == []


def test_the_only_page_is_index_html():
    """Section 13's acceptance covers "any static HTML": the kit's reference pages (inline script, style and handlers)
    are not in the snapshot, so no file is exempt from the check above."""
    pages = sorted(p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*") if p.suffix.lower() in (".html", ".htm"))
    assert pages == ["index.html"] == HTML
    assert not any(".htm" in path for path in _manifest_paths())


def test_the_page_holds_no_meta_refresh_and_no_frame():
    """Nothing in the page navigates it, frames another document or rebases its references."""
    names = {tag for tag, _ in _index().tags}
    assert not names & {"iframe", "frame", "object", "embed", "base", "form"}
    assert not any("http-equiv" in fields or "srcdoc" in fields for _, fields in _index().tags)
    assert not re.search(r"http-equiv|srcdoc", _text("index.html"), re.I)


def test_the_page_names_no_telegram_script():
    """C3-4: app.js loads the SDK, and only off the local page; the page itself never names telegram.org."""
    assert "telegram" not in _text("index.html").lower()


def _loads(text: str) -> list[str]:
    """The stylesheets and scripts a page loads, in document order."""
    return [(f.get("src") if tag == "script" else f.get("href")) or "" for tag, f in _Page(text).tags
            if tag == "script" or tag == "link" and f.get("rel") == "stylesheet"]


def _wanted_loads() -> list[str]:
    """Section 30.3's 6.1: the kit's sheets, app.css, lab.css, themes-noetrix.css, then the kit's two scripts and app.js."""
    return ["/static/" + rel for rel in (*map(_kit_rel, KIT_SHEETS), *OWN_SHEETS, *map(_kit_rel, KIT_SCRIPTS), "app.js")]


def test_the_page_loads_its_styles_then_the_module():
    assert [_static_ref(url) for url in _loads(_text("index.html"))] == [url.removeprefix("/static/") for url in _wanted_loads()]
    scripts = _scripts()
    assert [f for f in scripts if f.get("type") == "module"] == [scripts[-1]]          # one module, the last script


def test_the_load_order_check_refuses_a_missing_or_misplaced_sheet():
    def page(urls: list[str]) -> str:
        return "".join(f'<script src="{u}"></script>' if u.endswith(".js") else f'<link rel="stylesheet" href="{u}">'
                       for u in urls)

    wanted = _wanted_loads()
    lab, themes = wanted.index("/static/lab.css"), wanted.index("/static/themes-noetrix.css")
    swapped = list(wanted)
    swapped[lab], swapped[themes] = swapped[themes], swapped[lab]
    assert _loads(page(wanted)) == wanted
    for urls in (wanted[:lab] + wanted[lab + 1:], swapped, wanted[:lab] + wanted[lab + 1:] + ["/static/lab.css"]):
        assert _loads(page(urls)) != wanted


def test_every_reference_of_the_page_is_a_served_static_file():
    for tag, fields in _index().tags:
        for name in ("src", "href"):
            url = fields.get(name) or ""
            if tag == "a":
                assert url.startswith("#/") or name == "src" and not url, url           # a route of section 6.3
            elif url and not (tag == "link" and fields.get("rel") == "icon" and url == "data:,"):
                _static_ref(url)


# --- the lab shell and its identity (section 30.3's 6.1 and 6.4; CONSOLE_DESIGN.md sections 3.1, 3.2, 5.1) -------------

# Section 30.3's 6.1 (CONSOLE_DESIGN.md section 5.1): the secondary screens, in this order (Upload: M7 F7, 2026-11-26)
LIBRARY = [("New", "#/new"), ("Upload", "#/upload"), ("Runs", "#/runs"), ("Projects", "#/projects"),
           ("Cookbooks", "#/cookbooks"),
           ("Recipes", "#/recipes"), ("Engines", "#/engines"), ("Ops", "#/ops"), ("Settings", "#/settings")]
TOP_BAR = ("title", "live", "clock", "kpi", "switch", "settings-link", "library-button")
LAB = ("lab-night", "lab-day")
STATUS = ("status-good", "status-warning", "status-serious", "status-critical")
SCENE = ("poche", "lamp", "screen", "sky-top", "sky-bottom")
TEXT_TOKENS = ("ink", "ink-dim", "ink-faint", "accent", "why", "trap", "mech", "cost")      # tokens a rule may set text in
# CONSOLE_DESIGN.md section 3.2's values; its --c1 to --c7 are the kit's set for the mode (tokens.css:172-178, :138-144)
LAB_GIVEN = {
    "lab-night": {"ground": "#0E1311", "panel": "#151C19", "panel-2": "#1C2420", "sunk": "#0A0E0D", "line": "#2C3833",
                  "line-soft": "#212B27", "ink": "#E4EBE6", "ink-dim": "#A3B0A9", "ink-faint": "#7F8C86", "accent": "#6FD6A8",
                  "on-fill": "#0E1311", "status-good": "#0CA30C", "status-warning": "#FAB219", "status-serious": "#EC835A",
                  "status-critical": "#F2665E", "poche": "#26302C", "lamp": "#FFD59A", "screen": "#8FE3FF",
                  "sky-top": "#0A1220", "sky-bottom": "#13202B"},
    "lab-day": {"ground": "#ECEFE9", "panel": "#F7F9F5", "panel-2": "#E3E8E1", "sunk": "#D9E0D8", "line": "#C3CCC3",
                "line-soft": "#D6DDD5", "ink": "#17201C", "ink-dim": "#4E5B55", "ink-faint": "#5C6962", "accent": "#0A6E52",
                "on-fill": "#FFFFFF", "status-good": "#1D7A1D", "status-warning": "#8A5A00", "status-serious": "#B4532A",
                "status-critical": "#B3302C", "poche": "#C9D2C9", "lamp": "#FFE7C2", "screen": "#2E8FB0",
                "sky-top": "#DCE9EE", "sky-bottom": "#EEF3F1"},
}
LAB_KIT = {"lab-night": ("dark", "dark"), "lab-day": ("ledger", "light")}    # the kit block of its mode, its color-scheme


def _block(css: str, theme: str) -> dict[str, str]:
    """A theme block's tokens (tests/scripts/test_noetrix_themes.py:40-43)."""
    found = re.search(r':root\[data-theme="' + theme + r'"\][^{]*\{([^}]*)\}', css)
    assert found, f"no block for {theme}"
    return {k: v.strip() for k, v in re.findall(r"--([\w-]+):\s*([^;]+);", found.group(1))}


def _luminance(colour: str) -> float:
    """WCAG 2.1 relative luminance of `#rrggbb` (tests/scripts/test_noetrix_themes.py:46-50)."""
    rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _palette_below(block: dict[str, str]) -> list[str]:
    """M7-4's palette rule (tests/scripts/test_noetrix_themes.py:89-92): the chart steps under 3:1 on the theme's --panel."""
    return [f"c{i}" for i in range(1, 9) if _contrast(block[f"c{i}"], block["panel"]) < 3.0]


def test_the_top_bar_and_the_library_of_section_30_3():
    """6.1: the kit's rail and breadcrumbs go; the top bar holds the mark, the wordmark, the live dot and clock, the view
    switch, the KPI strip, the Library button and the Settings link; the Library is a nav of the eight secondary routes."""
    text, tags = _text("index.html"), _index().tags
    ids = {fields.get("id") for _, fields in tags}
    assert {"topbar", *TOP_BAR, "library", "view", "who", "main"} <= ids
    assert not ids & {"nav", "crumbs"} and not re.search(r'class="[^"]*\b(?:rail|crumbs|mark-word)\b', text)
    assert ("img", {"class": "brand-mark", "src": "/static/brand/mark.svg", "alt": "Intellix", "width": "28",
                    "height": "28"}) in tags
    library = re.search(r'<nav class="library" id="library" aria-label="Library" hidden>(.*?)</nav>', text, re.S)
    assert library is not None
    assert re.findall(r'<a href="([^"]+)" data-route="[a-z]+">([^<]+)</a>', library.group(1)) == [(h, n) for n, h in LIBRARY]
    switch = re.search(r'<nav class="view-switch" id="switch" aria-label="Studio view" hidden>(.*?)</nav>', text, re.S)
    assert switch is not None and re.findall(r'href="([^"]+)"', switch.group(1)) == [
        "#/?view=section", "#/?view=roster", "#/?view=list"]


def test_the_mark_is_a_plain_svg_file():
    """CONSOLE_DESIGN.md section 3.1: a file with no script and no style attribute; it names no other origin and no
    other file (the SVG namespace is a name, not a fetch)."""
    text = _text("brand/mark.svg")
    page = _Page(text)
    assert page.refused == [] and page.tags[0][0] == "svg"
    assert not {tag for tag, _ in page.tags} & {"script", "style", "foreignobject", "a", "image", "use", "feimage"}
    assert not [name for _, fields in page.tags for name in fields if name.endswith("href") or name.startswith("on")]
    assert REMOTE.findall(text.replace('"http://www.w3.org/2000/svg"', '""', 1)) == []


def test_the_lab_themes_define_every_kit_token_with_the_designs_values():
    """6.4: every token a kit theme block defines, the four --status-* and the scene's five, with section 3.2's values."""
    css, kit = _text("lab.css"), _text(_kit_rel("tokens/tokens.css"))
    for theme, given in LAB_GIVEN.items():
        block = _block(css, theme)
        kit_block = _block(kit, LAB_KIT[theme][0])
        assert set(kit_block) | set(STATUS) | set(SCENE) <= set(block), theme
        assert {k: block[k].upper() for k in given} == given, theme
        assert {f"c{i}": block[f"c{i}"] for i in range(1, 8)} == {f"c{i}": kit_block[f"c{i}"] for i in range(1, 8)}, theme
        assert re.search(r':root\[data-theme="' + theme + r'"\][^}]*color-scheme: ' + LAB_KIT[theme][1] + ";", css), theme


@pytest.mark.parametrize("theme", LAB)
def test_the_lab_themes_pass_the_palette_rule_with_no_relief(theme):
    """6.4: --c1 to --c8 at 3:1 or more on --panel, no relief entry. Text tokens reach 4.5:1 on both panels and --on-fill on
    --accent; a status colour, which is never text (its label is --ink), reaches 3:1 on --panel-2 (WCAG 1.4.11)."""
    block = _block(_text("lab.css"), theme)
    assert _palette_below(block) == []
    assert [(k, s) for k in TEXT_TOKENS for s in ("panel", "panel-2") if _contrast(block[k], block[s]) < 4.5] == []
    assert _contrast(block["on-fill"], block["accent"]) >= 4.5
    assert [k for k in STATUS if _contrast(block[k], block["panel-2"]) < 3.0] == []


def test_the_palette_rule_refuses_a_weak_step():
    block = {"panel": "#F7F9F5", **{f"c{i}": "#17201C" for i in range(1, 9)}, "c3": "#FAB219"}
    assert _palette_below(block) == ["c3"]
    assert round(_contrast("#E4EBE6", "#0E1311"), 2) == 15.47                  # CONSOLE_DESIGN.md section 3.2's ink on ground


@pytest.mark.parametrize("rel", JS)
def test_no_script_evaluates_text_as_code(rel):
    assert rel in EVAL_EXEMPT or EVAL.findall(_text(rel)) == [], rel


def _outside_app_js(root: Path) -> list[str]:
    """Section 30.6: the vendored scripts that are neither the kit's two nor a three bundle file its directory's README.md
    lists with its sha256 (on one line, beside its name)."""
    out = []
    for rel in (rel for rel in _files(root) if rel.endswith(".js") and server._VENDOR.fullmatch(rel)):
        three = THREE.match(rel)
        if three:
            readme = root / three.group(0) / "README.md"
            lines = readme.read_text(encoding="utf-8").splitlines() if readme.is_file() else []
            name, sha = rel.removeprefix(three.group(0)), _sha(root / rel)
            if any(name in line and sha in line for line in lines):
                continue
        elif KIT_SCRIPT.fullmatch(rel):
            continue
        out.append(rel)
    return out


def test_the_scripts_outside_app_js_are_the_kits_two_and_the_three_bundles():
    listed = _manifest_paths()
    assert {_kit_rel(p) for p in listed} >= set(EVAL_EXEMPT)
    assert set(KIT_SCRIPTS) <= listed                                        # the kit's MANIFEST.json covers its two
    assert _outside_app_js(STATIC) == []
    assert sorted(rel for rel in JS if rel not in APP_JS and not THREE.match(rel)) == sorted(map(_kit_rel, KIT_SCRIPTS))


def test_the_outside_scripts_rule_refuses_an_unlisted_script(tmp_path):
    bundle = "export const Scene = 1;\n"
    sha = hashlib.sha256(bundle.encode()).hexdigest()
    folder = "studio/vendor/three@0.186.1/"
    good = {folder + "three.min.js": bundle, folder + "README.md": f"| `three.min.js` | {sha} |\n",
            "vendor/arsenal@1/kits/web-ui/ui.classic.js": "", "vendor/arsenal@1/kits/web-ui/icons/icons.js": ""}
    assert _outside_app_js(_tree(tmp_path / "good", good)) == []
    broken = [{folder + "three.min.js": bundle},                                                   # no README.md
              {folder + "three.min.js": bundle, folder + "README.md": f"| `three.min.js` | {'0' * 64} |\n"},  # another sum
              {folder + "three.min.js": bundle, folder + "README.md": f"| `three.min.js` |\n| {sha} |\n"},    # apart
              {**good, folder + "extra.js": bundle},                                               # a file it does not list
              {"vendor/lib@1/x.js": ""}, {"studio/vendor/lib@1/x.js": ""}]                         # another library
    for i, files in enumerate(broken):
        assert len(_outside_app_js(_tree(tmp_path / str(i), files))) == 1, files


@pytest.mark.parametrize("rel", APP_JS)
def test_no_app_script_runs_text_as_code_by_another_door(rel):
    """A string timer, `Function(` without `new`, a worker, a blob's URL or a `javascript:` URL."""
    code = _code(rel)
    assert not re.search(r"""\bset(?:Timeout|Interval)\s*\(\s*["'`]""", code), rel
    assert not re.search(r"(?<![.\w])Function\s*\(|\bimportScripts\b|\bnew\s+(?:Shared)?Worker\b|createObjectURL|javascript:",
                         code, re.I), rel


def _uncommented(text: str, css: bool = False) -> str:
    """Comments out, keeping every `//` that follows a quote, a backtick, a parenthesis or a colon: that is a URL's."""
    line = "" if css else r"""|(?<!["'`(:])//[^\n]*"""
    return re.sub(r"/\*.*?\*/" + line, "", text, flags=re.S)


@pytest.mark.parametrize(("text", "css"), [
    ('fetch("//collect.example.com/x");', False), ("fetch(`//collect.example.com/x`);", False),
    ("a.src = '//collect.example.com/x';", False), ("x(//collect.example.com/x)", False),
    ("a { background: url(//img.example.com/a.png); }", True), ('@import "//fonts.example.com/a.css";', True),
    ("a { background: url( //img.example.com/a.png ); }", True), ("// https://x.example.com is a comment\n", False)])
def test_the_origin_scan_sees_a_protocol_relative_url_and_not_a_comment(text, css):
    seen = REMOTE.findall(_uncommented(text, css))
    assert bool(seen) is not text.startswith("// "), (text, seen)


@pytest.mark.parametrize("rel", [*APP_JS, "app.css", "lab.css", "index.html"])
def test_the_shells_own_files_name_no_other_origin_but_the_sdk(rel):
    """Section 2.3: a fetch, a font, an `@import` or an image from another host. app.js names the SDK's URL, once."""
    code = re.sub(r"<!--.*?-->", "", _uncommented(_text(rel), rel.endswith(".css")), flags=re.S)
    found = REMOTE.findall(code.replace(f'"{SDK}"', '""', 1) if rel == "app.js" else code)
    assert found == [], (rel, found)
    if rel.endswith(".css"):
        for ref in re.findall(r"""url\(\s*["']?([^"')]+)""", code):
            assert not ref.startswith("\\") and ":" not in ref.split("/")[0] or ref.startswith("data:image/"), ref
            assert not ref.startswith("/") or server.static_file(STATIC, ref.removeprefix("/static/")) is not None, ref


def test_the_only_dynamic_import_takes_its_name_from_the_route_table():
    """The module a route loads is one of the table's literals, never a value of the URL."""
    found = {rel: re.findall(r"\bimport\s*\(([^)]*)\)", _code(rel)) for rel in APP_JS}
    assert found.pop("app.js") == ["`./views/${hit.name}.js`"]
    for rel, names in found.items():                                        # section 6.5: a later module's own, by name
        assert all(re.fullmatch(r'"\.{1,2}/[a-z/]+\.js"', name) for name in names), (rel, names)
    table = re.search(r"const ROUTES = \[\n(.*?)\n\];", _code("app.js"), re.S).group(1)
    rows = [re.fullmatch(r'\s*\[/\^.*\$/, "([a-z]+)", \[[^\]]*\], "[a-z]+"\],', row) for row in table.splitlines()]
    assert all(rows), table
    assert {row.group(1) for row in rows} == set(VIEWS)


ROUTE_LITERAL = re.compile(r'"#/[a-z/]*"')                # a fixed route: "#/", "#/new", "#/settings"


def _one_call(value: str, name: str) -> bool:
    """`value` is exactly one call of `name`: the parenthesis it opens closes at its end."""
    if not value.startswith(name + "("):
        return False
    depth = 0
    for i, ch in enumerate(value):
        depth += (ch == "(") - (ch == ")")
        if ch == ")" and depth == 0:
            return i == len(value) - 1
    return False


def _rest_of_call(code: str, start: int) -> str:
    """The text from `start` to the parenthesis that closes the call `start` is inside."""
    depth = 1
    for i in range(start, len(code)):
        depth += (code[i] == "(") - (code[i] == ")")
        if depth == 0:
            return code[start:i].strip()
    return code[start:]


def _route_value(value: str) -> bool:
    """Section 30.6's one door: a fixed route literal, or a single `routeHref(...)` call and nothing around it."""
    return bool(ROUTE_LITERAL.fullmatch(value)) or _one_call(value, "routeHref")


def _navigation_problems(code: str) -> list[str]:
    """What in `code` moves the page, or becomes an `href`, a `src` or a form's target, other than a fixed route."""
    moves = (r"location\s*\.\s*(?:assign|replace)\b|location(?:\.href)?\s*=[^=]|window\.open\b|\.action\s*=|\.href\s*=|pushState"
             r"""|location\s*\[|setAttributeNS\b|\[\s*["'](?:href|src|action|formaction|srcdoc|hash)["']\s*\]\s*=[^=]"""
             r"|location\s*\.\s*(?:search|pathname|host|hostname|protocol|port)\s*=[^=]|location\s*\.\s*hash\s*\+="
             # an object-literal key, quoted or not, after `{` or `,` (a ternary's `? href :` is no key)
             r"""|[{,]\s*["']?\b(?:href|src|action|formaction|srcdoc)["']?\s*:""")
    out = re.findall(moves, code)
    out += [f"location.hash = {v}" for v in re.findall(r"location\.hash\s*=\s*([^;]+);", code) if not _route_value(v.strip())]
    out += [f"replaceState({v})" for v in re.findall(r"history\.replaceState\(([^;]*)\);", code)
            if v not in ('null, "", "/#" + route', 'null, "", "/#" + path + search')]
    for found in re.finditer(r"""setAttribute\(\s*["'`](href|src|action|formaction|srcdoc|style)["'`]\s*,\s*""", code, re.I):
        value = _rest_of_call(code, found.end())
        if found.group(1).lower() != "href" or not (_route_value(value) or _one_call(value, "signedUrl")):
            out.append(f"setAttribute({found.group(1)}, {value})")
    out += [f".src = {v}" for v in re.findall(r"\.src\s*=\s*([^;]+);", code) if v != "SDK" and not _one_call(v, "signedUrl")]
    return out


@pytest.mark.parametrize("rel", APP_JS)
def test_the_page_never_navigates_by_a_value(rel):
    """`?r=`, the hash or a query's value never reaches `location`, an `href`, a `src` or a form: only fixed routes do, and
    a route built from data goes through `routeHref` (section 30.6), which encodes each part."""
    assert _navigation_problems(_code(rel)) == [], rel


def test_the_navigation_rule_opens_one_door():
    good = ['a.setAttribute("href", routeHref(["run", card.run_id], { tab: "steps" }));',
            'location.hash = routeHref(["run", id]);', 'location.hash = "#/new";', 'a.setAttribute("href", "#/runs");',
            'history.replaceState(null, "", "/#" + route);', 'const x = on ? href : "#/";', 'return ok ? href : null;',
            'img.src = signedUrl(view.content_url);', 'dl.setAttribute("href", signedUrl(view.download_url));']
    bad = ['a.setAttribute("href", "#/run/" + id);', 'location.hash = "#/run/" + id;', 'a.href = routeHref(["run", id]);',
           'location.hash = routeHref(["run", id]) + extra;', 'a.setAttribute("href", routeHref(x) + y);',
           'a.setAttribute("href", routeHref(x), y);', 'img.setAttribute("src", routeHref(["run", id]));',
           'a.setAttribute("style", "color: red");', 'location.hash = routeHref(a) || b;', 'location = routeHref(["run", id]);',
           'window.open(routeHref(["run", id]));', 'img.src = routeHref(["run", id]);', 'location.hash = `#/run/${id}`;',
           'Object.assign(a, { href: "#/run/" + id });', 'a.setAttributeNS(null, "href", "#/run/" + id);',
           'a["href"] = "#/run/" + id;', 'location["hash"] = "#/run/" + id;',
           'Object.assign(a, { "href": "#/run/" + id });', "Object.assign(a, { 'src': x });", 'f(a, { x: 1, href: y });',
           'a.setAttribute("HREF", "#/run/" + id);', "a.setAttribute(`href`, '#/run/' + id);", 'a.setAttribute("Style", x);',
           'location.search = "?r=" + id;', 'location.pathname = "/x";', 'location.host = h;', 'location.hostname = h;',
           'location.protocol = "http:";', 'location.port = "80";', 'location.hash += id;',
           'img.src = signedUrl(x) + y;', 'img.setAttribute("src", signedUrl(x));', 'a.href = signedUrl(x);']
    assert [_navigation_problems(line) for line in good] == [[]] * len(good)
    assert all(_navigation_problems(line) for line in bad), [line for line in bad if not _navigation_problems(line)]


def test_the_signed_door_is_defined_once_and_checks_the_origin():
    """`signedUrl` (the scan's second door) lives in views/artifact.js only and throws unless the URL is /api/artifacts/."""
    users = [rel for rel in APP_JS if "signedUrl" in _code(rel)]
    assert users == ["views/artifact.js"], users
    text = _text("views/artifact.js")
    assert 'const signed = (url) => typeof url === "string" && url.startsWith("/api/artifacts/");' in text
    assert ('function signedUrl(url) {\n  if (!signed(url)) throw new Error("not a signed artifact url");\n'
            '  return url;\n}\n') in text


@pytest.mark.parametrize("rel", APP_JS)
def test_every_static_import_resolves(rel):
    """A dynamic `import()` may name a module another package adds later (section 6.5), so only static ones are held."""
    _imports(rel)


def test_the_import_pattern_reads_each_static_form_and_no_dynamic_one():
    text = ('import "./a.js";\nimport { b,\n  c } from "./b.js";\nexport * from "../c.js";\nexport const d = "./no.js";\n'
            'const e = await import("./later.js");\nimport * as f from \'./f.js\';\n')
    assert [a or b for a, b in IMPORT.findall(text)] == ["./a.js", "./b.js", "../c.js", "./f.js"]


@pytest.mark.parametrize("rel", APP_JS)
def test_text_reaches_the_dom_through_textcontent_only(rel):
    """Section 1.4: no HTML sink in app JS but the one function that inserts render.py's HTML."""
    found = SINKS.findall(_text(rel))                                       # comments included: the word is not written
    assert found == (["innerHTML"] if rel == HTML_SINK[0] else []), rel


def test_the_one_html_sink_is_the_named_function():
    body = re.search(r"export function " + HTML_SINK[1] + r"\(el, html\) \{\n(.*?)\n\}\n", _text(HTML_SINK[0]), re.S)
    assert body is not None and body.group(1).strip() == "el.innerHTML = html;"


def test_the_apps_scripts_fit_the_budget():
    """Section 6.6: everything index.html loads as a script, with all it imports statically, gzip, at most 150 KB."""
    todo = [_static_ref(f["src"]) for f in _scripts()]
    graph: list[str] = []
    while todo:
        rel = todo.pop()
        if rel not in graph:
            graph.append(rel)
            todo += _imports(rel) if rel in APP_JS else []
    assert set(SHELL) - {"index.html", "app.css", "lab.css"} <= set(graph)
    assert sum(len(gzip.compress(STATIC.joinpath(rel).read_bytes(), 9)) for rel in graph) <= BUDGET


def _studio_js_gzip(root: Path) -> int:
    """Section 30.3's 6.6: every `.js` under static/studio/ but vendor/, gzip -9, summed per file as the app's budget is."""
    studio = [rel for rel in _files(root)
              if rel.startswith("studio/") and not rel.startswith("studio/vendor/") and rel.endswith(".js")]
    return sum(len(gzip.compress(root.joinpath(rel).read_bytes(), 9)) for rel in studio)


def test_the_studio_scripts_fit_their_budget():
    assert _studio_js_gzip(STATIC) <= STUDIO_BUDGET


def test_the_studio_budget_counts_its_scripts_and_not_its_vendor(tmp_path):
    noise = "".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(4000))      # hex: about half survives gzip
    vendored = _tree(tmp_path / "vendor", {"studio/vendor/three@0.186.1/three.min.js": noise, "studio/ui/a.js": "export {};\n"})
    assert _studio_js_gzip(vendored) <= STUDIO_BUDGET
    assert _studio_js_gzip(_tree(tmp_path / "own", {"studio/scene/big.js": noise})) > STUDIO_BUDGET


def _wasm_named(root: Path) -> list[str]:
    """Section 30.2: the files that name `WebAssembly` other than `studio/engine/engine.js` calling
    `WebAssembly.instantiate(<bytes>, {})` (its comments may name it; no other file's may)."""
    out = []
    for rel in _text_files(root):
        data = root.joinpath(rel).read_bytes()
        if rel != ENGINE_JS:
            out += [rel] if b"WebAssembly" in data else []
            continue
        code = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", "", data.decode("utf-8"), flags=re.S)
        calls = re.findall(r"\bWebAssembly\.instantiate\(\s*[A-Za-z_$][\w$]*\s*,\s*\{\s*\}\s*\)", code)
        out += [rel] if code.count("WebAssembly") != len(calls) else []
    return out


def test_only_the_engine_names_webassembly():
    assert _wasm_named(STATIC) == []


def test_the_webassembly_rule_refuses_every_other_use(tmp_path):
    call = "export async function load(bytes) { return WebAssembly.instantiate(bytes, {}); }\n"
    good = {ENGINE_JS: "// the one file that names WebAssembly (section 30.2)\n" + call}
    assert _wasm_named(_tree(tmp_path / "good", good)) == []
    broken = [{ENGINE_JS: call + "const ok = typeof WebAssembly;\n"}, {ENGINE_JS: call.replace("{})", "imports)")},
              {ENGINE_JS: call.replace("instantiate(bytes", "instantiateStreaming(fetch(url)")},
              {ENGINE_JS: call.replace("instantiate", "compile").replace(", {}", "")},
              {"studio/scene/scene.js": call}, {"studio/ui/session.js": "// no WebAssembly here\n"},
              {"studio/engine/abi.js": call}]
    for i, files in enumerate(broken):
        assert _wasm_named(_tree(tmp_path / str(i), files)) == list(files), files


def test_no_static_file_and_not_the_csp_holds_an_unsafe_source():
    """Section 30.2: with its quotes, so `'wasm-unsafe-eval'` (in S3's CSP line, and in a comment) is not one."""
    assert [rel for rel in SCANNED if UNSAFE.search(STATIC.joinpath(rel).read_bytes())] == []
    assert UNSAFE.search(server.CSP.encode()) is None


def test_the_unsafe_scan_sees_the_quoted_tokens_only(tmp_path):
    root = _tree(tmp_path, {"a.js": "// 'wasm-unsafe-eval' lets the engine's module compile; unsafe-eval is never sent\n",
                            "b.js": "const csp = \"script-src 'self' 'unsafe-eval'\";\n", "c.css": "/* 'unsafe-inline' */\n",
                            **_engine_files(_module(b"'unsafe-inline'"))})
    assert [rel for rel in _scanned(root) if UNSAFE.search(root.joinpath(rel).read_bytes())] == [
        "b.js", "c.css", next(rel for rel in _engine_files(_module(b"'unsafe-inline'")) if rel.endswith(".wasm"))]


@pytest.mark.parametrize("rel", APP_JS)
def test_the_sdk_is_read_as_an_optional_global(rel):
    """Section 6.1: every module reads `window.Telegram?.WebApp` and does without it."""
    code = _code(rel)
    for found in re.finditer(r"Telegram\??\.\w+", code):
        assert code[max(0, found.start() - 7):found.end()] == "window.Telegram?.WebApp", (rel, found.group(0))


def test_only_app_js_names_the_sdk_and_by_the_csps_source():
    assert SDK in server.CSP.replace(";", " ").split()
    assert _code("app.js").count("telegram.org") == _code("app.js").count(f'"{SDK}"') == 1
    assert not any("telegram.org" in _code(rel) for rel in APP_JS if rel != "app.js")
    assert all(host in _code("app.js") for host in ('"127.0.0.1"', '"localhost"', '"[::1]"'))
    # C3-4: the SDK is loaded in one place, off the local page only, and from that one URL
    calls = [line.strip() for line in re.findall(r"[^\n]*\bloadSdk\(\)[^\n]*", _code("app.js"))]
    assert calls == ["function loadSdk() {", "if (!LOCAL && !tg()) await loadSdk();"]
    assert _code("app.js").count("loadSdk(") == 2 and _code("app.js").count("SDK;") == 1


def test_the_token_is_kept_in_no_storage():
    """Section 6.2: `{token, expiresAt}` in module memory only; sessionStorage holds the local page's initData alone."""
    for rel in APP_JS:
        code = _code(rel)
        assert "localStorage" not in code and "document.cookie" not in code and "indexedDB" not in code, rel
        assert "sessionStorage" not in code or rel == "auth.js", rel
    assert re.findall(r"sessionStorage\.\w+\([^;]*\)", _code("auth.js")) == [
        "sessionStorage.getItem(STORE)", "sessionStorage.setItem(STORE, found.raw)"]      # the initData as it was read


@pytest.mark.parametrize("rel", APP_JS)
def test_the_token_reaches_no_log_and_no_url(rel):
    """Sections 6.2 and 2.6: nothing of the session is logged, and the token travels in the `Authorization` header only."""
    code = _code(rel)
    assert "console." not in code and "alert(" not in code, rel
    assert not re.search(r"""[?&][\w-]*=[^;\n]*\btoken\b""", code), rel            # no query built with it
    uses = [line.strip() for line in re.findall(r"[^\n]*\btoken\(\)[^\n]*", code)]
    assert uses == {"api.js": ["if (token()) headers.Authorization = `Bearer ${token()}`;"],
                    "auth.js": ["export function token() {"],
                    "stream.js": ['const headers = { Authorization: "Bearer " + token(), Accept: "text/event-stream" };',
                                  'const response = await fetch(target, { headers: { Authorization: "Bearer " + token() },'
                                  " signal: controller.signal });"]}.get(rel, []), (rel, uses)
    own = {"session.token": ["  return session ? session.token : null;"],
           "out.token": ["    session = { token: out.token, expiresAt: out.expires_at };"]}
    for name, lines in own.items():
        found = [line.rstrip() for line in re.findall(r"[^\n]*" + re.escape(name) + r"[^\n]*", code)]
        assert found == (lines if rel == "auth.js" else []), (rel, found)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the client's own guard is not run here")
def test_the_bearer_goes_only_to_the_consoles_own_api(tmp_path):
    """api() refuses a path that is not `/api/...` before it reads the token: the CSP's connect-src is not the only guard."""
    probe = tmp_path / "probe.mjs"
    probe.write_text(BEARER_PROBE, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), STATIC.as_uri() + "/"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-400:]
    sent, refused, signed_in = json.loads(done.stdout)
    assert sent == [["/api/me", "Bearer T"]]                                 # nothing else was fetched at all
    assert refused == [[path, "TypeError"] for path in ("https://evil.example/c", "//evil.example/c", "/static/app.js",
                                                        "api/me", "/apix", "https://evil.example/api/me",
                                                        "//evil.example/api/me")]
    assert signed_in[0] == "/api/session"                                    # the sign-in: no query, no other URL


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the client's own guard is not run here")
def test_the_stream_sends_the_bearer_only_to_the_consoles_own_api(tmp_path):
    """openStream refuses a stream or poll path that is not `/api/...` before anything is fetched (the lead, M7-3's merge)."""
    hostile = ("https://evil.example/api/stream", "//evil.example/api/stream", "/static/x", "api/stream")
    pairs = json.dumps([[h, None] for h in hostile] + [["/api/stream", h] for h in hostile])
    probe = tmp_path / "stream_probe.mjs"
    probe.write_text(BEARER_PROBE.split("const { api }")[0] + "await auth.signIn();\n"
                     'const { openStream } = await import(S + "stream.js");\n'
                     f"for (const [url, pollUrl] of {pairs}) {{\n"
                     "  try { openStream({ url, pollUrl, lastId: null, onEvent() {}, onState() {} }); refused.push('opened'); }\n"
                     "  catch (e) { refused.push(e.name); }\n}\n"
                     "process.stdout.write(JSON.stringify([sent.slice(1), refused]));\n", encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), STATIC.as_uri() + "/"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-400:]
    sent, refused = json.loads(done.stdout)
    assert sent == [] and refused == ["TypeError"] * (2 * len(hostile))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the client's own guard is not run here")
def test_the_studio_stream_sends_the_bearer_only_to_the_consoles_own_api_and_resumes_only_from_a_cursor(tmp_path):
    """Section 30.3's 6.2: the studio mode keeps section 5.4's guard (a stream or poll path that is not `/api/...` is
    refused before anything is fetched), polls only its own route (no pollUrl is a TypeError, never /api/home), and takes a
    `lastId` that is null or an opaque cursor `^[0-9a-f]{8}\\.[0-9]+$` only. A good call opens, and is closed before it
    fetches."""
    studio = "/api/studio/stream?run=run_1"
    hostile = ("https://evil.example/api/studio", "//evil.example/api/studio", "/static/x", "api/studio")
    calls = [[h, "/api/studio", None] for h in hostile] + [[studio, h, None] for h in hostile] + [[studio, None, None]]
    bad_ids = [12, "12", "0A1B2C3D.1", "0a1b2c3d", "0a1b2c3d.", "0a1b2c3d.1 ", "0a1b2c3d.-1", "0a1b2c3d.1\n", "0a1b2c3.1"]
    calls += [[studio, "/api/studio?run=run_1", bad] for bad in bad_ids]
    good = [[studio, "/api/studio?run=run_1", "0a1b2c3d.0"], [studio, "/api/studio?run=run_1", None]]
    probe = tmp_path / "studio_probe.mjs"
    probe.write_text(BEARER_PROBE.split("const { api }")[0] + "await auth.signIn();\n"
                     'const { openStream } = await import(S + "stream.js");\n'
                     f"for (const [url, pollUrl, lastId] of {json.dumps(calls + good)}) {{\n"
                     "  try {\n"
                     "    openStream({ url, pollUrl, lastId, onEvent() {}, onState() {}, studio: true }).close();\n"
                     "    refused.push('opened');\n"
                     "  } catch (e) { refused.push(e.name); }\n}\n"
                     "await new Promise((done) => setTimeout(done, 50));\n"
                     "process.stdout.write(JSON.stringify([sent.slice(1), refused]));\n", encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), STATIC.as_uri() + "/"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-400:]
    sent, refused = json.loads(done.stdout)
    assert sent == []                                                        # nothing at all after the sign-in
    assert refused == ["TypeError"] * len(calls) + ["opened"] * len(good)


# The studio mode's behaviour by node over fakes (section 30.5's S1 acceptance): a scripted fetch answers each request in
# turn, from argv[3]'s plan of [status, body, content type]; every wait runs at once, the 15 s and 30 s watchdogs never.
STUDIO_PROBE = """\
const S = process.argv[2];
const PLAN = JSON.parse(process.argv[3]);
const later = globalThis.setTimeout;
globalThis.setTimeout = (run, ms, ...rest) => {
  const timer = later(run, ms >= 15000 ? 2 ** 31 - 1 : 0, ...rest);
  if (ms >= 15000) timer.unref();
  return timer;
};
globalThis.window = {};
globalThis.sessionStorage = { getItem: () => "x", setItem() {} };
globalThis.location = { hash: "", hostname: "127.0.0.1", search: "", href: "http://127.0.0.1/" };
const sent = [], events = [], states = [], expired = [];
let finish;
const finished = new Promise((done) => { finish = done; });
globalThis.fetch = async (url, init) => {
  const u = new URL(String(url), location.href);
  if (u.pathname === "/api/session") {
    return new Response(JSON.stringify({ token: "T", expires_at: "x" }), { headers: { "Content-Type": "application/json" } });
  }
  sent.push([u.pathname, Object.fromEntries(u.searchParams), init.headers["Last-Event-ID"] ?? null, init.headers.Authorization]);
  const next = PLAN.shift();
  if (!next) { finish(); return new Promise(() => {}); }
  return new Response(next[1], { status: next[0], headers: { "Content-Type": next[2] } });
};
const auth = await import(S + "auth.js");
auth.onExpired((message) => { expired.push(message); });
await auth.signIn();
const { openStream } = await import(S + "stream.js");
const view = openStream({ url: "/api/studio/stream?run=r", pollUrl: "/api/studio?run=r", lastId: "0a1b2c3d.10", studio: true,
  onEvent: (kind, data, id) => { events.push([kind, id]); },
  onState: (state, reason) => { states.push([state, reason]); if (state === "expired") finish(); } });
await Promise.race([finished, new Promise((done) => later(done, 5000))]);
await new Promise((done) => later(done, 50));
view.close();
process.stdout.write(JSON.stringify({ sent, events, states, expired }));
process.exit(0);
"""


# Five studio sessions in a row (mounted, released, disposed at once: the 120 s timer runs at 0), on a copy of the static
# files whose auth.js also exports its listener count. Each [listeners, a new session came, the disposed one's leftovers].
LEAK_PROBE = """\
const S = process.argv[2];
const later = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => later(fn, ms >= 100000 ? 0 : ms, ...rest);
globalThis.window = {};
globalThis.location = { href: "http://127.0.0.1/", hostname: "127.0.0.1", hash: "", search: "" };
globalThis.sessionStorage = { getItem: () => "", setItem() {} };
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
globalThis.fetch = () => new Promise(() => {});
const auth = await import(S + "auth.js");
const { studioSession } = await import(S + "studio/ui/session.js");
const tick = () => new Promise((done) => later(done, 20));
const out = [];
for (let i = 0; i < 5; i++) {
  const session = studioSession();
  session.open({ run_id: null, project: null }).catch(() => {});
  const release = session.mountStage({}, { stop: { kind: "building" } });
  await tick();
  release();
  await tick();
  out.push([auth.__count(), studioSession() !== session, [session.snapshot, session.home, session.activity.length]]);
}
process.stdout.write(JSON.stringify(out));
process.exit(0);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the studio session is not run over fakes here")
def test_a_disposed_studio_session_leaves_no_listener_behind(tmp_path):
    """AR4: auth.js keeps every onExpired listener and cannot drop one, so session.js registers one for the page's life
    (it ends the latest session), not one per session; a disposed session keeps no snapshot, Home view or activity."""
    copy = tmp_path / "static"
    shutil.copytree(STATIC, copy, ignore=shutil.ignore_patterns("vendor", "scene", "engine"))
    with copy.joinpath("auth.js").open("a", encoding="utf-8", newline="\n") as out:
        out.write("export const __count = () => listeners.length;\n")
    probe = tmp_path / "leak_probe.mjs"
    probe.write_text(LEAK_PROBE, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), copy.as_uri() + "/"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-400:]
    cycles = json.loads(done.stdout)
    assert [count for count, _, _ in cycles] == [1] * 5 and all(renewed for _, renewed, _ in cycles)
    assert all(left == [None, None, 0] for _, _, left in cycles)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the studio mode is not run over fakes here")
def test_the_studio_mode_by_node_over_fakes(tmp_path):
    """Section 30.3's 6.2 by node: a frame whose id is no cursor fails the stream and is never sent back; three failures
    poll with after=<cursor> and poll=failures (no limit); a StudioPoll gives its snapshot, then its deltas; a poll holding
    a delta whose cursor is no cursor gives nothing; a 401 gives the state expired and exactly one expired(<message>)."""
    def sse(kind: str, cursor: str) -> str:
        return f"id: {cursor}\nevent: {kind}\ndata: {json.dumps({'kind': kind, 'cursor': cursor})}\n\n"

    def poll(cursor: str, snapshot: bool, deltas: list[str]) -> list:
        body = {"cursor": cursor, "snapshot": {"cursor": cursor} if snapshot else None,
                "deltas": [{"kind": "banner", "cursor": one} for one in deltas]}
        return [200, json.dumps(body), "application/json"]

    refused = [503, json.dumps({"error": {"code": "unavailable", "message": "down"}}), "application/json"]
    plan = [[200, sse("presence", "0a1b2c3d.11") + sse("presence", "../0a1b2c3d.12") + sse("presence", "0a1b2c3d.13"),
             "text/event-stream"], refused, refused,
            poll("ffff0000.20", True, ["ffff0000.18", "ffff0000.19"]),
            poll("ffff0000.30", False, ["ffff0000.21", "ffff0000."]),
            [401, json.dumps({"error": {"code": "expired", "message": "The session has ended."}}), "application/json"]]
    probe = tmp_path / "studio_mode.mjs"
    probe.write_text(STUDIO_PROBE, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), STATIC.as_uri() + "/", json.dumps(plan)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
    out = json.loads(done.stdout)
    stream, polled = ["/api/studio/stream", {"run": "r"}], ["/api/studio", {"run": "r", "poll": "failures"}]
    assert out["sent"] == [[*stream, "0a1b2c3d.10", "Bearer T"], [*stream, "0a1b2c3d.11", "Bearer T"],
                           [*stream, "0a1b2c3d.11", "Bearer T"],
                           *([polled[0], {**polled[1], "after": after}, None, "Bearer T"]
                             for after in ("0a1b2c3d.11", "ffff0000.20", "ffff0000.20"))]
    assert out["events"] == [["presence", "0a1b2c3d.11"], ["snapshot", "ffff0000.20"], ["banner", "ffff0000.18"],
                             ["banner", "ffff0000.19"]]
    assert out["states"] == [["live", None], ["reconnecting", None], ["polling", "failures"], ["expired", None]]
    assert out["expired"] == ["The session has ended."]


# routeHref (views/common.js) feeds app.js's own router, its table, parse() and match() taken from its text: each value
# reaches the run view as one parameter, decoded unchanged (section 30.6; app.js:179-189).
ROUTE_PROBE = """\
const { routeHref } = await import(process.argv[2] + "views/common.js");
globalThis.location = { hash: "" };
ROUTER
const out = VALUES.map((x) => {
  location.hash = routeHref(["run", x]);
  const { path, search } = parse();
  return [location.hash, search, match(path)];
});
out.push(routeHref(["run", "r 1"], { tab: "studio" }), routeHref(["runs"]), routeHref([]));
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: routeHref is not run against the router here")
def test_route_href_reaches_the_run_view_as_one_parameter_decoded_unchanged(tmp_path):
    code = _code("app.js")
    router = [re.search(pattern, code, re.S | re.M).group(0) for pattern in
              (r"^const ROUTES = \[\n.*?\n\];$", r"^function parse\(\) \{\n.*?\n\}$", r"^function match\(path\) \{\n.*?\n\}$")]
    hrefs = {"../x": "#/run/..%2Fx", "a/b": "#/run/a%2Fb", "#": "#/run/%23", "?x=1": "#/run/%3Fx%3D1", "%2F": "#/run/%252F"}
    probe = tmp_path / "route_probe.mjs"
    probe.write_text(ROUTE_PROBE.replace("ROUTER", "\n".join(router)).replace("VALUES", json.dumps(list(hrefs))),
                     encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), STATIC.as_uri() + "/"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
    *runs, with_query, runs_list, home = json.loads(done.stdout)
    assert runs == [[href, "", {"name": "run", "nav": "runs", "params": {"id": x}}] for x, href in hrefs.items()]
    assert (with_query, runs_list, home) == ("#/run/r%201?tab=studio", "#/runs", "#/")


def test_the_modules_export_section_6_2s_names():
    exports = {rel: set(re.findall(r"^export (?:async )?(?:function|class|const) (\w+)", _text(rel), re.M)) for rel in APP_JS}
    assert exports["auth.js"] == {"signIn", "token", "onExpired", "expired"}
    assert exports["api.js"] >= {"ApiError", "api", "newKey"}
    assert exports["views/common.js"] >= {"problemPanel", "skeleton", "setMainButton", "clearMainButton", "toast", "fmtUsd",
                                          "fmtDuration", "fmtTime", HTML_SINK[1], "routeHref"}
    assert "{ body, key, signal, timeoutMs = 15000 } = {}" in _text("api.js")


def test_the_router_names_every_module_of_section_6_3_and_the_fixed_texts():
    code = _code("app.js")
    assert all(f'"{name}"' in code for name in VIEWS)
    assert "This screen is not available yet" in code
    assert "Session expired - reopen from the menu button" in code          # section 2.5's two texts
    assert "Session expired - run `dsa console open` again" in code
    assert 'history.replaceState(null, "", "/#" + route)' in code           # section 6.3


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the scripts' syntax is not checked here")
@pytest.mark.parametrize("rel", APP_JS)
def test_every_app_script_parses_as_a_module(rel, tmp_path):
    copy = tmp_path / "module.mjs"
    copy.write_bytes(STATIC.joinpath(rel).read_bytes())
    done = subprocess.run(["node", "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
