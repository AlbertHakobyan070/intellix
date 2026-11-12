"""Bake-off runner isolation (review M0 #6, #26): static checks; the container behaviour was proven live."""
from pathlib import Path

import yaml

SVC = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "prototypes" / "bakeoff" / "compose.bakeoff.yaml").read_text("utf-8")
)["services"]["bakeoff-runner"]
VOLS = SVC["volumes"]


def test_image_pinned_by_digest():
    assert SVC["image"] == "python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159"


def test_repo_root_and_dotfiles_are_never_mounted():
    srcs = [v.split(":")[0].rstrip("/") for v in VOLS]
    assert not {".", "..", "./.env", "./.git", "./.claude"} & set(srcs)
    assert all(s.startswith("./") for s in srcs)


def test_only_results_is_writable():
    rw = [v for v in VOLS if not v.endswith(":ro")]
    assert rw == ["./var/bakeoff-results:/work/prototypes/bakeoff/results"]
    # outside pytest testpaths: a container-written conftest.py/test_*.py must never be collected on the host
    assert not rw[0].startswith(("./tests", "./prototypes"))


def test_hardened_and_locked_install():
    assert SVC["read_only"] is True and SVC["cap_drop"] == ["ALL"]
    script = "\n".join(SVC["entrypoint"])
    assert "uv export --frozen" in script and "uv==" in script and "pip install --quiet uv\n" not in script
    assert set(SVC["environment"]) >= {"DSA_BAKEOFF_DB_URL"} and "DSA_PG_ADMIN_PASSWORD" not in SVC["environment"]
