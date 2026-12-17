"""tkinter is optional for the tests: the logic tests must import and run on a machine without it (a server, CI), the
tests of the windows are skipped there.  Use `from tkhelper import tk, HAVE_TK, require_tk`."""
try:
    import tkinter as tk
    HAVE_TK = True
except ImportError:                                           # no Tk build installed
    HAVE_TK = False

    class tk:                                                 # (only what the tests touch before require_tk)
        class TclError(Exception):
            pass

        @staticmethod
        def Tk():
            raise tk.TclError('tkinter is not installed')


def require_tk(test):
    """Skip the calling test when tkinter is not installed (call it before importing a window module)."""
    if not HAVE_TK:
        test.skipTest('tkinter is not installed')
