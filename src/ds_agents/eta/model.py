"""The ETA's key, priors and posterior (docs/contracts/M8.md sections 2.1 and 2.2; stub, W0m-a).

Contract: the constants and the signatures below are frozen by W0m-a; M8-1 fills the bodies (pure, stdlib). Until then each
function raises `NotImplementedError`. A key is at most 300 characters; a longer one raises `EtaKeyError`."""
from __future__ import annotations

from collections.abc import Sequence
from typing import NoReturn

from ds_agents.eta.models import Bucket, Nig, Prediction, PriorSource
from ds_agents.plan.ir import EtaPrior, PlanRevision, Step, StepKind, Tier

ACQUISITION_TOOLS = frozenset({"data.fetch_url", "data.api_pull", "data.sql_read"})
P50_MIN_S = 1.0
SIGMA0_MIN = 0.25
Z80 = 0.8416212335729143            # plan/compiler.py:118, the same constant
KAPPA0, ALPHA0 = 2.0, 2.0           # TRD.md:1218
DEFAULT_PRIORS: dict[StepKind, EtaPrior] = {
    "agent_task": EtaPrior(p50_s=120, p80_s=300), "tool": EtaPrior(p50_s=10, p80_s=30),
    "knowledge": EtaPrior(p50_s=60, p80_s=180), "map": EtaPrior(p50_s=300, p80_s=900),
    "reduce": EtaPrior(p50_s=60, p80_s=180), "free": EtaPrior(p50_s=120, p80_s=300)}   # "gate" has none


class EtaKeyError(ValueError):
    """A key of more than 300 characters (section 2.1)."""


def _stub(section: str) -> NoReturn:
    raise NotImplementedError(f"M8-1: docs/contracts/M8.md {section}")


def size_bucket(run_input_bytes: int, *, acquisition: bool) -> Bucket:
    """M8-D4: "?" when the byte count is 0 or the step acquires data. M8-1 fills it."""
    _stub("§2.1")


def acquisition(plan: PlanRevision, step_id: str) -> bool:
    """The step or an ancestor holds an acquisition grant or an egress grant. M8-1 fills it."""
    _stub("§2.1")


def eta_key(step: Step, *, profile: str, tier: Tier, bucket: Bucket) -> str:
    """`<cookbook>.<step>|<agent or ->|<profile>/<tier>|<bucket>`. M8-1 fills it."""
    _stub("§2.1")


def key_family(key: str) -> str:
    """The cookbook id, or "adhoc". M8-1 fills it."""
    _stub("§2.1")


def prior_for(step: Step, *, adapter: EtaPrior | None) -> tuple[EtaPrior, PriorSource]:
    """M8-D7's precedence. M8-1 fills it."""
    _stub("§2.2")


def nig_prior(prior: EtaPrior) -> Nig:
    """The Normal-inverse-gamma prior of an EtaPrior. M8-1 fills it."""
    _stub("§2.2")


def nig_update(post: Nig, x: float) -> Nig:
    """One observation x = ln(max(work_s, P50_MIN_S)). M8-1 fills it."""
    _stub("§2.2")


def nig_batch(prior: Nig, xs: Sequence[float]) -> Nig:
    """TRD.md:1219-1223; equals repeated `nig_update`. M8-1 fills it."""
    _stub("§2.2")


def predictive(post: Nig, *, key: str, c: float, prior_source: PriorSource, llm_floor_s: float | None) -> Prediction:
    """The Student-t predictive with the LLM floor (M8-D9). M8-1 fills it."""
    _stub("§2.2")
