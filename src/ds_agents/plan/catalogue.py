"""The content catalogue: every cookbook, pack, table, check and schema id a plan may name (docs/contracts/M3a.md section 2.9).

Contract:
- `load_catalogue(root)` reads `root/cookbooks/<area>/*.md` (not an area called `goldens`), every `root/skills/<pack>/` except
  `_shared`, and `root/contracts/` (its top level and its `schemas/`).
  Areas, files and pack directories are visited in sorted code-point order.
  If `root/cookbooks`, `root/skills` or `root/contracts` is not a directory it raises `ContentError` (L005).
- It never raises for a bad item and it is never silently partial. A cookbook with issues is left out and its issues are kept.
  A pack with any issue is left out whole, with its tables, checks, rubrics and schema ids, and its issues are kept. L013 (two
  pack directories, loaded or not, with a table of one basename) and L014 (one check id defined in two loaded packs) put both
  packs out; L014 also puts out a loaded pack that defines a platform check id (`checks.models.PLATFORM_CHECK_IDS`, M5a 6.4).
  `Catalogue.issues` holds everything that did not load, sorted.
- `checks` holds the kept packs' checks and, in every catalogue, each platform check as `CheckInfo(pack="platform")` with its
  defaults from `checks.models.PLATFORM_CHECK_DEFAULTS` (M5a 6.4; Revision 16, M5-2 ruling 5).
- `schema_ids` are the SCHEMA_ID stems of `contracts/*.json` and `contracts/schemas/*.json`, plus the kept packs' schema ids.
- A cookbook is not checked against the packs here: its `skills`, tables, rubrics and contracts are the compiler's to resolve.
  One exception, L016 rule (i) (M5a Revision 21), needs the tables: a cookbook whose display texts (`cookbooks.explain_texts`)
  name a method token of a kept table its `tables.evaluate` steps evaluate (the values of `out.test`, `out.fallback`,
  `out.effect_size`, `out.ci_method`, the pick columns `out.chart`, `out.engine`, `out.scheme`, `out.function`, and each member
  of an `out.options` set; not `*`, `none`, `tie` or empty) is left out with one L016 per (text, token). Text and token are
  normalised alike (Revision 21 addendum A): NFKC, every `Pd` character made `-`, lowercase, every run of `_`, `-` and
  whitespace made one space. A token occurs when no letter or digit touches it in either form of the text: (a) every
  apostrophe (U+0027, U+2019) deleted, or (b) every apostrophe followed by `s` at a word end deleted with the `s`. A
  `value_labels` entry is not checked against a token equal to its own key. The issue has no line: it names the text by its
  front-matter key.

Reads the content tree; no other I/O. Imports no `engine` module (`engine/runtime.py` imports this one)."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ds_agents.checks.models import PLATFORM_CHECK_DEFAULTS, PLATFORM_CHECK_IDS

from .content import ContentError, ContentIssue, new_issue
from .cookbooks import LoadedCookbook, explain_texts, load_cookbook
from .ir import SCHEMA_ID
from .skills import CheckInfo, LoadedPack, _load_pack_with_tables
from .tables import DecisionTable

__all__ = ["Catalogue", "load_catalogue"]

_PLATFORM_CHECKS = {check_id: CheckInfo(id=check_id, pack="platform", on_fail_default=PLATFORM_CHECK_DEFAULTS[check_id][0],
                                        blocking_default=PLATFORM_CHECK_DEFAULTS[check_id][1])
                    for check_id in sorted(PLATFORM_CHECK_IDS)}


@dataclass(frozen=True)
class Catalogue:
    cookbooks: Mapping[str, LoadedCookbook]      # by id; only files that loaded without issues
    packs: Mapping[str, LoadedPack]              # by pack id
    tables: Mapping[str, DecisionTable]          # by key
    checks: Mapping[str, CheckInfo]              # by check id, over every kept pack, then the platform checks
    schema_ids: frozenset[str]                   # SCHEMA_ID stems of contracts/*.json, contracts/schemas/*.json; every pack's
    issues: tuple[ContentIssue, ...]             # everything that did not load, sorted


def _children(directory: Path) -> list[Path]:
    return sorted(directory.iterdir(), key=lambda entry: entry.name)


def _also(packs: list[str], pack: str) -> str:
    return ", ".join(other for other in packs if other != pack)


_TOKEN_COLUMNS = ("out.test", "out.fallback", "out.effect_size", "out.ci_method", "out.options",
                  "out.chart", "out.engine", "out.scheme", "out.function")
_NOT_TOKENS = frozenset({"", "*", "none", "tie"})
_APOSTROPHE = "['\u2019]"                                  # U+0027 and U+2019


def _normal(text: str) -> str:
    """NFKC, every `Pd` character made `-`, lowercase, every run of `_`, `-` and whitespace made one space (M5a Revision 21
    addendum A, L016 rule i)."""
    text = "".join("-" if unicodedata.category(c) == "Pd" else c for c in unicodedata.normalize("NFKC", text))
    return re.sub(r"[_\-\s]+", " ", text.lower())


def _forms(text: str) -> tuple[str, str]:
    """The two forms a token is looked for in: (a) every apostrophe deleted, (b) every apostrophe-s at a word end deleted."""
    normal = _normal(text)
    return re.sub(_APOSTROPHE, "", normal), re.sub(rf"{_APOSTROPHE}s(?![^\W_])", "", normal)


def _method_tokens_named(loaded: LoadedCookbook, tables: Mapping[str, DecisionTable]) -> list[ContentIssue]:
    """L016 (i): one issue per (display text, token) where a text names a method token of a table the cookbook's
    `tables.evaluate` steps evaluate. A table the catalogue does not hold is skipped: the compiler reports it."""
    tokens: dict[str, str] = {}                                 # token -> the first table (step order) that holds it
    for step in loaded.spec.steps:
        if step.tool != "tables.evaluate" or not isinstance(step.args.get("table"), str):
            continue
        table = tables.get(step.args["table"].rsplit("/", 1)[-1])
        if table is None or table.path != step.args["table"]:
            continue
        for row in table.rows:
            for column in _TOKEN_COLUMNS:
                cell = row.get(column, "").strip()
                if column == "out.options" and cell.startswith("{") and cell.endswith("}"):
                    values = [value.strip() for value in cell[1:-1].split(",")]
                else:
                    values = [cell]
                for value in values:
                    if value not in _NOT_TOKENS:
                        tokens.setdefault(value, table.key)
    own_key = {f"params.{name}.value_labels.{value}": value
               for name, param in loaded.spec.params.items() for value in (param.value_labels or {})}
    found = []
    for where, text in explain_texts(loaded.spec):
        forms = _forms(text)
        for token, table_key in tokens.items():
            if token == own_key.get(where):
                continue
            pattern = rf"(?<![^\W_]){re.escape(_normal(token))}(?![^\W_])"
            if any(re.search(pattern, form) for form in forms):
                message = f"{where} names the method token {token!r} of {table_key}; a table picks the method, the text does not"
                found.append(new_issue("L016", loaded.path, message))
    return found


def load_catalogue(root: Path) -> Catalogue:
    """Read the whole content tree at `root`. Raises `ContentError` (L005) only for a missing top-level directory."""
    for name in ("cookbooks", "skills", "contracts"):
        if not (root / name).is_dir():
            raise ContentError([new_issue("L005", name, f"{name} is not a directory under the content root {root.as_posix()}")])
    issues: list[ContentIssue] = []
    cookbooks: dict[str, LoadedCookbook] = {}
    for area in _children(root / "cookbooks"):
        if not area.is_dir() or area.name == "goldens":
            continue
        for file in _children(area):
            if file.is_file() and file.name.endswith(".md"):
                try:
                    loaded = load_cookbook(file, root=root)
                except ContentError as error:
                    issues.extend(error.issues)
                else:
                    cookbooks[loaded.spec.id] = loaded

    directories = [entry for entry in _children(root / "skills")
                   if entry.is_dir() and entry.name not in ("_shared", "__pycache__") and not entry.name.startswith(".")]
    loaded_packs: dict[str, LoadedPack] = {}
    pack_tables: dict[str, dict[str, DecisionTable]] = {}      # parsed once, from the bytes the pack digest hashed
    for directory in directories:
        try:
            loaded_packs[directory.name], pack_tables[directory.name] = _load_pack_with_tables(directory, root=root)
        except ContentError as error:
            issues.extend(error.issues)

    out: set[str] = set()
    owners: dict[str, list[str]] = {}                       # table basename -> the pack directories that have one, loaded or not
    for directory in directories:
        if (directory / "tables").is_dir():
            for table in _children(directory / "tables"):
                if table.is_file() and table.name.endswith(".csv") and not table.name.startswith("."):
                    owners.setdefault(table.name, []).append(directory.name)
    for table_name, packs in owners.items():
        for pack in packs if len(packs) > 1 else ():
            message = f"table {table_name} is also in pack {_also(packs, pack)}"
            issues.append(new_issue("L013", f"skills/{pack}/tables/{table_name}", message))
            out.add(pack)
    definers: dict[str, list[str]] = {}                     # check id -> the loaded packs that define it
    for pack_name, pack in loaded_packs.items():
        for check in pack.checks:
            definers.setdefault(check.id, []).append(pack_name)
    for check_id, packs in definers.items():
        for pack in packs if len(packs) > 1 else ():
            message = f"check {check_id} is also defined in pack {_also(packs, pack)}"
            issues.append(new_issue("L014", f"skills/{pack}/checks/checks.yaml", message))
            out.add(pack)
        for pack in packs if check_id in PLATFORM_CHECK_IDS else ():
            message = f"check {check_id} is a platform check (M5a 6.4); a pack cannot define it"
            issues.append(new_issue("L014", f"skills/{pack}/checks/checks.yaml", message))
            out.add(pack)

    kept: dict[str, LoadedPack] = {}
    tables: dict[str, DecisionTable] = {}
    for pack_name, pack in loaded_packs.items():
        if pack_name in out:
            continue
        kept[pack_name] = pack
        tables.update(pack_tables[pack_name])
    for cookbook_id, loaded in list(cookbooks.items()):
        if found := _method_tokens_named(loaded, tables):
            issues.extend(found)
            del cookbooks[cookbook_id]
    json_files = [entry.name for entry in _children(root / "contracts") if entry.is_file() and entry.name.endswith(".json")]
    if (root / "contracts" / "schemas").is_dir():       # the repo keeps its pydantic-generated schemas here (ADR-0007)
        json_files += [e.name for e in _children(root / "contracts" / "schemas") if e.is_file() and e.name.endswith(".json")]
    stems = {name[: -len(".json")] for name in json_files}
    from_contracts = {stem for stem in stems if re.fullmatch(SCHEMA_ID, stem)}
    schema_ids = from_contracts | {schema for pack in kept.values() for schema in pack.schema_ids}
    return Catalogue(
        cookbooks=cookbooks, packs=kept, tables=tables,
        checks={check.id: check for pack in kept.values() for check in pack.checks} | _PLATFORM_CHECKS,
        schema_ids=frozenset(schema_ids), issues=ContentError(issues).issues if issues else (),
    )
