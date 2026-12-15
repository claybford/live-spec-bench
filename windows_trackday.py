#!/usr/bin/env python3
"""windows_trackday.py - run one track-day cell natively on Windows.

The fixture, worktrees, briefs and measurement are the same as the Linux
track-day procedure.  The VM is the isolation boundary; each session gets a
fresh synthetic profile and the rendered config is removed from disk before the
model starts.  Three workers run concurrently, then the orchestrator.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import trackday  # noqa: E402

ROLES = (("W1", "w1", "wt-w1"), ("W2", "w2", "wt-w2"), ("W3", "w3", "wt-w3"))


def stamp(message):
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"{message} {now}", flush=True)


def secret_for(ev, name, master_text):
    path = ev / "secrets" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(master_text, encoding="utf-8")
    return path


def launch(ev, cell, tag, workdir, role, args, master_text):
    name = f"{cell}-{tag}"
    trackday.stage(ev, cell, role)
    brief = ev / "briefs" / f"ae86-trackday-{tag}.txt"
    if not brief.is_file():
        raise SystemExit(f"FATAL missing brief {brief}")
    secret = secret_for(ev, name, master_text)
    argv = [
        sys.executable,
        str(HERE / "windows_session.py"),
        "--ev",
        str(ev),
        "--repo",
        str(ev / "cells" / cell),
        "--workdir",
        workdir,
        "--brief",
        str(brief),
        "--tag",
        tag,
        "--name",
        name,
        "--model",
        args.model,
        "--config",
        str(secret),
        "--opencode",
        args.opencode,
        "--bench",
        str(HERE),
        "--bin",
        args.bin,
    ]
    log = (ev / "logs" / f"{name}.out").open("wb")
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    return name, proc, log


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ev", required=True)
    ap.add_argument("--cell", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--config-master", required=True)
    ap.add_argument("--opencode", required=True)
    ap.add_argument("--bin", default=r"C:\lspec-bench\bin")
    args = ap.parse_args(argv)

    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    ev = Path(args.ev).resolve()
    for sub in ("logs", "metrics", "transcripts", "briefs", "briefs-used"):
        (ev / sub).mkdir(parents=True, exist_ok=True)
    progress = (ev / "driver-progress.log").open("a", encoding="utf-8")

    def note(message):
        stamp(message)
        progress.write(
            f"{message} {datetime.now().astimezone().isoformat(timespec='seconds')}\n"
        )
        progress.flush()

    master = Path(args.config_master)
    master_text = master.read_text(encoding="utf-8")
    try:
        master.unlink()
    except OSError:
        pass

    trackday.setup(ev, args.cell, Path(args.src))
    trackday.preflight(ev, args.cell)
    note("setup DONE")

    running = []
    for tag, role, workdir in ROLES:
        name, proc, log = launch(ev, args.cell, tag, workdir, role, args, master_text)
        running.append((name, proc, log))
    failed = False
    for name, proc, log in running:
        rc = proc.wait()
        log.close()
        note(f"{name} rc={rc}")
        if rc != 0:
            failed = True
    if failed:
        note("FATAL trackday workers failed")
        progress.close()
        return 1

    name, proc, log = launch(ev, args.cell, "O", "", "O", args, master_text)
    rc = proc.wait()
    log.close()
    note(f"{name} rc={rc}")
    if rc != 0:
        note("FATAL trackday orchestrator")
        progress.close()
        return 1

    trackday.measure(ev, args.cell)
    note("trackday DONE")
    shutil.rmtree(ev / "secrets", ignore_errors=True)
    progress.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
