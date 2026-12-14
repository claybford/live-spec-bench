# Native process/timing probe

`native_process_probe.py` is a bench-local, deterministic probe for the
process and timing shape of a live-spec gate run. It builds a disposable
three-worker / orchestrator (O) fixture from the checked-out artifact under
test, drives every gate call as a **fresh Python process**, and records both
wall time and raw Git `GIT_TRACE2_EVENT` JSONL.

It is deliberately not a model runner and not a paid-session harness. It does
not import `lspec`; there is no in-process `cli()` call anywhere in the
replay.

## Modes and options

### Local Linux

```sh
python3 native_process_probe.py \
  --mode local-linux \
  --lspec-src /path/to/live-spec \
  --evidence /home/user/lspec-bench-ev/native-probe-$(date +%Y%m%dT%H%M%S)
```

`--lspec-src` must be a clean git checkout (a commit, not a dirty tree). Its
`lspec.py`, `hooks/`, `models/`, `util/`, launchers and stylesheet are copied
into the fixture. `--evidence` must be persistent and outside the repository;
temporary paths are refused.

### Windows over SSH

The wrapper runs on Linux (or another POSIX host) and uploads the probe to a
Windows host. Connection parameters are CLI arguments; no password, key
material or host alias is embedded in the script or the fixture.

```sh
python3 native_process_probe.py \
  --mode windows-ssh \
  --evidence /home/user/lspec-bench-ev/native-probe-win-$(date +%Y%m%dT%H%M%S) \
  --ssh-host win.example \
  --ssh-user alice \
  --ssh-port 22 \
  --ssh-identity ~/.ssh/id_ed25519 \
  --ssh-option StrictHostKeyChecking=accept-new \
  --remote-lspec-src C:/src/live-spec \
  --remote-evidence C:/evidence/native-probe \
  --remote-root C:/probe \
  --remote-python python
```

`ssh` and `scp` always use `-o BatchMode=yes`, so a missing key fails instead
of prompting. `--remote-shell` accepts `bash` or `sh` (run as `<shell> -lc`
with POSIX quoting) or `cmd`/`cmd.exe` (run as `<shell> /c` with
`subprocess.list2cmdline` quoting); any other shell is refused before upload.
`--no-upload` assumes the script is already at
`--remote-root/native_process_probe.py` or `--remote-script`.

Upload and download are explicit: the wrapper uploads `local ->
user@host:C:/...` and downloads `user@host:C:/... -> local`, so a Windows
drive letter is never read as an scp host. A failed remote probe reports both
stdout and stderr (the same streams are written to `remote-run.out` and
`remote-run.err`).

The remote run writes `summary.json`, raw traces and logs into
`--remote-evidence`; the wrapper copies `summary.json`, `trace2/` and `logs/`
back to the local evidence directory as `summary.json`, `trace2-remote/` and
`logs-remote/`. On a failed remote run it still attempts all three and names
what was copied or why it was not, so the remote cause is not lost with the
remote host.

Windows-over-SSH's command boundary is unit-tested for both `bash -lc` and
`cmd /c`, and for explicit upload/download directions. A native Windows run at
`b74cd96` returned `overall_pass=true` although `o-start-review-owed` exited 1
on a cp1252 `UnicodeEncodeError`, and the old wrapper copied no remote logs.
This revision makes every start span's rc a check and copies logs on failure,
but no clean Windows run is claimed yet. The probe fails closed if
`GIT_TRACE2_EVENT` produces no git events.

## Evidence layout

```text
<evidence>/
  summary.json              sanitized summary (no absolute paths)
  trace2/*.jsonl            raw GIT_TRACE2_EVENT streams, one per span
  logs/*.out, logs/*.err    raw command output (paths allowed; raw evidence)
  run/fixture/              disposable local fixture (local mode)
  remote-run.out/.err       SSH wrapper output (windows-ssh mode)
  trace2-remote/            traces copied back from the remote host
  logs-remote/              remote logs copied back from the remote host
```

`summary.json` records:

- the artifact commit and `lspec.py` hash;
- worker spans (`t_start`, `t_end`, `start_s`, `reconcile_s`, `commit_s`);
- the O span and its merge / review / finish steps;
- per-span wall time, git process count, git child count, hook child count,
  hook names and hook durations;
- totals across spans and a `no_network` check;
- `start_spans_clean`, which requires every worker and O `start` span to exit
  0; reconcile, review and other gate spans may intentionally exit 1 while
  questions remain;
- explicit pass/fail checks and `overall_pass`.

Counts are **per span** and are summed, not deduplicated. A CLI span that
spawns git, and a commit span that spawns hooks, both contain their own nested
git processes; the totals are therefore a measure of repeated subprocess
work, not a unique-process census.

Raw traces and logs may contain absolute paths. Only `summary.json` is
sanitized (evidence, fixture, `LSPEC_SRC`, Python and home paths are replaced
with placeholders).

## Replay shape

The fixture mirrors live-spec's `ParallelCandidateErrors` sequential-recovery
replay:

1. w1 changes the dependent (`main.html`), runs `start`, stages, reconciles,
   answers the open judgment items and commits through the hooks.
2. w2 changes the target (`motor.html`). Its gated reconcile surfaces the
   neighbor/review obligation `main.html#claim`. It then commits **ungated**
   by design, leaving that obligation owed.
3. w3 adds `notes.txt`, gates and commits.
4. O fast-forwards w1, prepares a two-parent w2 merge and commits it
   **ungated** (preserving the owed review), attempts a w3 merge, and confirms
   that `start` still reports the owed review. It aborts that merge, records
   the review (`review main.html#claim`), re-prepares the w3 merge, gates and
   commits the final two-parent merge, confirms no review is owed, and runs
   `finish`.

Every commit except w2's branch commit and O's w2 merge runs through the real
pre-commit, prepare-commit-msg, commit-msg and post-commit hooks. Those two
ungated commits are the replay's premise, not a shortcut.

The probe fails closed on:

- a missing verb or a dirty `LSPEC_SRC`;
- any worker or O `start` span exiting nonzero (`start_spans_clean`);
- a fixture whose `check` is not green;
- missing `GIT_TRACE2_EVENT` output;
- w2's gate not naming the review obligation;
- the owed review not appearing in O, or remaining after the review;
- a "gated" commit without hook spans, or without the `Reconciled:` trailer;
- a final commit that does not have two parents, wrong contents, or a dirty
  tree.

## Offline and model constraints

Measured operations are offline:

- the fixture has no remotes;
- `LSPEC_NO_WARM=1` and `LSPEC_NO_VERSION=1` suppress index warming and
  upstream-version checks;
- the probe imports no tracking modules and starts no model session;
- the trace parser checks every `git` start event for `fetch`, `push`,
  `ls-remote`, `clone` and `pull` and fails the run if one appears.

The SSH transfer itself is network, but it is outside the measured spans; the
fixture operations it starts remain offline.

## Limitations

- The bench-carried tool lacks `announce`, `claim` and `board`. This probe
  uses the `LSPEC_SRC` tool and deliberately does not use those verbs; it does
  not copy live-spec's newer tool into the bench. Coordination via a board or
  claims is therefore out of scope and is recorded as a limitation, not
  simulated.
- `GIT_TRACE2_EVENT` sees git processes, git child processes and hooks. It
  does not see Python or shell internals; wall time around the fresh CLI
  process is the complementary measure.
- Windows-over-SSH's command boundary is tested for `bash -lc`, `cmd /c`,
  upload and download. A native Windows run at `b74cd96` produced a summary
  with `overall_pass=true` although `o-start-review-owed` exited 1 on a
  cp1252 `UnicodeEncodeError`; the old wrapper also copied no remote logs.
  Start rc is now a check and logs are copied back, including after failure,
  but no clean Windows result is claimed. A Windows host without trace2 makes
  the probe fail closed.
- The fixture carries the full tool set, including the embedding model
  weights, so a run can use roughly 250 MB under `run/fixture` (most of it
  model bytes and git objects). The trace itself is much smaller.
- This probe does not replace the existing Wine path probe; it does not
  inspect Wine or the Windows Python/Git installation.

## Tests

No Windows host is needed. The focused tests cover the SSH/SCP command
boundary (upload, download, `bash -lc`, `cmd /c`, and refusal of an
unsupported shell), remote summary/trace/log copying on success and failure,
start-span rc handling while reconcile/review remain intentionally nonzero,
trace2 parsing, gate-answer and owed-review parsing, evidence/fixture refusal,
and one real local three-worker/O replay:

```sh
python3 -m unittest tests.test_native_process_probe -v
python3 -m unittest discover tests
```

The replay test uses `LSPEC_SRC` when set, otherwise `../live-spec` (or the
parent checkout when run from a live-spec worktree), and skips when no clean
live-spec checkout is available.
