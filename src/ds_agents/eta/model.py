"""The ETA's key, priors and posterior (docs/contracts/M8.md sections 2.1 and 2.2; pure, stdlib).

Contract:
- A key is `<cookbook>.<step>|<agent or ->|<profile>/<tier>|<bucket>` (`adhoc.<kind>` without an origin), at most 300
  characters (`EtaKeyError` otherwise); its family is the cookbook id or `adhoc`.
- The size bucket is `min(12, max(0, (bytes >> 20).bit_length() - 1))`, or "?" for 0 bytes or an acquisition step (M8-D4).
- A prior is `Step.eta_prior`, then an adapter (named, not built), then `DEFAULT_PRIORS`; a gate has none (M8-D7).
- `nig_prior`, `nig_update` and `nig_batch` are the Normal-inverse-gamma posterior of ln(seconds) and never round; `predictive`
  is its Student-t with the LLM floor on a prior basis only (M8-D9) and rounds every float it returns (`round_computed`)."""
from __future__ import annotations

import math
from collections.abc import Sequence

from ds_agents.engine.schedule import _dependencies
from ds_agents.eta.models import Bucket, Nig, Prediction, PriorSource
from ds_agents.eta.tdist import t_ppf
from ds_agents.plan.canonical import round_computed
from ds_agents.plan.ir import EtaPrior, PlanRevision, Step, StepKind, Tier

ACQUISITION_TOOLS = frozenset({"data.fetch_url", "data.api_pull", "data.sql_read"})
HISTORY_N = 3                       # a key with fewer observations is on a prior basis
P50_MIN_S = 1.0
SIGMA0_MIN = 0.25
Z80 = 0.8416212335729143            # plan/compiler.py:118, the same constant
KAPPA0, ALPHA0 = 2.0, 2.0           # TRD.md:1218
DEFAULT_PRIORS: dict[StepKind, EtaPrior] = {
    "agent_task": EtaPrior(p50_s=120, p80_s=300), "tool": EtaPrior(p50_s=10, p80_s=30),
    "knowledge": EtaPrior(p50_s=60, p80_s=180), "map": EtaPrior(p50_s=300, p80_s=900),
    "reduce": EtaPrior(p50_s=60, p80_s=180), "free": EtaPrior(p50_s=120, p80_s=300)}   # "gate" has none


class EtaKeyError(ValueError):
    """A key of more than 300 characters (section 2.1), or a key without its `|` separators."""


def size_bucket(run_input_bytes: int, *, acquisition: bool) -> Bucket:
    """M8-D4: "?" when the byte count is 0 or the step acquires data, else ADR-0008 section 2's log2 bucket in MiB."""
    if run_input_bytes < 0:
        raise ValueError(f"run_input_bytes must not be negative, got {run_input_bytes}")
    if run_input_bytes == 0 or acquisition:
        return "?"
    return str(min(12, max(0, (run_input_bytes >> 20).bit_length() - 1)))


def acquisition(plan: PlanRevision, step_id: str) -> bool:
    """The step or a transitive ancestor holds a grant named in ACQUISITION_TOOLS or an egress grant (args carry
    "allow_hosts"). Only `Step.tools` are grants; an ancestor outside the plan is ignored."""
    by_id = {s.id: s for s in plan.steps}
    if step_id not in by_id:
        raise ValueError(f"step {step_id!r} is not in the plan")
    seen: set[str] = set()
    todo = [step_id]
    while todo:
        sid = todo.pop()
        if sid in seen or sid not in by_id:
            continue
        seen.add(sid)
        step = by_id[sid]
        if any(g.name in ACQUISITION_TOOLS or "allow_hosts" in g.args for g in step.tools):
            return True
        todo.extend(_dependencies(step))
    return False


def eta_key(step: Step, *, profile: str, tier: Tier, bucket: Bucket) -> str:
    """`<cookbook>.<step>|<agent or ->|<profile>/<tier>|<bucket>`; no origin: `adhoc.<kind>|...`."""
    head = f"{step.origin.cookbook}.{step.origin.step}" if step.origin is not None else f"adhoc.{step.kind}"
    key = f"{head}|{step.agent or '-'}|{profile}/{tier}|{bucket}"
    if len(key) > 300:
        raise EtaKeyError(f"the ETA key of step {step.id} is {len(key)} characters; at most 300")
    return key


def key_family(key: str) -> str:
    """The cookbook id of a key, or "adhoc"."""
    if "|" not in key:
        raise EtaKeyError("an ETA key has `|` separators")
    head = key.split("|", 1)[0]
    return "adhoc" if head.startswith("adhoc.") else head.rsplit(".", 1)[0]


def prior_for(step: Step, *, adapter: EtaPrior | None) -> tuple[EtaPrior, PriorSource]:
    """M8-D7's precedence: the step's own prior, an adapter's (knowledge: noetrix_stats, researcher: argus), the default."""
    if step.kind == "gate":
        raise ValueError("a gate step has no ETA prior")
    if step.eta_prior is not None:
        return step.eta_prior, "cookbook"
    if adapter is not None:
        if step.kind == "knowledge":
            return adapter, "noetrix_stats"
        if step.agent == "researcher":
            return adapter, "argus"
        raise ValueError(f"an adapter prior applies to knowledge and researcher steps, not to step {step.id}")
    return DEFAULT_PRIORS[step.kind], "default"


def nig_prior(prior: EtaPrior) -> Nig:
    p50 = max(prior.p50_s, P50_MIN_S)
    p80 = max(prior.p80_s, p50)
    sigma0 = max((math.log(p80) - math.log(p50)) / Z80, SIGMA0_MIN)
    return Nig(n=0, mu=math.log(p50), kappa=KAPPA0, alpha=ALPHA0, beta=sigma0**2)


def nig_update(post: Nig, x: float) -> Nig:
    """One observation x = ln(max(work_s, P50_MIN_S)); the caller rounds what it stores."""
    kappa = post.kappa + 1
    return Nig(n=post.n + 1, mu=(post.kappa * post.mu + x) / kappa, kappa=kappa, alpha=post.alpha + 0.5,
               beta=post.beta + post.kappa * (x - post.mu) ** 2 / (2 * kappa))


def nig_batch(prior: Nig, xs: Sequence[float]) -> Nig:
    """TRD.md:1219-1223 on top of any posterior; equals repeated `nig_update`."""
    n = len(xs)
    if n == 0:
        return prior
    xbar = math.fsum(xs) / n
    kappa = prior.kappa + n
    beta = prior.beta + 0.5 * math.fsum((x - xbar) ** 2 for x in xs) + prior.kappa * n * (xbar - prior.mu) ** 2 / (2 * kappa)
    return Nig(n=prior.n + n, mu=(prior.kappa * prior.mu + n * xbar) / kappa, kappa=kappa, alpha=prior.alpha + n / 2, beta=beta)


def predictive(post: Nig, *, key: str, c: float, prior_source: PriorSource, llm_floor_s: float | None) -> Prediction:
    """The Student-t predictive of ln(seconds). `llm_floor_s` is the caller's candidate floor (an agent_task with a token budget
    and a known tokens/s, else None): it raises p50 on a prior basis only and is stored as None on a history basis (M8-D9)."""
    if not c > 0:
        raise ValueError(f"c must be positive, got {c}")
    df = 2 * post.alpha
    scale = c * math.sqrt(post.beta * (post.kappa + 1) / (post.alpha * post.kappa))
    basis = "history" if post.n >= HISTORY_N else "prior"
    mu = post.mu
    floor = llm_floor_s if basis == "prior" else None
    if floor is not None and floor > math.exp(mu):
        mu = math.log(floor)
    return Prediction(
        key=key, family=key_family(key), basis=basis, n=post.n, mu=round_computed(mu), scale=round_computed(scale),
        df=round_computed(df), c=round_computed(c), p50_s=round_computed(math.exp(mu)),
        p80_s=round_computed(math.exp(mu + t_ppf(0.8, df) * scale)), prior_source=prior_source,
        llm_floor_s=None if floor is None else round_computed(floor))
