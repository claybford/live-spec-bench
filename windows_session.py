#!/usr/bin/env python3
"""windows_session.py - one cold OpenCode session, running natively on Windows.

Mirrors run_session.sh's contract: a fresh synthetic profile per session, the
rendered config delivered through OPENCODE_CONFIG_CONTENT, transcript/stderr in
the evidence dir, start/end/head/model/harness stamps, and metrics extracted
from the session's opencode.db.  The VM is the isolation boundary (no bwrap on
Windows); the synthetic USERPROFILE keeps session state out of the real home.
"""

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path


def force_rmtree(path):
    """Remove a tree whose git objects are read-only (Windows refuses those)."""
    def clear(func, target, _exc):
        for path in (target, os.path.dirname(target)):
            try:
                os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
            except OSError:
                pass
        try:
            func(target)
        except OSError:
            pass
    try:
        shutil.rmtree(path, onexc=clear)
    except TypeError:  # Python < 3.12
        shutil.rmtree(path, onerror=clear)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ev", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--workdir", default="")
    ap.add_argument("--brief", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--opencode", required=True)
    ap.add_argument("--bench", required=True)
    ap.add_argument("--bin", default=r"C:\lspec-bench\bin")
    args = ap.parse_args(argv)

    ev = Path(args.ev)
    repo = Path(args.repo)
    target = repo / args.workdir if args.workdir else repo
    for sub in ("transcripts", "metrics", "briefs-used", "logs", "sandbox-homes"):
        (ev / sub).mkdir(parents=True, exist_ok=True)

    home = ev / "sandbox-homes" / f"h-{args.name}-{os.getpid()}"
    shutil.rmtree(home, ignore_errors=True)
    for sub in ("AppData/Roaming", "AppData/Local", ".local/share/opencode"):
        (home / sub).mkdir(parents=True, exist_ok=True)

    config = Path(args.config)
    config_text = config.read_text(encoding="utf-8")
    try:
        config.unlink()
    except OSError:
        pass

    env = dict(os.environ)
    env.update(
        {
            "USERPROFILE": str(home),
            "HOME": str(home),
            "APPDATA": str(home / "AppData/Roaming"),
            "LOCALAPPDATA": str(home / "AppData/Local"),
            "OPENCODE_CONFIG_CONTENT": config_text,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PATH": args.bin + os.pathsep + env.get("PATH", ""),
        }
    )

    brief_text = Path(args.brief).read_text(encoding="utf-8")
    shutil.copyfile(args.brief, ev / "briefs-used" / f"{args.name}.txt")
    (ev / "metrics" / f"{args.name}.harness").write_text("opencode\n", encoding="utf-8")
    (ev / "metrics" / f"{args.name}.model").write_text(
        args.model + "\n", encoding="utf-8"
    )

    start = int(time.time() * 1000)
    (ev / "metrics" / f"{args.name}.start").write_text(str(start), encoding="utf-8")
    transcript = ev / "transcripts" / f"{args.name}.jsonl"
    stderr = ev / "transcripts" / f"{args.name}.stderr"
    with transcript.open("wb") as out, stderr.open("wb") as err:
        proc = subprocess.run(
            [
                args.opencode,
                "run",
                "--standalone",
                "--format",
                "json",
                "-m",
                args.model,
                brief_text,
            ],
            cwd=str(target),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
        )
    rc = proc.returncode
    end = int(time.time() * 1000)
    (ev / "metrics" / f"{args.name}.end").write_text(str(end), encoding="utf-8")

    head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "HEAD"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    (ev / "metrics" / f"{args.name}.head").write_text(
        (head.stdout.strip() or "unborn") + "\n", encoding="utf-8"
    )

    db = home / ".local/share/opencode/opencode.db"
    metrics = ev / "metrics" / f"{args.name}.json"
    if db.exists():
        subprocess.run(
            [
                sys.executable,
                str(Path(args.bench) / "extract_metrics.py"),
                str(db),
                str(metrics),
                args.name,
            ],
            env=env,
            check=False,
        )
    removed = False
    for _ in range(20):
        force_rmtree(home)
        if not home.exists():
            removed = True
            break
        time.sleep(0.5)
    if not removed:
        (ev / "metrics" / f"{args.name}.home-leftover").write_text(
            str(home), encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "name": args.name,
                "rc": rc,
                "start_ms": start,
                "end_ms": end,
                "head": head.stdout.strip(),
                "metrics": metrics.exists(),
                "home_removed": removed,
            }
        )
    )
    return rc if removed else 1


if __name__ == "__main__":
    sys.exit(main())
