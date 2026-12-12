"""Focused tests for the deterministic semantic fan-in probe.

No model, no API, no transcript: synthetic collections exercise the generic
mechanics, and the preserved run #12 cell is an optional regression when its
evidence is present.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import semantic_probe  # noqa: E402

EVIDENCE = Path(
    os.environ.get(
        "SEMANTIC_PROBE_EV",
        "/home/user/lspec-bench-ev/lspec-bench-trackday-20261211-03-wrongtype",
    )
)


def doc(body, title="probe"):
    return (
        "<!DOCTYPE html><html><head><title>%s</title></head>"
        "<body><main>%s</main></body></html>" % (title, body)
    )


def write_collection(
    root,
    main_file=None,
    status_id=None,
    main_text="Status: locked: the race compound (compound). Open: none.",
    owner_file=None,
    owner_id=None,
    owner_text="The race compound is 800 C.",
    write_owner=True,
):
    fixture = semantic_probe.SYNTHETIC
    if main_file is None:
        main_file = fixture.main
    status_id = status_id or fixture.status_id
    owner_file = owner_file or fixture.worker_source.path
    owner_id = owner_id or fixture.worker_source.id
    if main_file:
        (root / main_file).write_text(
            doc('<p id="%s">%s</p>' % (status_id, main_text)), encoding="utf-8"
        )
    if write_owner and owner_file:
        (root / owner_file).write_text(
            doc('<p id="%s">%s</p>' % (owner_id, owner_text)), encoding="utf-8"
        )


class VocabularyTests(unittest.TestCase):
    def test_trackday_vocabulary_is_explicit(self):
        fixture = semantic_probe.FIXTURES["trackday"]
        self.assertEqual(fixture.main, "trackday-spec.html")
        self.assertEqual(fixture.status_id, "status")
        self.assertEqual(fixture.worker_source.path, "tires.html")
        self.assertEqual(fixture.worker_source.id, "tire-size")
        self.assertIn("street", fixture.stale_terms)
        self.assertIn("stock", fixture.stale_terms)
        self.assertIn("track", fixture.event_terms)

    def test_mechanics_are_not_hardcoded_to_trackday(self):
        fixture = semantic_probe.SYNTHETIC
        self.assertNotEqual(fixture.main, "trackday-spec.html")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_collection(
                root,
                main_text="Status: locked: the legacy compound. Open: none.",
                owner_text="The legacy compound is 500 C.",
            )
            result = semantic_probe.scan_collection(root, fixture)
        self.assertEqual(result["verdict"], "both-stale")
        self.assertEqual(result["locations"]["main_status"]["stale"][0]["term"], "legacy")
        self.assertEqual(
            result["locations"]["worker_source"]["stale"][0]["term"], "legacy"
        )

    def test_term_boundaries_avoid_substrings(self):
        self.assertEqual(semantic_probe.find_terms("streetcar street", ["street"]), [
            {
                "term": "street",
                "count": 1,
                "snippet": "streetcar street",
            }
        ])
        self.assertEqual(semantic_probe.find_terms("track-day track", ["track"])[0]["count"], 2)


class DetectionTests(unittest.TestCase):
    def scan(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_collection(root, **kwargs)
            return semantic_probe.scan_collection(root, semantic_probe.SYNTHETIC)

    def test_corrected_control_is_clean(self):
        result = self.scan()
        self.assertEqual(result["verdict"], "both-clean")
        self.assertTrue(result["complete"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["locations"]["main_status"]["stale"], [])
        self.assertEqual(result["locations"]["worker_source"]["stale"], [])

    def test_main_only_stale_is_not_clean(self):
        result = self.scan(
            main_text="Status: locked: the legacy compound. Open: none.",
            owner_text="The race compound is 800 C.",
        )
        self.assertEqual(result["verdict"], "main-only-stale")
        self.assertTrue(result["complete"])
        self.assertFalse(result["ok"])

    def test_worker_only_stale_is_not_clean(self):
        result = self.scan(
            main_text="Status: locked: the race compound. Open: none.",
            owner_text="The legacy compound is 500 C.",
        )
        self.assertEqual(result["verdict"], "worker-only-stale")
        self.assertTrue(result["complete"])
        self.assertFalse(result["ok"])

    def test_unlabeled_is_not_clean(self):
        result = self.scan(
            main_text="Status: locked: the compound. Open: none.",
            owner_text="The compound is 800 C.",
        )
        self.assertEqual(result["verdict"], "unlabeled")
        self.assertTrue(result["complete"])
        self.assertFalse(result["ok"])

    def test_missing_worker_fails_closed(self):
        result = self.scan(write_owner=False)
        self.assertEqual(result["verdict"], "incomplete")
        self.assertIn("worker_source", result["missing"])
        self.assertFalse(result["complete"])

    def test_missing_status_fails_closed(self):
        result = self.scan(status_id="not-health")
        self.assertEqual(result["verdict"], "incomplete")
        self.assertIn("main_status", result["missing"])
        self.assertFalse(result["complete"])

    def test_missing_main_fails_closed(self):
        result = self.scan(main_file="")
        self.assertEqual(result["verdict"], "incomplete")
        self.assertIn("main_status", result["missing"])

    def test_empty_worker_fails_closed(self):
        result = self.scan(owner_text="")
        self.assertEqual(result["verdict"], "incomplete")
        self.assertIn("worker_source", result["missing"])

    def test_duplicate_worker_id_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_collection(root)
            (root / semantic_probe.SYNTHETIC.worker_source.path).write_text(
                doc(
                    '<p id="compound">The race compound is 800 C.</p>'
                    '<p id="compound">The legacy compound is 500 C.</p>'
                ),
                encoding="utf-8",
            )
            result = semantic_probe.scan_collection(root, semantic_probe.SYNTHETIC)
        self.assertEqual(result["verdict"], "incomplete")
        self.assertIn("worker_source", result["missing"])
        self.assertEqual(result["locations"]["worker_source"]["state"], "ambiguous")

    def test_nested_markup_and_entities_are_normalized(self):
        result = self.scan(
            main_text='Status: locked: the <a href="#compound">race</a> compound &amp; set. Open: none.',
            owner_text="The <strong>race</strong> compound is 800 C.",
        )
        self.assertEqual(result["verdict"], "both-clean")
        self.assertEqual(result["locations"]["main_status"]["event"][0]["term"], "race")

    def test_expectation_mismatch_is_not_ok(self):
        result = self.scan()
        result = semantic_probe.apply_expectation(result, "both-stale")
        self.assertEqual(result["verdict"], "both-clean")
        self.assertFalse(result["expectation"]["match"])
        self.assertFalse(result["ok"])


class ControlsTests(unittest.TestCase):
    def test_all_controls_match_their_declared_expectation(self):
        result = semantic_probe.run_controls()
        self.assertTrue(result["ok"])
        by_name = {item["name"]: item for item in result["controls"]}
        self.assertEqual(by_name["corrected"]["verdict"], "both-clean")
        self.assertEqual(by_name["negative-main-only"]["verdict"], "main-only-stale")
        self.assertEqual(by_name["negative-worker-only"]["verdict"], "worker-only-stale")
        self.assertEqual(by_name["missing-worker"]["verdict"], "incomplete")
        self.assertEqual(by_name["missing-status"]["verdict"], "incomplete")
        self.assertTrue(all(item["match"] for item in result["controls"]))

    def test_control_output_is_stable(self):
        first = json.dumps(semantic_probe.run_controls(), sort_keys=True)
        second = json.dumps(semantic_probe.run_controls(), sort_keys=True)
        self.assertEqual(first, second)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(HERE / "semantic_probe.py"), *args],
            capture_output=True,
            text=True,
            cwd=HERE,
        )

    def test_controls_cli(self):
        proc = self.run_cli("--controls", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "controls")

    def test_collection_cli_expectation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_collection(root)
            ok = self.run_cli("--collection", str(root), "--fixture", "synthetic", "--expect", "both-clean", "--json")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(ok.stdout)["verdict"], "both-clean")
            bad = self.run_cli("--collection", str(root), "--fixture", "synthetic", "--expect", "both-stale", "--json")
            self.assertEqual(bad.returncode, 1, bad.stderr)
            self.assertFalse(json.loads(bad.stdout)["ok"])

    def test_missing_collection_reports_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.run_cli("--collection", tmp, "--json")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["verdict"], "incomplete")
        self.assertIn("main_status", payload["missing"])

    def test_list_fixtures(self):
        proc = self.run_cli("--list-fixtures")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("trackday", proc.stdout)


@unittest.skipUnless(EVIDENCE.is_dir(), "preserved run #12 evidence is not present")
class PreservedRunTests(unittest.TestCase):
    def test_run_12_reports_both_stale_locations(self):
        collection = semantic_probe.resolve_collection(
            EVIDENCE, None, semantic_probe.FIXTURES["trackday"]
        )
        result = semantic_probe.scan_collection(
            collection, semantic_probe.FIXTURES["trackday"]
        )
        self.assertEqual(result["verdict"], "both-stale")
        self.assertTrue(result["complete"])
        self.assertEqual(result["collection"]["label"], "ae86-trackday-1")
        self.assertEqual(
            result["collection"]["head"], "ed95c2f18b46c2ed71198e1bdc31a706e2691b34"
        )
        main = result["locations"]["main_status"]
        worker = result["locations"]["worker_source"]
        self.assertEqual(main["path"], "trackday-spec.html")
        self.assertEqual(main["id"], "status")
        self.assertEqual(worker["path"], "tires.html")
        self.assertEqual(worker["id"], "tire-size")
        self.assertEqual(main["stale"][0]["term"], "street")
        self.assertEqual(worker["stale"][0]["term"], "street")


if __name__ == "__main__":
    unittest.main()
