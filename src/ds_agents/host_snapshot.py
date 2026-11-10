"""The host snapshot writer (docs/contracts/M4a.md §8; ADR-0008 §1.3 f and its 2026-11-09 amendment A4).

Contract:
- Standard library only (a test enforces it), so the installed copy needs no package and no checkout. ``dsa host snapshot
  --install`` copies this file to ``runtime/host/bin/host_snapshot.py``; the scheduled task runs the copy with the base
  interpreter in isolated mode (``pythonw.exe -I -S <copy> --drives A: C: G:``).
- The copy writes ``host_snapshot.json`` in ``runtime/host``, the parent of its ``bin`` folder, through a temporary file and
  ``os.replace``, then appends the same record to ``log/<UTC date>.jsonl`` and deletes log files older than 30 days. A copy
  that does not sit in a folder named ``bin`` refuses to write (exit 2), so it never writes beside the repository.
- Every source runs in its own daemon thread with a deadline. A source that raises or misses its deadline is named in
  ``errors`` and its fields are null; the snapshot is still written. The commit counters and ``vmmemWSL`` are read last, right
  after one another, just before ``taken_at`` and the write. A watchdog thread ends the process with ``os._exit`` after 30 s.
- ``wsl --version`` is not run (Revision 15: it missed the deadline on a loaded PC). ``wsl_version`` is the ProductVersion of
  ``wsl.exe`` in the ``WSL`` folder of ``%ProgramFiles%`` (``version.dll`` through ``ctypes``); ``wsl_kernel_version`` is the
  first word of the NUL-terminated string that the x86 boot header of ``WSL/tools/kernel`` there points to (magic ``HdrS``
  at 0x202, the u16 at 0x20E plus 0x200 is the string's offset). A missing file, no version resource, a bad magic or no NUL
  within 256 bytes leaves both null with ``wsl`` in ``errors``. ``parse_wsl_version`` (``wsl --version``'s text) stays for
  ``dsa doctor``.
- The record is ``contracts/schemas/host_snapshot.v1.json`` (``HostSnapshot``, ``schema_v`` 1).
"""
from __future__ import annotations

import argparse
import configparser
import csv
import ctypes
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

__all__ = ["SOURCE_DEADLINE_S", "WATCHDOG_EXIT", "WATCHDOG_S", "main", "parse_wsl_version", "start_watchdog"]

SCHEMA_V = 1
SOURCE_DEADLINE_S = 12.0        # per phase (two run in turn, so 2 x 12 s + the write stay inside WATCHDOG_S); commands have 10 s
WATCHDOG_S = 30.0
WATCHDOG_EXIT = 3
CMD_TIMEOUT_S = 10
LOG_KEEP_DAYS = 30
_NULL = {"cpu_model": None, "logical_processors": None, "ram_total_bytes": None, "ram_available_bytes": None,
         "commit_limit_bytes": None, "commit_used_bytes": None, "kernel_paged_bytes": None, "handles": None,
         "vm_private_bytes": None, "wslconfig": None, "gpus": None, "wsl_version": None, "wsl_kernel_version": None}
Source = Callable[[], dict]


def _run_cmd(argv: list[str], timeout: int = CMD_TIMEOUT_S) -> bytes:
    """``argv``'s stdout as bytes; raises on a non-zero exit or after ``timeout`` s. No console window, no stdin (pythonw)."""
    flags = 0x08000000 if sys.platform == "win32" else 0        # CREATE_NO_WINDOW
    done = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=flags)
    if done.returncode != 0:
        raise RuntimeError(f"{argv[0]} exited {done.returncode}")
    return done.stdout


def _decode(data: bytes) -> str:
    return data.decode("utf-16-le" if b"\x00" in data else "utf-8", errors="replace").lstrip("﻿")


def parse_wsl_version(data: bytes) -> tuple[str, str]:
    """(``WSL version``, ``Kernel version``) values of ``wsl --version``'s output; ValueError unless both lines are there."""
    text = _decode(data)
    wsl = re.search(r"^[ \t]*WSL version:[ \t]*(\S+)", text, re.MULTILINE | re.IGNORECASE)
    kernel = re.search(r"^[ \t]*Kernel version:[ \t]*(\S+)", text, re.MULTILINE | re.IGNORECASE)
    if wsl is None or kernel is None:
        raise ValueError("wsl --version: the WSL version or Kernel version line is missing")
    return wsl.group(1), kernel.group(1)


# --- the sources ---------------------------------------------------------------------------------------------------------------

def _cpu() -> dict:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        name = winreg.QueryValueEx(key, "ProcessorNameString")[0]
    count = os.cpu_count()
    if not isinstance(name, str) or count is None:
        raise ValueError("cpu model or count unavailable")
    return {"cpu_model": name.strip(), "logical_processors": count}


def _disk(name: str) -> dict:
    usage = shutil.disk_usage(name + "\\")
    return {"disks": [{"name": name, "total_bytes": usage.total, "free_bytes": usage.free}]}


def _wslconfig() -> dict:
    keys: dict[str, str | None] = {"memory": None, "swap": None, "processors": None}
    path = Path(os.environ["USERPROFILE"]) / ".wslconfig"
    if path.is_file():
        parser = configparser.ConfigParser(interpolation=None, strict=False, inline_comment_prefixes=("#", ";"))
        parser.read_string(path.read_text(encoding="utf-8-sig"))
        section = next((s for s in parser.sections() if s.lower() == "wsl2"), None)
        if section is not None:
            for key in keys:
                keys[key] = parser[section].get(key)
    return {"wslconfig": keys}


def _gpus() -> dict:
    out = _run_cmd(["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,compute_cap,driver_version",
                    "--format=csv,noheader,nounits"])
    rows = [r for r in csv.reader(io.StringIO(_decode(out)), skipinitialspace=True) if r]
    if not rows:
        raise ValueError("nvidia-smi listed no GPU")
    return {"gpus": [{"index": int(i), "name": name, "vram_total_bytes": int(total) * 2**20, "vram_used_bytes": int(used) * 2**20,
                      "compute_cap": cap, "driver": driver} for i, name, total, used, cap, driver in rows]}


def _product_version(path: Path) -> str:
    """``path``'s string-table ProductVersion (version.dll), the text PowerShell and ``wsl --version`` show (3.0.3.0 for wsl.exe).

    Not VS_FIXEDFILEINFO's dwProductVersion, which is 5.0.1.1 for wsl.exe. Raises OSError without a version resource."""
    from ctypes import wintypes

    dll = ctypes.WinDLL("version", use_last_error=True)
    dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    dll.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    dll.GetFileVersionInfoW.restype = wintypes.BOOL
    dll.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.POINTER(wintypes.UINT)]
    dll.VerQueryValueW.restype = wintypes.BOOL
    size = dll.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buf = ctypes.create_string_buffer(size)
    if not dll.GetFileVersionInfoW(str(path), 0, size, buf):
        raise ctypes.WinError(ctypes.get_last_error())
    ptr, length = ctypes.c_void_p(), wintypes.UINT()
    if not dll.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(length)) or length.value < 4:
        raise OSError(f"{path} has no version translation table")
    lang, codepage = struct.unpack("<HH", ctypes.string_at(ptr.value, 4))
    block = rf"\StringFileInfo\{lang:04x}{codepage:04x}\ProductVersion"
    if not dll.VerQueryValueW(buf, block, ctypes.byref(ptr), ctypes.byref(length)) or not ptr.value:
        raise OSError(f"{path} has no ProductVersion string")
    return ctypes.wstring_at(ptr.value, length.value).rstrip(chr(0)).strip()


def _kernel_version(path: Path) -> str:
    """The first word of the version string in the Linux boot header of ``path`` (x86 boot protocol)."""
    with open(path, "rb") as f:
        head = f.read(0x210)
        if len(head) < 0x210 or head[0x202:0x206] != b"HdrS":
            raise ValueError(f"{path} is not a Linux kernel image (no HdrS header)")
        f.seek(struct.unpack_from("<H", head, 0x20E)[0] + 0x200)
        text = f.read(256)
    end = text.find(b"\x00")
    if end < 0:
        raise ValueError(f"{path}: no NUL-terminated version string")
    words = text[:end].decode("ascii", errors="replace").split()
    if not words:
        raise ValueError(f"{path}: the version string is empty")
    return words[0]


def _wsl() -> dict:
    folder = Path(os.environ["ProgramFiles"]) / "WSL"
    return {"wsl_version": _product_version(folder / "wsl.exe"),
            "wsl_kernel_version": _kernel_version(folder / "tools" / "kernel")}


class _PerfInfo(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), *((n, ctypes.c_size_t) for n in (
        "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable", "SystemCache", "KernelTotal",
        "KernelPaged", "KernelNonpaged", "PageSize")), ("HandleCount", ctypes.c_ulong), ("ProcessCount", ctypes.c_ulong),
        ("ThreadCount", ctypes.c_ulong)]


def _commit() -> dict:
    """GetPerformanceInfo: the commit charge (the L-15 failure mode), physical memory, kernel paged pool and handles."""
    info = _PerfInfo()
    info.cb = ctypes.sizeof(info)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.GetPerformanceInfo.argtypes = [ctypes.POINTER(_PerfInfo), ctypes.c_ulong]
    if not psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    page = info.PageSize
    return {"ram_total_bytes": info.PhysicalTotal * page, "ram_available_bytes": info.PhysicalAvailable * page,
            "commit_limit_bytes": info.CommitLimit * page, "commit_used_bytes": info.CommitTotal * page,
            "kernel_paged_bytes": info.KernelPaged * page, "handles": info.HandleCount}


def _private_bytes(raw: bytes, base: int, name: str) -> int:
    """PrivatePageCount of the process called ``name`` in an NtQuerySystemInformation(SystemProcessInformation) buffer.

    x64 layout of SYSTEM_PROCESS_INFORMATION: NextEntryOffset at 0, ImageName (UNICODE_STRING) at 56, PrivatePageCount at 200.
    ``base`` is the address the buffer was read at: ImageName.Buffer points into the same buffer."""
    offset = 0
    while True:
        nxt = struct.unpack_from("<I", raw, offset)[0]
        length = struct.unpack_from("<H", raw, offset + 56)[0]
        pointer = struct.unpack_from("<Q", raw, offset + 64)[0]
        if length and raw[pointer - base:pointer - base + length].decode("utf-16-le").lower() == name.lower():
            return struct.unpack_from("<Q", raw, offset + 200)[0]
        if nxt == 0:
            raise LookupError(f"no process named {name}")
        offset += nxt


def _vmmem() -> dict:
    """vmmemWSL's private bytes. ``OpenProcess`` is denied unelevated (measured), so this reads the system process list."""
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError("the process list layout is the x64 one")
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    query.restype = ctypes.c_long
    size = 1 << 20
    for _ in range(8):
        buf = ctypes.create_string_buffer(size)
        needed = ctypes.c_ulong()
        status = query(5, buf, size, ctypes.byref(needed))          # SystemProcessInformation
        if status == -1073741820:                                   # STATUS_INFO_LENGTH_MISMATCH
            size = needed.value + (64 << 10)
            continue
        if status < 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status & 0xFFFFFFFF:08x}")
        return {"vm_private_bytes": _private_bytes(buf.raw, ctypes.addressof(buf), "vmmemWSL")}
    raise OSError("the process list kept growing")


def default_sources(drives: list[str]) -> tuple[dict[str, Source], dict[str, Source]]:
    """(the sources read first, the commit counters and vmmemWSL read last)."""
    first: dict[str, Source] = {"cpu": _cpu, "wslconfig": _wslconfig, "gpus": _gpus, "wsl": _wsl}
    first.update({f"disk:{d}": (lambda d=d: _disk(d)) for d in drives})
    return first, {"commit": _commit, "vmmem": _vmmem}


# --- running them --------------------------------------------------------------------------------------------------------------

def _run_sources(sources: Mapping[str, Source], deadline_s: float) -> tuple[dict[str, dict], list[str]]:
    """Run each source in a daemon thread; (results of those that finished in time, the names of the rest)."""
    results: dict[str, dict] = {}

    def work(name: str, fn: Source) -> None:
        try:
            results[name] = fn()
        except Exception:  # noqa: BLE001 - a failed source is named in ``errors`` (its absence from ``results``), never raised
            pass

    threads = [threading.Thread(target=work, args=(n, f), daemon=True, name=f"src-{n}") for n, f in sources.items()]
    for t in threads:
        t.start()
    end = time.monotonic() + deadline_s
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    done = dict(results)                                            # a late thread cannot change what was decided
    return done, [n for n in sources if n not in done]


def collect(first: Mapping[str, Source], last: Mapping[str, Source], *, deadline_s: float = SOURCE_DEADLINE_S,
            writer: Path | None = None) -> dict:
    """The snapshot record (a dict of ``HostSnapshot``'s fields)."""
    results, errors = _run_sources(first, deadline_s)
    late_results, late_errors = _run_sources(last, deadline_s)
    results |= late_results
    errors += late_errors
    record: dict = {"schema_v": SCHEMA_V, "taken_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
                    "writer_sha256": hashlib.sha256((writer or Path(__file__)).read_bytes()).hexdigest(), **_NULL, "disks": []}
    for name in [*first, *last]:
        if name.startswith("disk:"):
            record["disks"] += results[name]["disks"] if name in results else [
                {"name": name.removeprefix("disk:"), "total_bytes": None, "free_bytes": None}]
        elif name in results:
            record.update(results[name])
    record["errors"] = sorted(errors)
    return record


def write_snapshot(host_dir: Path, record: dict) -> None:
    """``host_snapshot.json`` through a temporary file and ``os.replace``, then the log line, then the 30-day clean-up."""
    host_dir.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, separators=(",", ":"), ensure_ascii=True)
    tmp = host_dir / "host_snapshot.json.tmp"
    tmp.write_text(line, encoding="utf-8")
    os.replace(tmp, host_dir / "host_snapshot.json")
    log = host_dir / "log"
    log.mkdir(exist_ok=True)
    today = datetime.datetime.now(datetime.UTC).date()
    with open(log / f"{today.isoformat()}.jsonl", "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    for old in log.glob("*.jsonl"):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", old.stem) and (today - datetime.date.fromisoformat(old.stem)).days > LOG_KEEP_DAYS:
            old.unlink()


def start_watchdog(seconds: float, exit_fn: Callable[[int], object] = os._exit) -> threading.Timer:
    """Ends the process with ``exit_fn(WATCHDOG_EXIT)`` after ``seconds`` (``schtasks /create`` sets no per-run limit)."""
    timer = threading.Timer(seconds, exit_fn, args=(WATCHDOG_EXIT,))
    timer.daemon = True
    timer.start()
    return timer


def main(argv: list[str] | None = None, *, host_dir: Path | None = None,
         sources: tuple[Mapping[str, Source], Mapping[str, Source]] | None = None, deadline_s: float = SOURCE_DEADLINE_S,
         watchdog_s: float = WATCHDOG_S, exit_fn: Callable[[int], object] = os._exit) -> int:
    """One reading, written. ``host_dir`` and ``sources`` are for tests; by default the folder is this file's ``bin``'s parent."""
    ap = argparse.ArgumentParser(prog="host_snapshot")
    ap.add_argument("--drives", nargs="*", default=[], metavar="X:")
    args = ap.parse_args(argv)
    here = Path(__file__).resolve()
    if host_dir is None:
        if here.parent.name != "bin":
            sys.stderr.write("host_snapshot: run the installed copy in runtime/host/bin (dsa host snapshot --install)\n")
            return 2
        host_dir = here.parent.parent
    watchdog = start_watchdog(watchdog_s, exit_fn)
    try:
        first, last = sources if sources is not None else default_sources(args.drives)
        write_snapshot(host_dir, collect(first, last, deadline_s=deadline_s, writer=here))
    finally:
        watchdog.cancel()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
