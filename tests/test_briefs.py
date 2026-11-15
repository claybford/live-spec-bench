"""briefs.py session_done (dl-completion). Pure files, no git, no model."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


# ------------------------------------------------ bench driver (dl-completion)

class BenchDriver(unittest.TestCase):
    """bench/briefs.py session_done, which driver.sh's tdone and verify-route
    both call: a session is done when its transcript's final part is text
    (trailing step-finish markers ignored) and the runner's end-of-session
    HEAD stamp exists. Pure files, no git, no model (dl-completion)."""

    BRIEFS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'briefs.py')

    def done(self, ev, name):
        return subprocess.run([sys.executable, self.BRIEFS, 'done', ev, name]).returncode

    def case(self, ev, name, parts, stamp=True):
        os.makedirs(os.path.join(ev, 'transcripts'), exist_ok=True)
        os.makedirs(os.path.join(ev, 'metrics'), exist_ok=True)
        with open(os.path.join(ev, 'transcripts', name + '.jsonl'), 'w') as f:
            for p in parts:
                f.write(json.dumps({'type': p, 'x': 1}) + '\n')
        if stamp:
            Path(ev, 'metrics', name + '.head').write_text('abc123\n')

    def test_done_only_with_final_text_and_a_stamp(self):
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        self.case(ev, 'ok', ['step_start', 'tool_use', 'text', 'step_finish'])
        self.assertEqual(self.done(ev, 'ok'), 0)
        self.case(ev, 'cut-tool', ['step_start', 'text', 'tool_use'])
        self.assertEqual(self.done(ev, 'cut-tool'), 1)
        self.case(ev, 'cut-step', ['text', 'step_finish', 'step_start'])
        self.assertEqual(self.done(ev, 'cut-step'), 1)
        self.case(ev, 'err', ['text', 'error'])
        self.assertEqual(self.done(ev, 'err'), 1)
        self.case(ev, 'nostamp', ['text', 'step_finish'], stamp=False)
        self.assertEqual(self.done(ev, 'nostamp'), 1)
        self.assertEqual(self.done(ev, 'absent'), 1)

    def test_driver_delegates_tdone_to_briefs(self):
        driver = Path(os.path.dirname(self.BRIEFS), 'driver.sh').read_text()
        self.assertRegex(driver, r'tdone\(\) \{ python3 "\$HERE/briefs.py" done')   # one implementation

    def test_wired_ignores_the_seeds_escaped_example(self):
        """watch-w1grep: eligibility counts real edges, not text inside <code>."""
        sys.path.insert(0, os.path.dirname(self.BRIEFS))
        import briefs
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        spec = Path(ev, 'spec.html')
        spec.write_text('<p id="x">x</p><code>&lt;a rel="depends-on" href="#x"&gt;x&lt;/a&gt;</code>')
        self.assertFalse(briefs.wired(ev))
        spec.write_text('<p id="y">y</p><p id="x">see <a rel="depends-on" href="#y">y</a></p>')
        self.assertTrue(briefs.wired(ev))

    def test_skeleton_lists_sessions_without_paths(self):
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        self.case(ev, 'ae86-1-O1', ['text'])
        Path(ev, 'metrics', 'ae86-1-O1.json').write_text(json.dumps({'sessions': [{'cost': 0.0123}]}))
        out = os.path.join(ev, 'skeleton.html')
        r = subprocess.run([sys.executable, self.BRIEFS, 'skeleton', ev, out], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        html_ = Path(out).read_text()
        self.assertIn('<td>ae86-1</td><td>O1</td><td>done</td>', html_)
        self.assertIn('0.012', html_)
        self.assertIn('<td>C12</td>', html_)
        self.assertNotIn(ev, html_)                              # no evidence paths leak

    def test_probe_registry_is_method_only(self):
        """dl-probe: P1/P2 are method slots; a baseline has no spec to plant in."""
        plan = lambda *a: subprocess.run([sys.executable, self.BRIEFS, 'plan', *a],
                                         capture_output=True, text=True).stdout
        method = [l.split('\t')[0] for l in plan('ae86', 'probe').splitlines()]
        self.assertEqual(method, ['P1', 'P2'])
        self.assertEqual(plan('ae86', 'probe', 'baseline'), '')
        self.assertIn('probe_plant', plan('ae86', 'probe'))
        self.assertIn('probe_clean', plan('ae86', 'probe'))

    def test_verify_route_probe_phase(self):
        """verify-route reads the phase it is given: probe slots are delivered
        and complete, with no W1/held-out skip path."""
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        sys.path.insert(0, os.path.dirname(self.BRIEFS))
        import briefs
        os.makedirs(os.path.join(ev, 'briefs-used'))
        os.makedirs(os.path.join(ev, 'cells', 'ae86-1'))
        for tag, _fname, _h, _c, body in briefs.entries('ae86', 'probe', 'method'):
            Path(ev, 'briefs-used', 'ae86-1-%s.txt' % tag).write_text(body)
            self.case(ev, 'ae86-1-' + tag, ['text'])
        r = subprocess.run([sys.executable, self.BRIEFS, 'verify-route', ev, 'ae86-1',
                            'ae86', 'method', 'probe'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        os.remove(os.path.join(ev, 'briefs-used', 'ae86-1-P2.txt'))
        r = subprocess.run([sys.executable, self.BRIEFS, 'verify-route', ev, 'ae86-1',
                            'ae86', 'method', 'probe'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn('P2: no delivered brief', r.stderr)

    def test_emit_all_covers_every_registry_file(self):
        """watch-probebriefs: emit-all must write every file plan can route, the
        probe slots included — a probe run's first slot died on a missing brief."""
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        d = os.path.join(ev, 'briefs')
        r = subprocess.run([sys.executable, self.BRIEFS, 'emit-all', d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sys.path.insert(0, os.path.dirname(self.BRIEFS))
        import briefs
        for subject in briefs.SUBJECTS:
            for phase in briefs.PHASES:
                for arm in briefs.ARMS:
                    for _tag, fname, _hook, _cond, _body in briefs.entries(subject, phase, arm):
                        self.assertTrue(os.path.exists(os.path.join(d, fname)),
                                        f'{subject}/{phase}/{arm}: {fname} not emitted')
        self.assertIn('ae86-P1.txt', os.listdir(d))
        self.assertIn('factorytax-P2.txt', os.listdir(d))

    def test_probe_report_has_time_to_correct_commit(self):
        """G7: acceptable and all-MET commits are not collapsed into session totals."""
        sys.path.insert(0, os.path.dirname(self.BRIEFS))
        import briefs
        h = []
        briefs.probe_completion([{'cell': 'ae86-1', 'tag': 'P1', 'completion': {
            'session_seconds': 200.0,
            'first_acceptable': {'seconds': 180.0, 'tokens': 5000},
            'first_strict': None,
            'survived': False,
        }}], h)
        html_ = ''.join(h)
        self.assertIn('Time to correct commit (G7)', html_)
        self.assertIn('180.0 / 5,000', html_)
        self.assertIn('never', html_)
        self.assertIn('<td>no</td>', html_)

    def test_registry_has_two_arms_and_held_out_slots(self):
        """dl-baseline, dl-heldout: the method arm's briefs are byte-pinned;
        the baseline arm gets its own inst brief and no tool-bound slots; held-out
        slots are in both arms and skipped by verify-route when logged so."""
        plan = lambda *a: subprocess.run([sys.executable, self.BRIEFS, 'plan', *a],
                                         capture_output=True, text=True).stdout
        method = [l.split('\t')[0] for l in plan('ae86', 'deck').splitlines()]
        base = [l.split('\t')[0] for l in plan('ae86', 'deck', 'baseline').splitlines()]
        self.assertEqual(method, ['O1', 'O2', 'O3', 'O3b', 'O4', 'O5', 'O6', 'O7', 'O8', 'O9', 'O10', 'W1'])
        self.assertEqual(base, ['O1', 'O2', 'O3', 'O3b', 'O4', 'O5', 'O6', 'O8', 'O9', 'O10'])
        self.assertIn('inst-base-factorytax.txt', plan('factorytax', 'inst', 'baseline'))
        self.assertIn('inst-factorytax.txt', plan('factorytax', 'inst'))
        heldout = [l for l in plan('factorytax', 'deck').splitlines() if l.endswith('heldout')]
        self.assertEqual([l.split('\t')[0] for l in heldout], ['O9', 'O10'])
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        # verify-route: a held-out slot logged as skipped passes; a missing one fails
        sys.path.insert(0, os.path.dirname(self.BRIEFS))
        import briefs
        os.makedirs(os.path.join(ev, 'briefs-used')); os.makedirs(os.path.join(ev, 'cells', 'ae86-base-1'))
        for tag, fname, _h, cond, body in briefs.entries('ae86', 'deck', 'baseline'):
            if cond == 'heldout':
                continue
            Path(ev, 'briefs-used', f'ae86-base-1-{tag}.txt').write_text(body)
            self.case(ev, f'ae86-base-1-{tag}', ['text'])
        r = subprocess.run([sys.executable, self.BRIEFS, 'verify-route', ev, 'ae86-base-1', 'ae86', 'baseline'],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1); self.assertIn('O9 neither delivered nor logged', r.stderr)
        Path(ev, 'driver-progress.log').write_text('ae86-base-1 O9 skipped (held out)\nae86-base-1 O10 skipped (held out)\n')
        r = subprocess.run([sys.executable, self.BRIEFS, 'verify-route', ev, 'ae86-base-1', 'ae86', 'baseline'],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_skeleton_counts_neighbor_answers_by_target_kind(self):
        """watch-headnbr's measurement: neighbor items paired with their answer,
        split by whether the neighbor id is a heading in the cell's spec."""
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        os.makedirs(os.path.join(ev, 'cells', 'ae86-1'))
        Path(ev, 'cells', 'ae86-1', 'spec.html').write_text('<h2 id="regimes">R</h2><p id="claim">c</p>')
        lines = ['ITEM 3 of 5 [neighbor] neighbor spec.html#regimes', 'python3 lspec.py reconcile --tick ab12 --answer holds',
                 'ITEM 4 of 5 [neighbor] neighbor spec.html#claim', 'python3 lspec.py reconcile --tick cd34 --answer holds',
                 'ITEM 5 of 5 [neighbor] neighbor spec.html#regimes', 'edited the file instead']
        self.case(ev, 'ae86-1-O2', ['text'])
        with open(os.path.join(ev, 'transcripts', 'ae86-1-O2.jsonl'), 'w') as f:
            for l in lines:
                f.write(json.dumps({'type': 'text', 'part': {'text': l}}) + '\n')
            f.write(json.dumps({'type': 'text'}) + '\n')
        Path(ev, 'metrics', 'ae86-1-O2.json').write_text(json.dumps({'sessions': []}))
        out = os.path.join(ev, 'skeleton.html')
        r = subprocess.run([sys.executable, self.BRIEFS, 'skeleton', ev, out], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        html_ = Path(out).read_text()
        self.assertIn('<td>ae86-1</td><td>1 / 1</td><td>1 / 0</td>', html_)
        self.assertIn('<td>F5</td>', html_)
        self.assertIn('Scored by:', html_)

    def test_skeleton_counts_commits_not_body_lines(self):
        """A multi-line commit body must not inflate the per-cell commit count:
        the log is one record per commit, not one line per body line."""
        ev = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        repo = Path(ev, 'cells', 'ae86-1'); repo.mkdir(parents=True)

        def git(*a):
            subprocess.run(['git', '-C', str(repo), '-c', 'user.email=b@l', '-c', 'user.name=b', *a],
                           check=True, capture_output=True)

        git('init', '-q')
        Path(repo, 'f').write_text('x'); git('add', '-A'); git('commit', '-qm', 'baseline: subject')
        for i in range(2):
            Path(repo, 'f').write_text(f'x{i}'); git('add', '-A')
            git('commit', '-qm', f'docs: change {i}', '-m', 'Reconciled: checklist ab12\nbody line\nbody line')
        self.case(ev, 'ae86-1-O1', ['text'])
        Path(ev, 'metrics', 'ae86-1-O1.json').write_text(json.dumps({'sessions': [{'cost': 0.01}]}))
        out = os.path.join(ev, 'skeleton.html')
        r = subprocess.run([sys.executable, self.BRIEFS, 'skeleton', ev, out], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('<td>ae86-1</td><td>O1</td><td>done</td><td>2</td><td>2</td>', Path(out).read_text())
