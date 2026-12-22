"""The layering of flakeid.manual (docs/manual-microscope.md): the core (analysis, screening, localmap, ...) must not
import tkinter or any optional feature (window, batch, demo, ...), so it runs headless and the optional parts can be
dropped without touching it."""
from pathlib import Path
import os
import subprocess
import sys
import unittest

CORE = ('targetlist', 'captureconditions', 'analysis', 'screening', 'detail', 'localmap', 'acquisition', 'catalogue', 'resultexport', 'project',
        'objectives', 'colourcal', 'review', 'config', 'images', 'crossscale', 'chipnotes', 'labelexport', 'photoquality', 'livefocus', 'liveposition')
OPTIONAL = {'batch', 'merges', 'demo', 'guided', 'desktop', 'workbench', 'workspace', 'gui', 'mapworkbench', 'alignment'}
CODE = '''
import importlib, sys
importlib.import_module("flakeid.manual.%s")
loaded = {m.split(".")[-1] for m in sys.modules if m.startswith("flakeid.manual.")}
bad = sorted(m for m in loaded if m.endswith("ui") or m in %r)
print(("tkinter" in sys.modules, bad))
'''


class LayeringTests(unittest.TestCase):
    def test_core_modules_import_neither_tk_nor_optional_features(self):
        root = str(Path(__file__).resolve().parents[1])
        for name in CORE:
            with self.subTest(module=name):
                out = subprocess.run([sys.executable, '-c', CODE % (name, OPTIONAL)], cwd=root, capture_output=True,
                                     text=True, env=dict(PYTHONPATH=root, **{k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}))
                self.assertEqual(out.returncode, 0, out.stderr[-800:])
                self.assertEqual(out.stdout.strip(), "(False, [])")


if __name__ == '__main__':
    unittest.main()
