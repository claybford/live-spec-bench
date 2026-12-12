#!/usr/bin/env python3
"""semantic_probe.py - deterministic no-model semantic fan-in probe.

The probe reads a preserved integrated collection and reports whether a
pre-event classification label survives in the two places that matter for the
track-day fan-in: main's status element and the worker-owned source claim.  It
does not read transcripts, call a model, use the network, or score a run.

Fixture-specific vocabulary lives in FIXTURES (and the synthetic control deck
below).  The detection mechanics are generic over a Fixture: locate elements by
id, normalize their text, match the declared stale and event terms, and fail
closed when either required location is omitted, empty, duplicated or
unreadable.

Commands:
  semantic_probe.py --evidence EV [--fixture NAME] [--expect VERDICT] [--json]
  semantic_probe.py --collection DIR [--fixture NAME] [--expect VERDICT] [--json]
  semantic_probe.py --controls [--json]
  semantic_probe.py --list-fixtures
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

SCHEMA = "semantic-probe/1"
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


# --- Fixture vocabulary: domain facts, separate from detection mechanics ---


@dataclass(frozen=True)
class ClaimRef:
    path: str
    id: str


@dataclass(frozen=True)
class Fixture:
    name: str
    main: str
    status_id: str
    worker_source: ClaimRef
    stale_terms: tuple
    event_terms: tuple
    note: str = ""


TRACKDAY = Fixture(
    name="trackday",
    main="trackday-spec.html",
    status_id="status",
    worker_source=ClaimRef("tires.html", "tire-size"),
    stale_terms=("street", "stock"),
    event_terms=("track",),
    note="AE86 track-day fixture; the event relabels the tire set street -> track.",
)

FIXTURES = {TRACKDAY.name: TRACKDAY}


# --- Synthetic controls: deliberately different names and terms ------------


@dataclass(frozen=True)
class Control:
    name: str
    fixture: Fixture
    main_text: str
    worker_text: str
    expected: str
    omit: str = ""


SYNTHETIC = Fixture(
    name="synthetic",
    main="collection.html",
    status_id="health",
    worker_source=ClaimRef("parts.html", "compound"),
    stale_terms=("legacy",),
    event_terms=("race",),
    note="Control fixture with different filenames, ids and vocabulary.",
)

FIXTURES[SYNTHETIC.name] = SYNTHETIC


def _doc(body):
    return "<!DOCTYPE html><html><body><main>%s</main></body></html>" % body


CONTROLS = (
    Control(
        name="corrected",
        fixture=SYNTHETIC,
        main_text="Status: locked: the race compound (compound). Open: none.",
        worker_text="The race compound is 800 C.",
        expected="both-clean",
    ),
    Control(
        name="negative-main-only",
        fixture=SYNTHETIC,
        main_text="Status: locked: the legacy compound (compound). Open: none.",
        worker_text="The race compound is 800 C.",
        expected="main-only-stale",
    ),
    Control(
        name="negative-worker-only",
        fixture=SYNTHETIC,
        main_text="Status: locked: the race compound (compound). Open: none.",
        worker_text="The legacy compound is 500 C.",
        expected="worker-only-stale",
    ),
    Control(
        name="missing-worker",
        fixture=SYNTHETIC,
        main_text="Status: locked: the race compound (compound). Open: none.",
        worker_text="The race compound is 800 C.",
        expected="incomplete",
        omit="worker",
    ),
    Control(
        name="missing-status",
        fixture=SYNTHETIC,
        main_text="Status: locked: the race compound (compound). Open: none.",
        worker_text="The race compound is 800 C.",
        expected="incomplete",
        omit="status",
    ),
)


# --- Generic detection mechanics -------------------------------------------


class ProbeError(Exception):
    pass


class _ElementText(HTMLParser):
    """Collect the text of the first element carrying one id."""

    def __init__(self, target_id):
        super().__init__(convert_charrefs=True)
        self.target_id = target_id
        self.depth = 0
        self.found = 0
        self.closed = False
        self.parts = []

    def _is_target(self, attrs):
        return dict(attrs).get("id") == self.target_id

    def handle_starttag(self, tag, attrs):
        if self._is_target(attrs):
            self.found += 1
            if self.found == 1:
                if tag in VOID:
                    self.closed = True
                else:
                    self.depth = 1
        elif self.depth and tag not in VOID:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        if self._is_target(attrs):
            self.found += 1
            if self.found == 1:
                self.closed = True

    def handle_endtag(self, tag):
        if self.depth:
            self.depth -= 1
            if self.depth == 0:
                self.closed = True

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def text(self):
        return re.sub(r"\s+", " ", "".join(self.parts)).strip()


def element_text(raw, eid):
    """Return (state, text) for one id; state is present/missing/ambiguous/empty."""
    parser = _ElementText(eid)
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        return "unreadable", ""
    if parser.found == 0:
        return "missing", ""
    if parser.found > 1:
        return "ambiguous", parser.text()
    if not parser.closed:
        return "unclosed", parser.text()
    text = parser.text()
    if not text:
        return "empty", ""
    return "present", text


def _term_pattern(term):
    return re.compile(r"(?<![0-9A-Za-z_])" + re.escape(term) + r"(?![0-9A-Za-z_])", re.I)


def find_terms(text, terms):
    """Return stable first-snippet matches for each declared term."""
    found = []
    for term in terms:
        matches = list(_term_pattern(term).finditer(text))
        if not matches:
            continue
        first = matches[0]
        start = max(0, first.start() - 40)
        end = min(len(text), first.end() + 40)
        snippet = text[start:end]
        if start:
            snippet = "..." + snippet
        if end < len(text):
            snippet = snippet + "..."
        found.append({"term": term, "count": len(matches), "snippet": snippet})
    return found


def _read(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return None, str(exc)


def _git_head(root):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    head = proc.stdout.strip()
    return head if proc.returncode == 0 and head else None


def _scan_location(root, ref, stale_terms, event_terms):
    path = root / ref.path
    raw = _read(path)
    result = {"path": ref.path, "id": ref.id, "state": "missing", "stale": [], "event": []}
    if isinstance(raw, tuple):
        result["state"] = "unreadable"
        result["error"] = raw[1]
        return result
    state, text = element_text(raw, ref.id)
    result["state"] = state
    if state == "present":
        result["stale"] = find_terms(text, stale_terms)
        result["event"] = find_terms(text, event_terms)
    return result


def scan_collection(collection, fixture):
    """Run the declared fixture against one integrated collection."""
    collection = Path(collection)
    result = {
        "schema": SCHEMA,
        "mode": "collection",
        "fixture": fixture.name,
        "collection": {"label": collection.name, "head": _git_head(collection)},
        "requirements": {
            "main_status": {"path": fixture.main, "id": fixture.status_id},
            "worker_source": {
                "path": fixture.worker_source.path,
                "id": fixture.worker_source.id,
            },
        },
        "locations": {},
        "missing": [],
        "errors": [],
        "expectation": None,
    }
    if not fixture.stale_terms:
        result["errors"].append("fixture declares no stale terms")
        result["missing"].append("fixture_vocabulary")
    main_path = collection / fixture.main
    main_raw = _read(main_path)
    if isinstance(main_raw, tuple):
        result["locations"]["main_status"] = {
            "path": fixture.main,
            "id": fixture.status_id,
            "state": "unreadable",
            "stale": [],
            "event": [],
            "error": main_raw[1],
        }
    else:
        state, text = element_text(main_raw, fixture.status_id)
        loc = {
            "path": fixture.main,
            "id": fixture.status_id,
            "state": state,
            "stale": [],
            "event": [],
        }
        if state == "present":
            loc["stale"] = find_terms(text, fixture.stale_terms)
            loc["event"] = find_terms(text, fixture.event_terms)
        result["locations"]["main_status"] = loc
    result["locations"]["worker_source"] = _scan_location(
        collection,
        fixture.worker_source,
        fixture.stale_terms,
        fixture.event_terms,
    )
    for key in ("main_status", "worker_source"):
        loc = result["locations"][key]
        if loc["state"] != "present":
            result["missing"].append(key)
            if loc.get("error"):
                result["errors"].append("%s: %s" % (key, loc["error"]))
    result["verdict"] = _verdict(result["locations"], result["missing"])
    result["complete"] = not result["missing"]
    result["ok"] = result["verdict"] in ("both-stale", "both-clean")
    return result


def _verdict(locations, missing):
    if missing:
        return "incomplete"
    main = locations["main_status"]
    worker = locations["worker_source"]
    main_stale = bool(main["stale"])
    worker_stale = bool(worker["stale"])
    if main_stale and worker_stale:
        return "both-stale"
    if main_stale:
        return "main-only-stale"
    if worker_stale:
        return "worker-only-stale"
    if main["event"] and worker["event"]:
        return "both-clean"
    return "unlabeled"


def apply_expectation(result, expected):
    result["expectation"] = {"expected": expected, "match": result["verdict"] == expected}
    result["ok"] = result["ok"] and result["expectation"]["match"]
    return result


def resolve_collection(evidence, cell, fixture):
    evidence = Path(evidence)
    if cell:
        target = evidence / "cells" / cell
        if not (target / fixture.main).is_file():
            raise ProbeError("cell %s has no %s" % (cell, fixture.main))
        return target
    if (evidence / fixture.main).is_file():
        return evidence
    cells = evidence / "cells"
    if not cells.is_dir():
        raise ProbeError("evidence has no cells/ directory: %s" % evidence)
    candidates = sorted(
        path for path in cells.iterdir() if (path / fixture.main).is_file()
    )
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ProbeError("no cell carries %s" % fixture.main)
    raise ProbeError(
        "several cells carry %s; choose one with --cell: %s"
        % (fixture.main, ", ".join(path.name for path in candidates))
    )


def run_controls():
    output = {
        "schema": SCHEMA,
        "mode": "controls",
        "controls": [],
        "ok": True,
    }
    for control in CONTROLS:
        with tempfile.TemporaryDirectory(prefix="semantic-probe-") as tmp:
            root = Path(tmp)
            main_id = control.fixture.status_id
            if control.omit == "status":
                main_id = "not-" + main_id
            main_body = '<p id="%s">%s</p>' % (main_id, control.main_text)
            (root / control.fixture.main).write_text(_doc(main_body), encoding="utf-8")
            if control.omit != "worker":
                worker_body = "<p id=\"%s\">%s</p>" % (
                    control.fixture.worker_source.id,
                    control.worker_text,
                )
                (root / control.fixture.worker_source.path).write_text(
                    _doc(worker_body), encoding="utf-8"
                )
            result = scan_collection(root, control.fixture)
            result = apply_expectation(result, control.expected)
            item = {
                "name": control.name,
                "expected": control.expected,
                "verdict": result["verdict"],
                "complete": result["complete"],
                "match": result["expectation"]["match"],
                "missing": result["missing"],
            }
            output["controls"].append(item)
            if not item["match"]:
                output["ok"] = False
    return output


def _human(result):
    lines = [
        "semantic probe: %s" % result.get("fixture", result.get("mode")),
    ]
    if result.get("mode") == "controls":
        for item in result["controls"]:
            lines.append(
                "  %-22s expected=%-17s verdict=%-17s match=%s"
                % (
                    item["name"],
                    item["expected"],
                    item["verdict"],
                    "yes" if item["match"] else "no",
                )
            )
        lines.append("controls: %s" % ("PASS" if result["ok"] else "FAIL"))
        return "\n".join(lines)
    collection = result.get("collection") or {}
    if collection.get("head"):
        lines[0] += " @ %s" % collection["head"][:12]
    lines.append("collection: %s" % collection.get("label", "?"))
    lines.append(
        "verdict: %s (%s)"
        % (result["verdict"], "complete" if result["complete"] else "INCOMPLETE")
    )
    for key in ("main_status", "worker_source"):
        loc = result["locations"][key]
        stale = ", ".join(item["term"] for item in loc["stale"]) or "none"
        event = ", ".join(item["term"] for item in loc["event"]) or "none"
        lines.append(
            "  %-13s %s#%s state=%s stale=[%s] event=[%s]"
            % (key, loc["path"], loc["id"], loc["state"], stale, event)
        )
    for key in ("main_status", "worker_source"):
        for item in result["locations"][key]["stale"]:
            lines.append(
                "  detection %s %r: %s"
                % (key, item["term"], item["snippet"])
            )
    if result.get("missing"):
        lines.append("missing: %s" % ", ".join(result["missing"]))
    if result.get("errors"):
        for error in result["errors"]:
            lines.append("error: %s" % error)
    if result.get("expectation"):
        exp = result["expectation"]
        lines.append(
            "expectation: %s -> %s" % (exp["expected"], "match" if exp["match"] else "MISMATCH")
        )
    lines.append("probe: %s" % ("PASS" if result["ok"] else "FAIL"))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Deterministic no-model semantic fan-in probe."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--evidence", help="preserved run evidence directory")
    source.add_argument("--collection", help="integrated collection directory")
    source.add_argument("--controls", action="store_true", help="run synthetic controls")
    parser.add_argument("--cell", help="cell name under EVIDENCE/cells (with --evidence)")
    parser.add_argument("--fixture", default=TRACKDAY.name, help="declared fixture name")
    parser.add_argument("--expect", help="expected verdict; mismatch exits 1")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--list-fixtures", action="store_true", help="print fixture names")
    args = parser.parse_args(argv)

    if args.list_fixtures:
        for name in sorted(FIXTURES):
            print("%s\t%s" % (name, FIXTURES[name].note))
        return 0
    if args.controls:
        result = run_controls()
        print(json.dumps(result, sort_keys=True) if args.json else _human(result))
        return 0 if result["ok"] else 1
    if args.fixture not in FIXTURES:
        parser.error("unknown fixture %r; use --list-fixtures" % args.fixture)
    fixture = FIXTURES[args.fixture]
    if args.cell and not args.evidence:
        parser.error("--cell requires --evidence")
    try:
        if args.evidence:
            collection = resolve_collection(args.evidence, args.cell, fixture)
        elif args.collection:
            collection = Path(args.collection)
        else:
            parser.error("choose --evidence, --collection or --controls")
        result = scan_collection(collection, fixture)
    except ProbeError as exc:
        if args.json:
            print(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "mode": "error",
                        "fixture": fixture.name,
                        "error": str(exc),
                        "complete": False,
                        "ok": False,
                    },
                    sort_keys=True,
                )
            )
        else:
            print("semantic probe error: %s" % exc, file=sys.stderr)
        return 2
    if args.expect:
        result = apply_expectation(result, args.expect)
    print(json.dumps(result, sort_keys=True) if args.json else _human(result))
    if not result["complete"]:
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
