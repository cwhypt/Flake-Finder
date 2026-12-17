"""Keyboard browsing of the exported viewer (the original viewer's arrow / L / digit keys), run under node."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from flakeid.manual.resultexport import NAVIGATION_JS

FLAKES = [
    dict(id='a', photos=[dict(ownership='overview'), dict(ownership='confirmed'), dict(ownership='pending')]),
    dict(id='b', photos=[dict(ownership='overview')]),
    dict(id='c', photos=[dict(ownership='overview'), dict(ownership='rejected'), dict(ownership='confirmed')]),
]
CASES = [
    # (state, key, expected)
    (dict(flake=0, photo=1), 'ArrowRight', dict(flake=1, photo=0)),
    (dict(flake=1, photo=0), 'ArrowRight', dict(flake=2, photo=2)),     # opens the confirmed photograph
    (dict(flake=2, photo=2), 'ArrowRight', None),                       # no wrap
    (dict(flake=0, photo=0), 'ArrowLeft', None),
    (dict(flake=2, photo=2), 'ArrowUp', dict(flake=1, photo=0)),
    (dict(flake=0, photo=1), 'l', dict(flake=0, photo=0)),              # high -> low
    (dict(flake=0, photo=0), 'L', dict(flake=0, photo=1)),              # low -> high
    (dict(flake=1, photo=0), 'l', None),                                # nothing to swap with
    (dict(flake=2, photo=2), 'l', dict(flake=2, photo=0)),
    (dict(flake=0, photo=0), '3', dict(flake=0, photo=2)),
    (dict(flake=0, photo=0), '4', None),
    (dict(flake=0, photo=0), 'x', None),
]


class BrowseTests(unittest.TestCase):
    def test_python_browsing_follows_the_same_rules_as_the_exported_viewer(self):
        from flakeid.manual.catalogue import browse
        for state, key, expected in CASES:
            self.assertEqual(browse(FLAKES, state, key), expected, (state, key))
        self.assertIsNone(browse([], dict(flake=0, photo=0), 'ArrowRight'))


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class ViewerKeyTests(unittest.TestCase):
    def test_navigation_matches_the_original_viewer_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'run.js'
            script.write_text(NAVIGATION_JS + '\nconst flakes=%s;\nconst out=%s.map(c=>navigate(flakes,c[0],c[1]));\nconsole.log(JSON.stringify(out));'
                              % (json.dumps(FLAKES), json.dumps([[c[0], c[1]] for c in CASES])), encoding='utf8')
            out = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout), [c[2] for c in CASES])



if __name__ == '__main__':
    unittest.main()
