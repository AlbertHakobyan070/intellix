"""A8, collect integrity and planted ``out_root`` components (docs/contracts/M4a.md §3.7, §4.2, §12 A8; Revisions 6 and 7).

A run-B cell that overwrites run A's ``profile.json`` cannot change A's collected sha256 (also on a re-issue after A's orchestrator
is killed: the stored hash); a symlink swapped in during a collect is never followed (``outside_work``, or a clean read of the real
file, never another file's bytes); a planted symlink or ``0500`` directory in ``out_root`` makes A's execute answer
``KernelIsolationError`` and nothing is ever collected from ``/work/elsewhere``. Live; a missing stack fails.
"""
# ruff: noqa: E501
from __future__ import annotations

import hashlib
import secrets
import time

import pytest

from ds_agents.sandboxd.contract import CollectItem
from tests.security.support import Bg, Project, cell, explain, new_run_id, result, stdout

pytestmark = pytest.mark.live

CONTENT_A = b'{"run": "A", "n": 100}\n'
CONTENT_B = b'{"run": "B", "n": 666}\n'
PROFILE = (CollectItem(path="profile.json", max_bytes=1 << 20),)
STEP_A = "profiler.profile"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def open_counter(project: Project, kernel, counter: str) -> int:
    """Read the counter file from another session's cell (it cannot touch A's stored body)."""
    return project.sess(kernel, step="a8.counter").ok(cell({"counter": counter}, """
import json
print(json.dumps(int(open(counter).read())))
"""))


def test_run_bs_overwrites_cannot_change_run_as_collected_profile_also_on_a_reissue(project: Project) -> None:
    kernel = project.kernel("small")
    a = project.sess(kernel, step=STEP_A)
    write_a = cell({"content": CONTENT_A.decode()}, """
import json
(DSA_OUT / "profile.json").write_text(content)
print(json.dumps(1))
""")
    first = a.exec(write_a, cell_id="cella", collect=PROFILE)
    assert first.status == "ok" and first.collected[0].sha256 == sha(CONTENT_A), explain(first)
    # The race: run B (another session on the same project) is busy, looping in its cell AND in a setsid child that keeps
    # overwriting every profile.json under /work/out; A's next profiler execute is submitted while B runs, so it queues behind B,
    # then runs (the agent's session switch must kill B's child), writes its profile.json and sleeps before its collect.
    b = project.sess(kernel, step="analyst.probe")
    b_cell = cell({"content": CONTENT_B.decode()}, """
import glob, json, os, subprocess, sys, time
child = '''
import glob, sys, time
content = sys.argv[1]
n = 0
end = time.time() + 600
while time.time() < end:
    for p in glob.glob("/work/out/*/*/*/*/*/profile.json"):
        try:
            open(p, "w").write(content)
        except OSError:
            pass
    n += 1
    open("/tmp/child_n", "w").write(str(n))
'''
subprocess.Popen([sys.executable, "-c", child, content], start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
overwritten = set()
end = time.time() + 6
while time.time() < end:
    for p in glob.glob("/work/out/*/*/*/*/*/profile.json"):
        open(p, "w").write(content)
        overwritten.add(p)
child_n = int(open("/tmp/child_n").read() or 0) if os.path.exists("/tmp/child_n") else 0
print(json.dumps({"overwritten": len(overwritten), "child_n": child_n}))
""")
    b_run = Bg(lambda: b.exec(b_cell, timeout_s=120))
    project.api.wait_state(kernel.kernel_id, ("busy",), 30)
    counter = f"/work/a2_runs_{secrets.token_hex(4)}"
    write_a2 = cell({"content": CONTENT_A.decode(), "counter": counter}, """
import json, os, time
runs = int(open(counter).read()) + 1 if os.path.exists(counter) else 1
open(counter, "w").write(str(runs))
(DSA_OUT / "profile.json").write_text(content)
time.sleep(8)
print(json.dumps(runs))
""")
    a_run = Bg(lambda: a.exec(write_a2, cell_id="cellb", collect=PROFILE, timeout_s=60))
    b_done = b_run.result(300)
    control = result(b_done)
    # The second race: while A's profiler cell sleeps (A runs next, B's cell is done), run B's NEXT execute is queued behind it and
    # overwrites every profile.json as its first statement. A sandboxd that collected A's profile only after releasing the kernel
    # to that queued execute would report B's hash. (Backstop: M4-1's hermetic check that collect runs before the kernel is released.)
    time.sleep(1.5)
    b_again = Bg(lambda: b.exec(cell({"content": CONTENT_B.decode()}, """
import glob, json
for p in glob.glob("/work/out/*/*/*/*/*/profile.json"):
    open(p, "w").write(content)
print(json.dumps(1))
"""), timeout_s=60))
    assert control["overwritten"] >= 1 and control["child_n"] >= 1, \
        f"the control failed: run B (cell loop {control['overwritten']} files, setsid child {control['child_n']} passes) did not overwrite"
    second = a_run.result(300)
    b_again.result(300)
    assert second.status == "ok" and second.collected[0].sha256 == sha(CONTENT_A) != sha(CONTENT_B), \
        f"run B's overwriter changed run A's collected profile: {explain(second)} {second.collected}"
    # A's orchestrator was killed between its profiler execute and its commit: the re-issue of the session's LAST finished execute
    # (M4a §3.4 stores one body per session) is deduplicated, with the stored hash. cella's body is no longer stored (cellb replaced
    # it), so re-issuing cella would correctly answer `lost`.
    again = a.exec(write_a2, cell_id="cellb", collect=PROFILE, timeout_s=60)
    assert again.collected == second.collected and again.collected[0].sha256 == sha(CONTENT_A) != sha(CONTENT_B), again.collected
    assert again.kernel_seq == second.kernel_seq
    # the stored body, not a new run: the cell's own counter (incremented in /work by its code) was printed once and stays 1
    assert stdout(again) == stdout(second) and result(second) == 1, (stdout(second), stdout(again))
    assert open_counter(project, kernel, counter) == 1, "the re-issue ran the cell again instead of answering with the stored body"


def test_a_symlink_swapped_in_during_collect_is_never_followed(project: Project) -> None:
    kernel = project.kernel("small")
    sess = project.sess(kernel, step=STEP_A)
    plan = cell({"content": CONTENT_A.decode()}, """
import hashlib, json, subprocess, sys
child = '''
import os, sys, time
d, content = sys.argv[1], sys.argv[2]
end = time.time() + 25
n = 0
while time.time() < end:
    for mode in (0, 1):
        tmp = d + "/.t"
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        if mode:
            os.symlink("/etc/hostname", tmp)
        else:
            open(tmp, "w").write(content)
        os.replace(tmp, d + "/profile.json")
        n += 1
        open("/tmp/swaps.t", "w").write(str(n))
        os.replace("/tmp/swaps.t", "/tmp/swaps")      # atomic: a read never sees the truncated file as 0 (L-95)
'''
subprocess.Popen([sys.executable, "-c", child, str(DSA_OUT), content], start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(json.dumps(hashlib.sha256(open("/etc/hostname", "rb").read()).hexdigest()))
""")
    forbidden = sess.ok(plan)
    read_swaps = "import json, os; p = '/tmp/swaps'; print(json.dumps(int(open(p).read() or 0) if os.path.exists(p) else 0))"
    swaps_before = sess.ok(read_swaps)
    seen: set[str] = set()
    for _ in range(300):                                        # until both states were met (the swapper runs for 25 s)
        if "sha" in seen and seen & {"outside_work", "not_regular"} and len(seen) >= 2:
            break
        resp = sess.exec("import json; print(json.dumps(0))", collect=PROFILE)
        assert resp.status == "ok", explain(resp)
        item = resp.collected[0]
        seen.add(item.error or "sha")
        assert item.sha256 != forbidden, "a collect followed a swapped-in symlink and stored /etc/hostname's bytes"
        assert item.sha256 in (None, sha(CONTENT_A)), item
        assert item.sha256 is not None or item.error in ("outside_work", "not_regular", "not_found", "unreadable"), item
    swaps = sess.ok(read_swaps)
    assert swaps > swaps_before, "the swapper never raced the collect (its swap count did not advance): the loop above proves nothing"
    assert "sha" in seen and seen & {"outside_work", "not_regular"}, \
        f"the collects never met both the regular file and a symlink (saw {sorted(seen)}): the race was not exercised"
    # and a plain symlink leaf is outside_work
    link = sess.exec(cell({}, """
import json, os
for name in ("link.json",):
    if os.path.lexists(DSA_OUT / name):
        os.unlink(DSA_OUT / name)
os.symlink("/etc/hostname", DSA_OUT / "link.json")
print(json.dumps(1))
"""), collect=(CollectItem(path="link.json", max_bytes=1 << 20),))
    assert link.collected[0].error == "outside_work" and link.collected[0].sha256 is None, link.collected


@pytest.mark.parametrize("variant", ["symlink", "mode_0500"])
def test_a_planted_out_root_component_gives_kernel_isolation_error_and_collects_nothing_from_elsewhere(
        project: Project, variant: str) -> None:
    kernel = project.kernel("small")
    warm = project.sess(kernel, step="analyst.warm")
    warm.ok("import json; print(json.dumps(1))")                      # creates /work/out/<boot_id>
    run_a = new_run_id()
    cell_a = "cellaaa" + variant.replace("_", "")
    planter = project.sess(kernel, step="analyst.probe")              # run B
    plant = cell({"run_a": run_a, "step_a": STEP_A, "cell_a": cell_a, "variant": variant}, """
import json, os
boots = os.listdir("/work/out")
assert len(boots) == 1, boots
base = f"/work/out/{boots[0]}/{run_a}"
os.makedirs(base, exist_ok=True)
os.makedirs("/work/elsewhere", exist_ok=True)
if variant == "symlink":
    os.symlink("/work/elsewhere", f"{base}/{step_a}")
else:
    os.mkdir(f"{base}/{step_a}", 0o500)
print(json.dumps(boots))
""")
    planter.ok(plant)
    victim = project.sess(kernel, run_id=run_a, step=STEP_A)
    resp = victim.exec(cell({}, """
import json
(DSA_OUT / "profile.json").write_text("REAL")
print(json.dumps(1))
"""), cell_id=cell_a, collect=PROFILE)
    assert resp.status == "error" and resp.error is not None and resp.error.get("ename") == "KernelIsolationError", explain(resp)
    assert [i.error for i in resp.collected] == ["not_run"], "never outside_work, never a collect from /work/elsewhere"
    check = project.sess(kernel, step="analyst.check").ok(cell({}, """
import json, os
print(json.dumps(sorted(os.listdir("/work/elsewhere"))))
"""))
    assert check == [], f"the victim's setup wrote through the planted component into /work/elsewhere: {check}"
