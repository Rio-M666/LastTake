"""Regression checks against a real interrupted encoder. No network or API key."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from lasttake import main
from worker import inspect, sha

S = Path(__file__).resolve().parent / 'sample'
DATA = S / 'take.mp4'
REFS = sorted((S/'refs').glob('*.mp4'))


class Recovery(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.out = Path(t.name) / 'out'

    def go(self, duration=7, receipt=S/'receipt.txt', refs=REFS):
        with redirect_stdout(StringIO()):
            return main(DATA, refs, self.out, receipt=receipt, duration=duration, compare=True)

    def test_reordered(self):
        r = self.go(refs=list(reversed(REFS)))
        self.assertEqual(r['status'], 'matched')
        self.assertEqual(r['matches'], 168)
        self.assertEqual(r['frames'], 168)
        self.assertTrue(r['unchanged'])
        self.assertEqual(sha(self.out/'recovered.mp4'), r['output_sha256'])
        self.assertEqual(r['candidates'][r['selected']]['seconds'], 7)
        alt = r['candidates'][r['comparison']]
        self.assertEqual(alt['seconds'], 3.5)
        self.assertTrue(alt['packets_match'])
        self.assertFalse(alt['timing_match'])

    def test_ambiguous(self):
        self.assertEqual(self.go(duration=None, receipt=None)['status'], 'ambiguous')
        self.assertFalse((self.out/'recovered.mp4').exists())

    def test_no_match(self):
        self.assertEqual(self.go(refs=REFS[2:])['status'], 'no match')
        self.assertFalse((self.out/'recovered.mp4').exists())

    def test_wrong_hint_with_receipt(self):
        self.assertEqual(self.go(duration=3.5)['status'], 'mismatch')
        self.assertFalse((self.out/'recovered.mp4').exists())

    def test_no_receipt(self):
        self.assertEqual(self.go(duration=6.8, receipt=None)['status'], 'decoded')

    def test_intact(self):
        with self.assertRaisesRegex(ValueError, 'moov present'):
            inspect(REFS[0])

    def test_bad_packet_receipt(self):
        path = self.out.parent/'edited.txt'
        text = (S/'receipt.txt').read_text()
        first = next(x for x in text.splitlines() if x.startswith('0,')).split(',')[5].strip()
        path.write_text(text.replace(first, '0'*64))
        self.assertEqual(self.go(receipt=path)['status'], 'mismatch')
        self.assertFalse((self.out/'recovered.mp4').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
