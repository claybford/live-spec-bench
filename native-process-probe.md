# Native process/timing probe

`native_process_probe.py` is a bench-local, deterministic probe for the
process and timing shape of a live-spec gate run. It builds a disposable
three-worker / orchestrator (O) fixture from the checked-out artifact under
test, drives every gate call as a **fresh Python process**, and records:

- wall time around each fresh CLI process and git process;
- raw Git `GIT_TRACE2_EVENT` JSONL for every span; and
- raw opt-in `LSPEC_SUBPROCESS_TRACE` JSONL from every measured CLI and hook
  process, aggregated by call site and executable kind.

It is deliberately not a model runner and not a paid-session harness. It does
not import `lspec`; there is no in-process `cli()` call anywhere in the
replay. The artifact under test must implement `LSPEC_SUBPROCESS_TRACE`;
otherwise the probe refuses the source (exit 2) instead of reporting an
untraced measurement. The artifact's tracing remains off by default on an
ordinary live-spec run.

## Interface

### Merge-history ladder

The ladder is the scaling interface. Each requested size runs its own fresh,
normalized fixture and the same measured worker/O replay:

```sh
python3 native_process_probe.py \
  --ladder \
  --ladder-sizes 1,2,4,8 \
  --lspec-src /path/to/live-spec \
  --evidence /home/user/lspec-bench-ev/native-probe-ladder-$(date +%Y%m%dT%H%M%S)
```

`--ladder-sizes` accepts comma- or space-separated positive, distinct
integers; the default is `1,2,4,8`. A ladder run writes one complete evidence
tree per size under `<evidence>/sizes/<N>/` and a path-sanitized rollup at
`<evidence>/ladder.json`.

### Single size

A single-size run remains available for focused tests and one-off replays:

```sh
python3 native_process_probe.py \
  --mode local-linux \
  --history-size 1 \
  --lspec-src /path/to/live-spec \
  --evidence /home/user/lspec-bench-ev/native-probe-h1-$(date +%Y%m%dT%H%M%S)
```

`--history-size 0` is the historical replay with no merge history. Any
positive size integrates that many real historical merges before the measured
replay.

`--lspec-src` must be a clean git checkout (a commit, not a dirty tree) whose
`lspec.py` and its `lspec_core/` package carry the opt-in subprocess trace. The
tool's `lspec.py`, `lspec_core/`, `hooks/`, `models/`, `util/`, launchers and stylesheet are copied into the fixture.
`--evidence` must be persistent and outside the repository; temporary paths
are refused.

### Windows over SSH

The wrapper runs on Linux (or another POSIX host) and uploads the probe to a
Windows host. Connection parameters are CLI arguments; no password, key
material or host alias is embedded in the script or the fixture.

```sh
python3 native_process_probe.py \
  --mode windows-ssh \
  --history-size 1 \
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

The remote run writes `summary.json`, raw trace2, raw subprocess traces and
logs into `--remote-evidence`; the wrapper copies `summary.json`, `trace2/`,
`subprocess/` and `logs/` back to the local evidence directory as
`summary.json`, `trace2-remote/`, `subprocess-remote/` and `logs-remote/`. On
a failed remote run it still attempts all four and names what was copied or
why it was not, so the remote cause is not lost with the remote host. The
ladder is local-only; run each size as a separate single-size Windows probe.

## Evidence layout

```text
<evidence>/
  summary.json                     sanitized summary (no absolute paths)
  history-manifest.json            raw historical-merge audit (setup)
  trace2/*.jsonl                   raw GIT_TRACE2_EVENT streams, one per span
  subprocess/<span-id>/            raw LSPEC_SUBPROCESS_TRACE JSONL per process
  logs/*.out, logs/*.err           raw command output (paths allowed)
  run/fixture/                     disposable local fixture
  ladder.json                      per-size rollup (ladder runs)
  sizes/<N>/                       one complete evidence tree per size
  remote-run.out/.err              SSH wrapper output (windows-ssh mode)
  trace2-remote/                   traces copied back from the remote host
  subprocess-remote/               subprocess traces copied back
  logs-remote/                     remote logs copied back
```

Each `subprocess/<span-id>/` directory holds the artifact's own
`lspec-subprocess-PID-HEX.jsonl` files for that span. One span directory may
contain several files: the CLI process plus every hook process git started
inside the span. After a Windows run they arrive under `subprocess-remote/`.

`summary.json` records:

- the artifact commit, `lspec.py` hash and `has_subprocess_trace`;
- the fixture seed and final commits, branches and worktrees;
- a `history` section: size, counted merges, setup seconds, and one audit row
  per historical merge (side commit, merge commit, parent count,
  `Reconciled:` receipt, hook names, files, entry id), plus `valid`;
- worker spans (`t_start`, `t_end`, `start_s`, `reconcile_s`, `commit_s`);
- the O span and its merge / review / finish / resume steps, including the
  pre-resume handoff `head` and `floor`, `resume_s`, the resumed request's
  `resume_floor`, and `resume_floor_carried`;
- per measured span: wall time, trace2 git process / child / hook counts, hook
  names and durations, and a subprocess aggregate with file/process/record
  counts, malformed, schema-mismatch, partial and error counts, subprocess
  wall time, `by_kind`, `by_call_site`, `by_executable`, launcher and real-Git
  counts, and `complete`;
- totals across measured spans, including the same subprocess aggregates, and
  a separate `setup.totals` for setup spans (fixture validation and
  historical merges); `history.setup_s` is the historical-merge setup time;
- `start_spans_clean`, which requires every worker and O `start` span
  (including `o-start-resume`) to exit 0; reconcile, review and other gate
  spans may intentionally exit 1 while questions remain;
- `resume_floor_carried`, which requires the request opened by
  `o-start-resume` to carry forward finish's recorded handoff floor (or head
  when no separate floor exists);
- `subprocess_available` and `subprocess_traces_complete`, which fail closed
  when the artifact produces no usable trace, a malformed line, a bad schema,
  a partial final line, an unreadable file, or no trace file for a measured CLI
  span;
- `history_valid` and `history_entries` for a sized run;
- explicit pass/fail checks and `overall_pass`.

`ladder.json` adds one rollup per size: measured wall, setup seconds, git and
hook counts, subprocess record/process/wall totals and kind breakdown, final
content hashes, and `overall_pass`. Its checks fail the ladder when a
requested size is missing, any size fails, a size's real merge count differs
from its requested history size, the measured final contents differ across
sizes, or any size's subprocess trace is incomplete.

Counts are **per span** and are summed, not deduplicated. A CLI span that
spawns git, and a commit span that spawns hooks, both contain their own nested
git processes; the totals are therefore a measure of repeated subprocess
work, not a unique-process census. Trace2 and subprocess traces are
complementary: trace2 sees Git processes and git-visible hook children;
subprocess tracing sees what each traced CLI/hook process actually started.

Raw traces and logs may contain absolute paths. Only summaries are sanitized
(evidence, fixture, `LSPEC_SRC`, Python and home paths are replaced with
placeholders; subprocess aggregates also sanitize resolved executable paths).

## Merge-history ladder design

The base seed is normalized once: `main.html` with split rows for
`motor.html` and `history.html`, `motor.html`, and a `history.html` carrying a
single `hist-base` entry. It is the same at every size.

Before the measured replay, setup integrates `N` historical merges into w3's
branch. For each merge:

1. a temporary `wt-hist` worktree branches from w3's current tip;
2. the side branch appends one `hist-i` entry to `history.html` and commits
   through the real gate (`start`, `reconcile`, answers, receipt, hooks);
3. the worktree is removed, leaving its branch;
4. w3 merges that branch with `--no-commit --no-ff`, reconciles, answers and
   commits through the real hooks, producing a real two-parent merge with a
   `Reconciled:` receipt.

Setup ends with `finish`, so the measured w3 worker opens a fresh request.
The measured worker/O replay is then unchanged: w1 changes the dependent, w2
changes the target and commits ungated by design, w3 adds `notes.txt`, and O
fast-forwards w1, preserves and clears the owed review, and gates the final
two-parent w3 merge. Because w3's branch carries the historical merges,
O's final merge scans them.

The final measured files (`main.html`, `motor.html`, `notes.txt`) are
byte-identical at every size. Only `history.html` grows by `N` entries, and
the ladder requires that count to equal the requested size exactly.

No history is fabricated: the setup never uses `--no-verify` for a historical
commit and never hand-writes a `Reconciled:` trailer. Every side commit and
merge commit is produced by the artifact's gate and hooks. The audit is
`history-manifest.json` plus the setup span's trace2 and subprocess logs.

Setup time is recorded as `history.setup_s` (per size `history_setup_s`) and
setup spans are excluded from measured totals and `measured_wall_s`.

## Measured replay shape

The measured replay mirrors live-spec's `ParallelCandidateErrors`
sequential-recovery replay:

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
   `finish`. After `finish` records the handoff, O reads the handoff state and
   runs one measured `start --resume <handoff head>` span (`o-start-resume`),
   then verifies the resumed request carries finish's floor forward.
   `final_review_owed` and `final_clean` remain sampled from the pre-resume
   final `start` and working-tree status; the clean open request left by the
   resume is state under `.git/lspec/` and does not change them.

Every measured commit except w2's branch commit and O's w2 merge runs through
the real pre-commit, prepare-commit-msg, commit-msg and post-commit hooks.
Those two ungated commits are the replay's premise, not a shortcut.

The probe fails closed on:

- a missing verb, a dirty `LSPEC_SRC`, or an artifact without
  `LSPEC_SUBPROCESS_TRACE`;
- any worker or O `start` span exiting nonzero (`start_spans_clean`, which
  includes `o-start-resume`);
- a missing or unreadable finish handoff, or a resumed request that does not
  carry the handoff floor/head forward (`resume_floor_carried`);
- a fixture whose `check` is not green;
- missing `GIT_TRACE2_EVENT` output or no usable subprocess trace;
- malformed, partial or unreadable subprocess records, or a measured CLI span
  that produced no subprocess file;
- a historical merge that is not two-parent, lacks a receipt or hook spans,
  or does not touch `history.html`;
- a real history merge count that differs from the requested size;
- final history entry ids that differ from `1..N`;
- w2's gate not naming the review obligation;
- the owed review not appearing in O, or remaining after the review;
- a "gated" commit without hook spans, or without the `Reconciled:` trailer;
- a final commit that does not have two parents, wrong contents, or a dirty
  tree;
- ladder sizes that do not run, fail, disagree on final measured contents, or
  have incomplete subprocess traces.

## Subprocess trace interpretation

Each valid record carries the artifact's schema
`lspec-subprocess-trace-v1`, the call site (`call_file`, `call_function`,
`call_line`), `argv`, resolved executable, `kind`, `cwd`, `wall_seconds`,
`returncode` and `error`. The aggregate kinds are `git-launcher`,
`git-binary`, `other`, `shell` and `unresolved`.

On Linux, `git` resolves to a real binary (`git-binary`). On Windows the PATH
`git.exe` under `Git\cmd` is a launcher (`git-launcher`) that re-executes the
real Git under `Git\<arch>\bin`. The probe reports those launcher records
separately and **does not infer the re-executed real Git as an unobserved
grandchild**; trace2 is the complementary evidence for Git processes. The
same rule applies to any child a traced process starts without a record.

## Offline and model constraints

Measured operations are offline:

- the fixture has no remotes;
- `LSPEC_NO_WARM=1` and `LSPEC_NO_VERSION=1` suppress index warming and
  upstream-version checks;
- the probe imports no tracking modules and starts no model session;
- the trace parser checks every `git` start event for `fetch`, `push`,
  `ls-remote`, `clone` and `pull` and fails the run if one appears;
- no VM, paid benchmark or model call is part of a ladder run.

The SSH transfer itself is network, but it is outside the measured spans; the
fixture operations it starts remain offline.

## Limitations

- The bench-carried tool lacks `announce`, `claim` and `board`. This probe
  uses the `LSPEC_SRC` tool and deliberately does not use those verbs; it does
  not copy live-spec's newer tool into the bench. Coordination via a board or
  claims is out of scope and is recorded as a limitation, not simulated.
- `GIT_TRACE2_EVENT` sees git processes, git child processes and hooks. It
  does not see Python or shell internals; subprocess tracing covers what each
  traced CLI/hook process started, and wall time covers the fresh CLI process.
  Neither source observes an unrecorded grandchild.
- Windows-over-SSH's command boundary is tested for `bash -lc`, `cmd /c`,
  upload and download, and the wrapper copies subprocess traces as well as
  summary, trace2 and logs on success and failure. The probe generates the
  Windows limitation from the actual run: a local run says it measured Linux
  only and makes no Windows claim; a remote run names the concrete artifact
  commit and remote platform and states that trace2, subprocess traces and
  logs were copied back. The run-17 record at live-spec `84b1438` is the
  current Windows ladder measurement; live-spec `75b9bf1` (run #16) remains
  the prior matched-pair record. VM and recipe limits preclude precise causal
  attribution.
- Historical merge setup is excluded from measured spans. The ladder varies
  the number of real gated merges on w3's branch and the `history.html`
  entries they add; it does not vary the measured worker/O operations or the
  final measured contents.
- Subprocess tracing is off by default in live-spec. The probe enables it for
  measured and setup spans; a setup or write failure in the artifact is
  ignored by the artifact and shows up here as an incomplete trace.
- The fixture carries the full tool set, including the embedding model
  weights, so a run can use roughly 250 MB under `run/fixture` (most of it
  model bytes and git objects). The traces are much smaller; a size-8 ladder
  multiplies the fixture and trace trees.
- This probe does not replace the existing Wine path probe; it does not
  inspect Wine or the Windows Python/Git installation.

## Tests

No Windows host is needed. The focused tests cover the SSH/SCP command
boundary (upload, download, `bash -lc`, `cmd /c`, and refusal of an
unsupported shell), remote summary/trace2/subprocess/log copying on success
and failure, the Windows limitation generated from the actual local or remote
run, subprocess parsing and path-sanitized aggregation, malformed and
partial trace handling, ladder normalization, history-manifest validation,
per-size ladder rollups, start-span rc handling (including `o-start-resume`)
while reconcile/review remain intentionally nonzero, handoff/resume state
path and floor-carry helpers, trace2 parsing, gate-answer and owed-review
parsing, evidence/fixture refusal, one real local three-worker/O replay, and
one real local replay carrying a gated historical merge:

```sh
LSPEC_SRC=/path/to/a/trace-capable/live-spec \
  python3 -m unittest tests.test_native_process_probe -v
python3 -m unittest discover tests
```

The replay tests use `LSPEC_SRC` when set, otherwise `../live-spec` (or the
parent checkout when run from a live-spec worktree), and skip when no clean,
trace-capable live-spec checkout is available.
