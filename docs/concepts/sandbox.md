# The sandbox

Every line of analysis code that a model writes runs in a Jupyter kernel inside a locked-down container. The kernel
cannot reach the network, cannot see secrets, and cannot ask for Docker options. One service, `sandboxd`, is the only
process in the stack that talks to Docker.

## sandboxd: the only Docker client

`sandboxd` (`src/ds_agents/sandboxd/`) is a small aiohttp service on the internal network. It is the only container that
mounts the Docker socket (`compose.yaml`), and it has no published port. The orchestrator calls it with a bearer
token; callers name a **profile** (`small`, `medium`, ...), never flags, mounts or images
([TRD § Sandbox](../TRD.md#sandbox)).

It creates one long-lived kernel per project from a digest-pinned image, admits work against a memory budget
(`src/ds_agents/sandboxd/admission.py`) and reaps idle kernels (`reaper.py`).

## What a kernel container gets

From the container spec in `src/ds_agents/sandboxd/docker_ops.py`:

| Control | Setting |
|---|---|
| Network | a per-project bridge network created with `Internal: true`; no route out |
| User | non-root (`10001:10001`) |
| Root filesystem | read-only; `/tmp` is a size-limited `noexec` tmpfs |
| Capabilities | all dropped, `no-new-privileges`, a pinned seccomp profile (its golden is in `contracts/`) |
| Limits | memory (swap equal to memory), CPU and a PID limit |
| Data | the project's inputs mounted read-only; a writable `/work` for the project only |
| Determinism | `PYTHONHASHSEED=0`; each step attempt runs with the step's seed |

Kernels are caches. State that matters leaves the kernel as an **artifact** identified by its sha256, so a kernel can
be killed and rebuilt (after a crash, a sleep or an OOM) without losing work.

## Every cell is recorded

A kernel agent (`src/ds_agents/kernel_agent/`) wraps `jupyter_client` inside the container. Each executed cell and its
outputs are appended to a notebook for that run and step, with the step id, attempt, seed, image digest and duration
in the cell metadata. A number in a deliverable can therefore point to the cell that computed it.

## Network egress

Kernels have no network egress. The design allows a step to request temporary egress to allow-listed hosts through a
Squid proxy, approved at a gate. In this release that proxy is cut: the `egress` service sits behind a Compose profile
and is not started, so every egress grant answers `egress_unavailable`. New Python packages arrive only through a
rebuilt, re-pinned image (`dsa images build`), never by `pip install` inside a kernel.

## The host gate

On Docker Desktop, a container escape fix depends on both the Docker Desktop version and the WSL version. `sandboxd`
refuses to start unless both are at or above the minimums set in `compose.yaml` (`DSA_DOCKER_DESKTOP_MIN`,
`DSA_WSL_MIN`) and the running WSL version is acknowledged in `DSA_WSL_VERIFIED`. A scheduled host task
(`dsa host snapshot --install`) records the installed WSL and kernel versions, and `sandboxd` admits a new kernel only
while that snapshot is fresh and agrees with the running VM. The reasoning is in
[M4a contracts, M4a-D14](../contracts/M4a.md).

## Images

Only the `ds-py` image is built in this release: Python with pandas, SciPy, statsmodels, scikit-learn, matplotlib,
DuckDB for SQL and presidio for PII masking, locked in `images/ds-py/requirements.lock`
(`images/ds-py/`). The `ds-py-ml`, `ds-r` and GPU images are designed but deferred
([ADR-0019](../adr/0019-checkpoint-c1-portfolio-pause.md)). Built images are recorded with their digests in a pin
file, and a plan revision pins the image digest it ran on.

Next: [knowledge and evidence](knowledge.md).
