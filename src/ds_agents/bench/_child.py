"""The bench's child process (docs/contracts/M5b.md 8.3 (a); Revision 11 A6: the `.[dev,checks]` Python with `-I`, `PATH`,
`SYSTEMROOT` and `TEMP`/`TMP` only). Never imports `ds_agents` (importing `ds_agents.config` loads `.env`).

Usage, from `ds_agents.bench.traps` only:
- `python -I _child.py checks <checkout> <payload.json> <out_dir> <inputs.json>`: `dsa_kernel.checks.run_payload` over the
  payload (M5b section 3's shape) with the staged inputs `{name: path}`, then prints its one `DSA_CHECKS ` line; `checks.json`
  is written into `out_dir`. The wall limit is the kernel's SIGALRM timer where the platform has one; elsewhere (Windows) the
  parent's subprocess timeout is the bound (`traps.CHECK_WALL_S` per entry plus 30 s, as the kernel round's `timeout_s`).
- `python -I _child.py profile <checkout> <data.csv> <out.json> <args.json>`: `dsa_kernel.profile.profile` with
  `sample_rows=200`, `image_digest` zeros and `pii.scan` returning no hit (presidio's model is in the ds-py image only); used
  for the default twin of rows 5 and 7, whose table choice reads no PII field.
`dsa_kernel` is imported from `<checkout>/images/ds-py`, the source the image ships.
"""
import contextlib
import json
import signal
import sys
from pathlib import Path

SAMPLE_ROWS = 200
IMAGE = "sha256:" + "0" * 64


def main(argv: list[str]) -> int:
    mode, checkout = argv[1], Path(argv[2])
    sys.path.insert(0, str(checkout / "images" / "ds-py"))
    if mode == "checks":
        from dsa_kernel import checks

        def limit(seconds: float):
            return checks.wall_limit(seconds) if hasattr(signal, "SIGALRM") else contextlib.nullcontext()

        inputs = {k: Path(v) for k, v in json.loads(Path(argv[5]).read_text(encoding="utf-8")).items()}
        print(checks.run_payload(Path(argv[3]).read_bytes(), Path(argv[4]), inputs=inputs, limit=limit))
        return 0
    if mode == "profile":
        from dsa_kernel import pii, profile

        pii.scan = lambda frame, rows: []
        args = json.loads(Path(argv[5]).read_text(encoding="utf-8"))
        profile.profile(Path(argv[3]), out=Path(argv[4]), sample_rows=SAMPLE_ROWS,
                        args={"dataset": "dataset", "image_digest": IMAGE, **args})
        return 0
    print(f"unknown mode {mode!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
