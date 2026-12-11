# Wine Windows-path probe

Cheapest meaningful evidence that live-spec's **Windows path** works, using the
host's existing Wine 11.23 — no VM, no model sessions, no credentials. This is a
probe of observable behavior under Wine; it is **not** a claim of real-Windows
equivalence (see [Limitations](#limitations)).

Reproduce with `./wine-probe.sh`. It writes `results/summary.json` under the
evidence root and exits nonzero if any assertion fails.

## What is measured

| Question | Check in `summary.json` |
| --- | --- |
| Can Windows Python run `lspec.py`? | `windows_python_runs_lspec` |
| Does the board lock take the `msvcrt` branch? | `platform_lock_branch_is_msvcrt` |
| Can PortableGit handle linked worktrees? | `portablegit_linked_worktree` |
| Does `msvcrt` locking serialize across processes? | `msvcrt_lock_serializes` |
| Two concurrent announcements on one repository? | `two_concurrent_announce` |
| Contention above two? | `six_concurrent_announce` |
| CRLF? | `crlf_parity_real_collection`, `autocrlf_and_gitattributes` |

## Identity of what was tested

- Artifact under test (`LSPEC_SRC`): `/home/user/Documents/live-spec`, commit
  `6c1bddce84abaa786d8c00685111245733538a57`.
  - `lspec.py` sha256 `7f0d707a7d3d9e7a78c8e4ed06c4a640f0fc7f81fba98792c6dae42ed6d6cd4c`
  - `live-spec.html` sha256 `6a4cc26d45a541edc1973a92f9bb50fbcb172e8ef5304587e19104637b47cadf`
- Bench basis (this worktree): `14d018b503bfa1b4a35d2834b140d50b92954ff5`.
- The Windows board code (`_par_os_lock`, `ParLock`, `par_announce`) is
  **identical** between run #10's basis `fba0ba5` and the tested HEAD: the
  `fba0ba5..HEAD` diff does not touch those hunks (the 510 added `lspec.py`
  lines are the opt-in session-continuity brief). So these results apply to
  `fba0ba5` as well.

## Pinned inputs (stable official HTTPS; real bytes, not invented)

| Tool | URL | SHA256 (verified) |
| --- | --- | --- |
| CPython 3.14.11 embeddable (win-amd64) | `https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip` | `52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964` |
| Git for Windows PortableGit 2.56.1.windows.2 (64-bit) | `https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/PortableGit-2.56.1.2-64-bit.7z.exe` | `61c3b2828a05e801c8b0f70abfd6df3d8af8c25dfd117d96aadb28f6f326f391` |

The Python hash matches python.org's own SPDX `CPython` package checksum; the
PortableGit hash matches the digest GitHub publishes for that asset. The script
recomputes and fails closed on any mismatch.

## Environment and isolation

- Wine `wine-11.23`; Windows Python `3.14.11` reports
  `Windows-10-10.0.19045-SP0`, `os.name == "nt"`, `os.linesep == "\r\n"`.
- All large artifacts live under `/home/user/lspec-bench-ev/wine-lspec`
  (`downloads/`, `python/`, `portablegit/`, `wineprefix/`, `work/`, `logs/`,
  `results/`). Nothing is routed through `/tmp`; the script refuses an evidence
  root under `/tmp` or `/var/tmp`.
- The probe uses a **dedicated** `WINEPREFIX`
  (`/home/user/lspec-bench-ev/wine-lspec/wineprefix`) and refuses to run against
  `~/.wine`. The user's normal prefix was not modified (its mtime predates the
  run).
- The only prefix change is `HKCU\Environment Path` in that dedicated prefix, so
  that Windows Python's `subprocess("git")` resolves PortableGit. No system
  configuration and no credentials are involved.

## Observed results (this run)

- Platform modules: `fcntl` absent, `msvcrt` present with `msvcrt.locking`
  (`LK_NBLCK == 2`), `numpy` absent.
- `lspec.py --help` returns 0 under Windows Python; the real 744,665-byte
  `lspec.py` loads.
- PortableGit: `git version 2.56.1.windows.2`; `git worktree add -b feature-a`
  returns 0; `git worktree list` shows both trees; `wt-a/.git` contains
  `gitdir: Z:/home/user/lspec-bench-ev/wine-lspec/work/wtprobe/.git/worktrees/wt-a`;
  `git -C wt-a rev-parse --abbrev-ref HEAD` prints `feature-a`.
- Board lock: three concurrent holders (1.5 s each) all take the `msvcrt` branch
  and their critical sections are disjoint, with each waiting for the previous:

  | holder | enter | leave |
  | --- | --- | --- |
  | c | 1796963980.5649843 | 1796963982.0651338 |
  | b | 1796963982.0694242 | 1796963983.5695710 |
  | a | 1796963983.5737212 | 1796963985.0738778 |

- Concurrent announcements, one repository, real `lspec announce`:

  | slate | successes | board tasks | board events | `par_load_valid` |
  | --- | --- | --- | --- | --- |
  | 2-way | 2 / 2 | 2 | 2 | valid |
  | 6-way | 6 / 6 | 6 | 6 | valid |

  `LSPEC_BOARD_WAIT=180` is used for both slates so the result does not depend on
  Wine's slow process startup. At the default 30 s, an ad-hoc 8-way stress had
  one contender fail **closed** — `announce: the board is locked by another
  session; not changed. Try again.` — while the board stayed consistent (8 tasks,
  8 events). That is the documented deadline, not corruption.
- CRLF:
  - Parsing the real `live-spec.html` collection in LF and CRLF form yields the
    **same** structure: 5 specs and the same single expected fail (a ghost split
    row for `imports/bench/bench-spec.html`).
  - A board written by Windows Python is CRLF on disk (28 CRs over 28 lines) and
    still round-trips through `par_load_valid`.
  - With live-spec's `.gitattributes` and `core.autocrlf=true`, `lspec.py` stays
    LF (0 CRs) because of `eol=lf`. Without `.gitattributes`, Git for Windows
    converts `lspec.py` to CRLF (16,994 CRs), and it still runs (`--help`
    returns 0). The `.gitattributes` is what keeps the tool and hooks LF on a
    Windows checkout.

## Limitations (Wine versus real Windows)

- **Kernel emulation.** `msvcrt.locking` under Wine is Wine's `LockFile`
  emulation over a `Z:` mapping of the host filesystem. It serialized correctly
  here, but byte-range lock semantics on a real Windows/ NTFS host (and under
  heavy contention) are not proven.
- **Paths.** Windows-created linked-worktree metadata records `Z:/<unix path>`,
  not a native `C:`/UNC path. Drive letters, UNC paths, long paths, 8.3 short
  names, case-insensitivity, and junctions are not exercised.
- **Filesystem.** The probe runs on the host filesystem through `Z:`, not NTFS;
  `os.replace` atomicity and Git's rename/lock behavior on NTFS are untested.
- **Dependency gap.** The embeddable Python has no `numpy`, so `lspec find` is
  unavailable (its only dependency). Every other verb exercised here runs.
- **Not a performance claim.** Wine timings say nothing about native Windows
  latency.
- **Exact build.** Git for Windows PortableGit 2.56.1.windows.2; other builds
  (MinGit, installers, other versions) may differ.

## Is a VM now warranted?

Not to de-risk the basic Windows path: under Wine, Windows Python runs the real
`lspec.py`, PortableGit handles linked worktrees, the `msvcrt` board lock
serializes, CRLF is handled, and concurrent announcements keep the board valid
and complete. Those were the open questions, and they are answered positively.

A QEMU/KVM Windows VM becomes warranted only if the project needs to **claim**
real-Windows correctness rather than evidence, or to close the gaps above —
specifically `msvcrt.locking` on NTFS under contention, `os.replace` atomicity,
native path forms, and Windows-specific performance. If a VM is run, point it at
the same artifact commit and re-run the same eight checks; the expected checks
and their evidence keys are fixed by `results/summary.json`.
