"""The experiment record (docs/contracts/M8.md section 6.1; W0m-a).

Contract: the artifact kind `result.json` with contract `experiment_record.v1` (M8-D30). It holds aggregates and digests
only, never a row. The bounds are the contract's: at most 100 params and 100 metrics, at most 20 fold-metric keys of at
most 50 values, at least one data digest, a param string of at most 250 characters, metric keys matching
`^[a-z][a-z0-9_.]{0,63}$`. `model` and `split_spec` name artifacts by alias. Each model has
`contracts/schemas/<name>.v1.json` and a golden (ADR-0007).

Pure: no I/O."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ds_agents.plan.ir import ALIAS, FiniteFloat, Frozen, NameStr, NonNegInt, Sha256Str

__all__ = ["DataDigest", "ExperimentRecord", "MetricKey", "ParamValue"]

MetricKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{0,63}$")]
ParamValue = (
    Annotated[str, Field(max_length=250)]
    | Annotated[int, Field(strict=True, ge=-(2**53 - 1), le=2**53 - 1)]
    | Annotated[float, Field(strict=True, allow_inf_nan=False)]   # strict: a numeric string is never coerced
    | bool
)


class DataDigest(Frozen):
    name: NameStr
    role: Literal["train", "validation", "test", "holdout", "input"]
    sha256: Sha256Str
    rows: NonNegInt | None = None
    cols: NonNegInt | None = None


class ExperimentRecord(Frozen):              # artifact kind result.json, contract experiment_record.v1 (M8-D30)
    schema_v: Literal[1] = 1
    task: Literal["classification", "regression", "forecast", "other"]
    params: Annotated[dict[MetricKey, ParamValue], Field(max_length=100)]
    metrics: Annotated[dict[MetricKey, FiniteFloat], Field(max_length=100)]
    fold_metrics: Annotated[dict[MetricKey, Annotated[tuple[FiniteFloat, ...], Field(max_length=50)]],
                            Field(max_length=20)] = {}   # per CV fold or backtest origin
    data: Annotated[tuple[DataDigest, ...], Field(min_length=1)]
    model: Annotated[str, Field(pattern=ALIAS)] | None = None       # the model artifact's alias
    split_spec: Annotated[str, Field(pattern=ALIAS)] | None = None
    seed: NonNegInt | None = None
