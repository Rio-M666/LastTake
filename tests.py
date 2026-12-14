"""Regression checks against a real interrupted encoder. No network or API key."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import ANY, MagicMock, Mock, call, patch

from lasttake import clean, cloud, main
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

    def assert_receipt_rejected(self, path, error):
        for archil in (False, True):
            with (self.subTest(archil=archil), patch('lasttake.local') as local,
                  patch('lasttake.cloud') as remote):
                with self.assertRaises(error):
                    main(DATA, REFS, self.out, receipt=path, archil=archil)
                self.assertFalse(self.out.exists())
                local.assert_not_called()
                remote.assert_not_called()

    def test_missing_receipt(self):
        self.assert_receipt_rejected(self.out.parent/'missing.txt', FileNotFoundError)

    def test_invalid_receipt(self):
        path = self.out.parent/'invalid.txt'
        tb = '#tb 0: 1/24\n'
        dims = '#dimensions 0: 960x540\n'
        packet = '0, 0, 0, 1, 1, ' + 'a'*64 + '\n'
        for case, text in {
            'missing time base': dims + packet,
            'missing dimensions': tb + packet,
            'invalid time base': '#tb 0: 1/0\n' + dims + packet,
            'trailing time base': '#tb 0: 1/24x\n' + dims + packet,
            'zero time base': '#tb 0: 0/24\n' + dims + packet,
            'invalid dimensions': tb + '#dimensions 0: 960x540bad\n' + packet,
            'zero dimensions': tb + '#dimensions 0: 0x0\n' + packet,
            'invalid packet': tb + dims + packet + 'bad row\n',
            'no packets': tb + dims,
        }.items():
            with self.subTest(case=case):
                path.write_text(text)
                self.assert_receipt_rejected(path, ValueError)

    def test_bad_packet_receipt(self):
        path = self.out.parent/'edited.txt'
        text = (S/'receipt.txt').read_text()
        first = next(x for x in text.splitlines() if x.startswith('0,')).split(',')[5].strip()
        path.write_text(text.replace(first, '0'*64))
        self.assertEqual(self.go(receipt=path)['status'], 'mismatch')
        self.assertFalse((self.out/'recovered.mp4').exists())


class SandboxCleanup(unittest.TestCase):
    def setUp(self):
        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        self.stderr = self.enterContext(redirect_stderr(StringIO()))

    def sandbox(self, name, status='running'):
        box = Mock(id=name, status=status)
        box.refresh.return_value = box
        box.stop.return_value = box
        return box

    def test_running(self):
        box = self.sandbox('box')
        clean(box)
        self.assertEqual(box.mock_calls, [call.refresh(), call.stop(), call.delete()])
        self.assertEqual(self.stdout.getvalue(), 'Released box\n')

    def test_stopped(self):
        box = self.sandbox('box')
        current = self.sandbox('box', 'stopped')
        box.refresh.return_value = current
        clean(box)
        box.stop.assert_not_called()
        self.assertEqual(current.mock_calls, [call.delete()])

    def test_paused_stop_fails(self):
        box = self.sandbox('box', 'paused')
        box.stop.side_effect = RuntimeError('stop refused')
        clean(box)
        self.assertEqual(box.mock_calls, [call.refresh(), call.stop(), call.delete()])
        self.assertIn('stop', self.stderr.getvalue())
        self.assertEqual(self.stdout.getvalue(), 'Released box\n')

    def test_refresh_fails(self):
        box = self.sandbox('box')
        box.refresh.side_effect = RuntimeError('refresh failed')
        clean(box)
        self.assertEqual(box.mock_calls, [call.refresh(), call.stop(), call.delete()])

    def test_delete_fails(self):
        box = self.sandbox('box', 'exited')
        box.delete.side_effect = RuntimeError('delete failed')
        clean(box)
        box.delete.assert_called_once_with()
        self.assertIn('box', self.stderr.getvalue())
        self.assertEqual(self.stdout.getvalue(), '')

    def test_cloud_ttl_and_cleanup_on_error(self):
        archil = MagicMock()
        create = archil.Archil.return_value.__enter__.return_value.sandboxes.create
        parent = self.sandbox('parent', 'running')
        paused_parent = self.sandbox('parent', 'paused')
        first, second = self.sandbox('first'), self.sandbox('second')
        create.return_value = parent
        parent.exec.return_value = Mock(exit_code=0, stdout='')
        parent.pause.return_value = paused_parent
        paused_parent.fork.side_effect = [first, second]
        deleted = []
        for box in (paused_parent, first, second):
            box.delete.side_effect = lambda box=box: deleted.append(box.id)

        self.enterContext(patch.dict('sys.modules', archil=archil))
        self.enterContext(patch('lasttake.importlib.metadata.version', return_value='0.27.0'))
        rig = Path(self.enterContext(TemporaryDirectory()))
        with self.assertRaisesRegex(RuntimeError, 'evaluation failed'):
            with cloud(DATA, [{}, {}], rig, {'candidates': [{}, {}]}):
                raise RuntimeError('evaluation failed')

        create.assert_called_once_with(name=ANY, base_image='python:3.12-slim-trixie',
                                       vcpu_count=2, mem_size_mib=2048,
                                       max_ttl_seconds=1200, idle_ttl_seconds=360)
        parent.delete.assert_not_called()
        self.assertEqual(deleted, ['second', 'first', 'parent'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
