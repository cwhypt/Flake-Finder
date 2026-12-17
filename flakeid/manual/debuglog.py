"""Debug recording for tuning on the real microscope: an event log plus as many frames as the disk budget allows.

Nothing here changes what the programme does; it only writes next to the project, in
`<project>_debug/<session>/`:
  meta.json        versions, project path, start time
  events.jsonl     one JSON object per line (`kind`, seconds since start, wall time, details)
  frames/          live frames (JPEG, full size) with the reason they were kept; named in `frame` events
  snapshots/       project JSON copies at chosen moments (window opened, after each capture)
`debugreplay` re-runs the live locator on the saved frames.
"""
from pathlib import Path
import json
import platform
import queue
import threading
import time

import cv2
import numpy as np

DEFAULT_BUDGET = 6 * 1024 ** 3          # bytes of frames/snapshots; events keep being written after this


def plain(value):
    """JSON-safe copy (numpy numbers and arrays, paths, tuples)."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [plain(v) for v in value]
    if isinstance(value, np.ndarray):
        return plain(value.tolist())
    if isinstance(value, np.generic):
        return plain(value.item())
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and (value != value or value in (float('inf'), float('-inf'))):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


class DebugRecorder:
    def __init__(self, root, project_path=None, budget=DEFAULT_BUDGET, clock=time.monotonic):
        self.clock, self.started = clock, clock()
        self.budget, self.used = budget, 0
        self.lock = threading.Lock()
        self.folder = Path(root) / time.strftime('%Y%m%d-%H%M%S')
        suffix = 1
        while self.folder.exists():
            suffix += 1
            self.folder = Path(root) / (time.strftime('%Y%m%d-%H%M%S') + '-%d' % suffix)
        (self.folder / 'frames').mkdir(parents=True)
        (self.folder / 'snapshots').mkdir()
        self.count, self.frames, self.skipped, self.dropped = 0, 0, 0, 0
        self.pending = queue.Queue(maxsize=8)       # frames waiting for the writer thread (encoding is slow on old PCs)
        self.writer = threading.Thread(target=self.write_frames, daemon=True)
        self.writer.start()
        self.last = {}
        self.stream = (self.folder / 'events.jsonl').open('a', encoding='utf-8')
        info = dict(started=time.strftime('%Y-%m-%dT%H:%M:%S'), project=str(project_path) if project_path else None,
                    opencv=cv2.__version__, numpy=np.__version__, python=platform.python_version(),
                    platform=platform.platform(), budget_bytes=budget)
        (self.folder / 'meta.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        self.event('debug_start', **info)

    def event(self, kind, **data):
        row = dict(kind=kind, t=round(self.clock() - self.started, 3), time=time.strftime('%H:%M:%S'), **plain(data))
        line = json.dumps(row, ensure_ascii=False) + '\n'
        with self.lock:
            if self.stream is None:
                return
            self.stream.write(line)
            self.stream.flush()
            self.count += 1

    def due(self, key, seconds):
        """True at most once per `seconds` for this key (used to thin out periodic frames)."""
        now = self.clock()
        with self.lock:
            if now - self.last.get(key, -1e9) < seconds:
                return False
            self.last[key] = now
            return True

    def frame(self, image, reason, **data):
        """Keep a frame (BGR uint8, not modified afterwards) as JPEG.  Encoding and writing happen on a writer thread, so
        the live view never waits for the disk; returns the relative name, or None when over budget or the writer is busy."""
        with self.lock:
            if self.stream is None:
                return None
            if self.used >= self.budget:
                self.skipped += 1
                return None
            self.frames += 1
            name = 'frames/%05d_%s.jpg' % (self.frames, ''.join(c if c.isalnum() or c in '-_' else '_' for c in reason))
        try:
            self.pending.put_nowait((name, image, reason, data))
        except queue.Full:
            with self.lock:
                self.dropped += 1
            return None
        return name

    def write_frames(self):
        while True:
            job = self.pending.get()
            try:
                if job is None:
                    return
                name, image, reason, data = job
                ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 92])
                if not ok:
                    continue
                (self.folder / name).write_bytes(encoded.tobytes())
                with self.lock:
                    self.used += len(encoded)
                self.event('frame', file=name, reason=reason, shape=list(image.shape), **data)
            except Exception as exc:        # the log must survive a full disk or a bad frame
                try:
                    self.event('debug_error', error=repr(exc))
                except Exception:
                    pass
            finally:
                self.pending.task_done()

    def flush(self):
        """Wait until every queued frame is on disk."""
        self.pending.join()

    def snapshot(self, name, data):
        """Copy of project data (or any JSON-able dict) under snapshots/."""
        payload = json.dumps(plain(data), ensure_ascii=False)
        with self.lock:
            if self.stream is None or self.used + len(payload) > self.budget:
                self.skipped += 1
                return None
            self.used += len(payload)
        path = self.folder / 'snapshots' / ('%s_%s.json' % (time.strftime('%H%M%S'), name))
        try:
            path.write_text(payload, encoding='utf-8')
        except OSError as exc:
            self.event('debug_error', error=str(exc))
            return None
        self.event('snapshot', file=path.name)
        return path.name

    def write_summary(self):
        summary = dict(events=self.count, frames=self.frames, frames_skipped_over_budget=self.skipped,
                       frames_dropped_writer_busy=self.dropped, bytes=self.used)
        (self.folder / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
        return summary

    def close(self):
        self.flush()
        self.pending.put(None)
        self.writer.join(timeout=10)
        self.event('debug_end', events=self.count, frames=self.frames, bytes=self.used)
        with self.lock:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
        self.write_summary()
