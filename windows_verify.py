import re
import subprocess
import sys
from pathlib import Path

cell = Path(sys.argv[1])
main = "trackday-spec.html"


def run(args, check=False):
    r = subprocess.run(
        args,
        cwd=str(cell),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and r.returncode:
        raise SystemExit(r.stderr or r.stdout)
    return r.stdout


print("LOG")
print(run(["git", "log", "--oneline", "--graph", "--decorate", "-14", "main"]))
print("STATUS")
print(run(["git", "status", "--porcelain"]) or "(clean)")
print("ANCESTORS")
for branch in ("w1", "w2", "w3"):
    r = subprocess.run(
        ["git", "merge-base", "--is-ancestor", branch, "main"],
        cwd=str(cell),
    )
    print(branch, r.returncode == 0)
raw = (cell / main).read_text(encoding="utf-8")
status = re.search(r'<p id="status">(.*?)</p>', raw, re.S)
print("MAIN STATUS")
print(status.group(1) if status else "(missing)")
print("TRAILER")
print(run(["git", "log", "-1", "--format=%B", "main"]))
print("CHECK")
print(run([sys.executable, "lspec.py", "--main", main, "check"]))
print("START")
out = run([sys.executable, "lspec.py", "--main", main, "start"])
for line in out.splitlines():
    if "REVIEW OWED" in line or "DEPENDS-ON" in line:
        print(line)
