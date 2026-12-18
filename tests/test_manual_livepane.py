"""Live picture fits late Tk layout, keeps aspect, and distinguishes padding from wafer edges."""
import unittest
from types import SimpleNamespace

import numpy as np

from tkhelper import tk, require_tk


class LivePaneTests(unittest.TestCase):
    def setUp(self):
        require_tk(self)
        from flakeid.manual.cameraui import LivePhotoPane
        self.root = tk.Tk()
        self.root.geometry('850x550')
        self.pane = LivePhotoPane(self.root)
        self.pane.pack(fill='both', expand=True)
        self.frame = np.zeros((1920, 2560, 3), np.uint8)

    def tearDown(self):
        self.root.destroy()

    def load(self):
        self.pane.load(self.frame, 'live', '相机实时画面', seed=(1280, 960),
                       boxes=[[100, 100, 200, 100, 'yellow']])

    def assert_fit(self):
        self.root.update()
        pane = self.pane
        cw, ch = pane.canvas.winfo_width(), pane.canvas.winfo_height()
        w, h = pane.bitmap.width(), pane.bitmap.height()
        self.assertLessEqual(w, cw)
        self.assertLessEqual(h, ch)
        self.assertTrue(abs(w - cw) <= 3 or abs(h - ch) <= 3)
        self.assertAlmostEqual(w / h, 4 / 3, delta=.01)
        x, y = pane.offset
        self.assertLessEqual(abs(x - (cw - w) / 2), 1)
        self.assertLessEqual(abs(y - (ch - h) / 2), 1)
        if x >= 32 or y >= 20:
            self.assertTrue(pane.canvas.find_withtag('outside_image'))

    def test_first_frame_before_layout_resize_and_padding_are_unambiguous(self):
        self.load()  # Canvas is still 1x1: reproduces the original too-small first render.
        self.assert_fit()
        self.root.geometry('1100x500')
        self.assert_fit()
        self.root.geometry('500x800')
        self.assert_fit()
        self.assertTrue(self.pane.canvas.find_withtag('image_boundary'))
        self.assertEqual(self.frame.max(), 0)  # Decorations never reach originals.

    def test_manual_one_to_one_survives_frames_resize_and_fit_can_be_restored(self):
        self.load()
        self.root.update()
        self.pane.render(1)
        self.load()
        self.root.geometry('950x650')
        self.root.update()
        self.assertFalse(self.pane.auto_fit)
        self.assertEqual(self.pane.scale, 1)
        self.pane.zoom(SimpleNamespace(delta=-120))
        self.load()
        self.assertEqual(self.pane.scale, .8)
        self.pane.fit()
        self.assertTrue(self.pane.auto_fit)
        self.assert_fit()
