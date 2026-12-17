"""Chip notes: the crystal / batch, the exfoliation and anything else worth knowing about a chip later.

The original scan program asks for these beside the scan, one chip at a time, fills each chip's boxes in from the chip
before, and saves them as ``<chip>_notes.json`` next to the chip's data (``flakeid.scope.scan.save_chip_notes``).  Same
fields and file format here; the chip is the sample group of the project.  Notes are free text: nothing reads them.
"""
import time

FIELDS = (("batch", "Crystal / batch"), ("exfoliation", "Exfoliation (tape, temperature, method, date)"),
          ("notes", "Other comments"))
LIMIT = 2000


def get(project, group):
    """The saved notes of a chip ({} if none)."""
    return dict((project.data.get("chip_notes") or {}).get((group or "").strip(), {}))


def previous(project, group):
    """What to suggest for a chip with no notes yet: the most recently saved notes of another chip (the original's rule)."""
    own = (group or "").strip()
    others = [v for k, v in (project.data.get("chip_notes") or {}).items() if k != own]
    return dict(max(others, key=lambda v: v.get("saved", ""))) if others else {}


def save(project, group, notes):
    """Store the chip's notes (strings, trimmed); returns the record as written."""
    group = (group or "").strip()
    if not group:
        raise ValueError("Give the sample / chip group first")
    record = {}
    for key, _ in FIELDS:
        value = notes.get(key, "")
        if not isinstance(value, str):
            raise ValueError("Chip notes are text")
        if len(value) > LIMIT:
            raise ValueError("Chip notes are limited to %d characters per field" % LIMIT)
        record[key] = value.strip()
    record.update(chip=group, saved=time.strftime("%Y-%m-%d %H:%M:%S"))
    if not any(record[k] for k, _ in FIELDS):
        # empty boxes clear the notes instead of storing an empty record
        (project.data.get("chip_notes") or {}).pop(group, None)
        return {}
    project.data.setdefault("chip_notes", {})[group] = record
    return record
