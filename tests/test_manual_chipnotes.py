from pathlib import Path
import tempfile
import unittest

from flakeid.manual import chipnotes
from flakeid.manual.project import Project
from test_manual import TEST_TMP


class ChipNotesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.project = Project.create(Path(self.temp.name) / 'p.json')

    def tearDown(self):
        self.temp.cleanup()

    def test_notes_round_trip_with_the_originals_fields_and_survive_reload(self):
        record = chipnotes.save(self.project, ' chip 1 ', dict(batch=' HOPG ', exfoliation='tape, 60 C', notes='', other='ignored'))
        self.assertEqual([k for k, _ in chipnotes.FIELDS], ['batch', 'exfoliation', 'notes'])
        self.assertEqual((record['chip'], record['batch'], record['notes']), ('chip 1', 'HOPG', ''))
        self.assertNotIn('other', record)
        self.project.save()
        self.assertEqual(chipnotes.get(Project.load(self.project.path), 'chip 1')['exfoliation'], 'tape, 60 C')
        self.assertEqual(chipnotes.get(self.project, 'nobody'), {})

    def test_the_next_chip_starts_from_the_chip_noted_last(self):
        self.assertEqual(chipnotes.previous(self.project, 'b'), {})
        chipnotes.save(self.project, 'a', dict(batch='one'))
        self.project.data['chip_notes']['a']['saved'] = '2026-01-01 00:00:00'
        chipnotes.save(self.project, 'c', dict(batch='two'))
        self.assertEqual(chipnotes.previous(self.project, 'b')['batch'], 'two')
        self.assertEqual(chipnotes.previous(self.project, 'c')['batch'], 'one')     # never itself

    def test_empty_notes_clear_and_bad_input_is_refused(self):
        chipnotes.save(self.project, 'a', dict(batch='one'))
        self.assertEqual(chipnotes.save(self.project, 'a', dict(batch='  ')), {})
        self.assertEqual(chipnotes.get(self.project, 'a'), {})
        with self.assertRaises(ValueError):
            chipnotes.save(self.project, '', dict(batch='x'))
        with self.assertRaises(ValueError):
            chipnotes.save(self.project, 'a', dict(batch=5))
        with self.assertRaises(ValueError):
            chipnotes.save(self.project, 'a', dict(batch='x' * (chipnotes.LIMIT + 1)))


if __name__ == '__main__':
    unittest.main()
