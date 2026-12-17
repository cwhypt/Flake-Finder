"""The exported viewer's keyboard browsing in a real browser (skipped without Playwright and a Chrome / Chromium)."""
import functools
import http.server
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:                                        # pragma: no cover
    sync_playwright = None

BROWSER = next((p for p in (shutil.which(n) for n in ('google-chrome', 'chromium', 'chromium-browser')) if p), None)


@unittest.skipUnless(sync_playwright and BROWSER, 'needs playwright and a Chrome / Chromium')
class ViewerBrowserTests(unittest.TestCase):
    def test_keys_switch_flake_and_photo_and_raise_no_script_errors(self):
        from flakeid.manual import demo
        from flakeid.manual.resultexport import export
        with tempfile.TemporaryDirectory() as folder:
            project = demo.create(Path(folder) / 'demo')
            for image in project.data['images']:
                association = image.get('flake_association')
                if association and association.get('status') == 'pending':
                    association['status'] = 'confirmed'
            low = next(i for i in project.data['images'] if i['settings']['objective'] == '10x')
            project.add_region(low['id'], 'candidate', [20, 20, 60, 60])     # a second flake, overview only
            out = Path(folder) / 'report'
            export(project, out)
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
            handler.log_message = lambda *a, **k: None
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            errors = []
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(executable_path=BROWSER, args=['--no-sandbox'])
                    page = browser.new_page(viewport={'width': 1300, 'height': 850})
                    page.on('pageerror', lambda e: errors.append(str(e)))
                    page.goto('http://127.0.0.1:%d/viewer.html' % server.server_address[1])
                    page.wait_for_timeout(1200)
                    flakes = page.evaluate('window.FLAKE_REPORT_FLAKES')
                    self.assertEqual(len(flakes), 2)
                    first = flakes[0]['photos']
                    low_id = next(x['image_id'] for x in first if x['ownership'] == 'overview')
                    high_id = next(x['image_id'] for x in first if x['ownership'] == 'confirmed')
                    shown = lambda: page.evaluate("document.getElementById('image').value")
                    press = lambda key: (page.keyboard.press(key), page.wait_for_timeout(400))
                    press('l')                                  # from wherever it opened: the other view of flake 1
                    first_view = shown()
                    self.assertIn(first_view, (low_id, high_id))
                    press('l')
                    self.assertNotEqual(shown(), first_view)
                    press('1'); self.assertEqual(shown(), first[0]['image_id'])
                    press('2'); self.assertEqual(shown(), first[1]['image_id'])
                    press('ArrowRight')                         # flake 2 has only its overview
                    self.assertEqual(shown(), flakes[1]['photos'][0]['image_id'])
                    press('ArrowRight')                         # no wrap
                    self.assertEqual(shown(), flakes[1]['photos'][0]['image_id'])
                    press('ArrowLeft')                          # back on flake 1: its confirmed photograph first
                    self.assertEqual(shown(), high_id)
                    browser.close()
            finally:
                server.shutdown()
            self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
