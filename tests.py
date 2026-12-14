"""Regression checks against a real interrupted encoder. No network or API key."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess as sp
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

    def test_reference_limit(self):
        refs = REFS.copy()
        for scale in (2, 3, 4, 6):
            ref = self.out.parent / f'slower-{scale}.mp4'
            sp.run(['ffmpeg', '-nostdin', '-v', 'error', '-itsscale', str(scale),
                    '-i', str(REFS[1]), '-c', 'copy', str(ref)], check=True, timeout=15)
            refs.append(ref)
        for invalid in ([], refs):
            with self.assertRaisesRegex(ValueError, 'Provide one to six reference clips'):
                self.go(refs=invalid)
        result = self.go(refs=refs[:6])
        self.assertEqual(len(result['candidates']), 6)
        self.assertEqual(result['status'], 'matched')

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

    def mock_cloud(self):
        archil = MagicMock()
        self.enterContext(patch.dict('sys.modules', archil=archil))
        self.enterContext(patch('lasttake.importlib.metadata.version', return_value='0.27.0'))
        self.enterContext(patch.dict('os.environ', ARCHIL_API_KEY='mock'))
        self.rig = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.rig / 'out'
        self.client = archil.Archil.return_value.__enter__.return_value
        self.disk = Mock(id='disk-test')
        self.client.disks.create.return_value.disk = self.disk
        self.mount = archil.SandboxMountSpec
        self.parent = self.sandbox('parent')
        self.client.sandboxes.create.return_value = self.parent
        self.parent.exec.return_value = Mock(exit_code=0, stdout='')
        self.stopped = self.sandbox('parent', 'stopped')
        self.parent.stop.return_value = self.stopped
        self.first, self.second = self.sandbox('first'), self.sandbox('second')
        for child in (self.first, self.second):
            child.mounts = [Mock(read_only=True)]
        self.stopped.fork.side_effect = [self.first, self.second]
        self.trace = Mock()
        for name, method in (
            ('create_disk', self.client.disks.create), ('put', self.disk.put_object),
            ('mount', self.mount), ('create_parent', self.client.sandboxes.create),
            ('stop', self.parent.stop), ('fork', self.stopped.fork),
            ('delete_second', self.second.delete), ('delete_first', self.first.delete),
            ('delete_parent', self.stopped.delete), ('get', self.disk.get_object),
            ('delete_disk', self.disk.delete),
        ):
            self.trace.attach_mock(method, name)

    def startup_calls(self, tag):
        return [
            call.create_disk(name=tag), call.put('input/take.mp4', DATA.read_bytes(), content_type='video/mp4'),
            call.mount(disk=self.disk, path='/input', subdirectory='input', read_only=True),
            call.create_parent(name=tag, base_image='python:3.12-slim-trixie',
                               vcpu_count=2, mem_size_mib=2048, mounts=[self.mount.return_value],
                               max_ttl_seconds=1200, idle_ttl_seconds=360),
            call.stop(), call.fork(name=f'{tag}-0')]

    def test_cloud_ttl_and_cleanup_on_error(self):
        self.mock_cloud()
        with self.assertRaisesRegex(RuntimeError, 'evaluation failed'):
            with cloud(DATA, [{}, {}], self.rig, {'candidates': [{}, {}]}):
                raise RuntimeError('evaluation failed')

        tag = self.client.disks.create.call_args.kwargs['name']
        self.assertEqual(self.trace.method_calls, self.startup_calls(tag) + [
            call.fork(name=f'{tag}-1'),
            call.delete_second(), call.delete_first(), call.delete_parent(), call.delete_disk()])
        self.assertEqual(self.parent.files.upload_file.call_args_list, [
            call(str(S.parent/'worker.py'), '/work/worker.py'),
            call(str(self.rig/'profiles.json'), '/work/profiles.json')])
        self.parent.pause.assert_not_called()
        self.parent.delete.assert_not_called()
        self.stopped.stop.assert_not_called()
        self.first.stop.assert_called_once_with()
        self.second.stop.assert_called_once_with()

    def test_bad_mount_releases_forks(self):
        for mounts in ([], [Mock(read_only=False)]):
            with self.subTest(mounts=mounts):
                self.mock_cloud()
                self.second.mounts = mounts
                with self.assertRaisesRegex(RuntimeError, 'read-only'):
                    with cloud(DATA, [{}, {}], self.rig, {'candidates': [{}, {}]}):
                        self.fail('Invalid mount accepted')
                self.assertEqual(self.trace.method_calls[-4:], [
                    call.delete_second(), call.delete_first(), call.delete_parent(), call.delete_disk()])

    def mock_recovery(self):
        self.mock_cloud()
        video = REFS[1]
        info = dict(input_sha256=sha(DATA), ok=True, width=960, height=540,
                    output_sha256=sha(video), frames=168, seconds=7)
        self.first.exec.return_value = Mock(exit_code=0, stdout=json.dumps(info))
        self.first.files.download_file.side_effect = lambda src, dst: Path(dst).write_bytes(video.read_bytes())
        self.disk.get_object.return_value = video.read_bytes()

    def test_cloud_persistence(self):
        for keep in (False, True):
            with self.subTest(keep_disk=keep):
                self.mock_recovery()
                report = main(DATA, [REFS[1]], self.out, archil=True, keep_disk=keep)
                self.first.exec.assert_called_once_with('cd /work && python3 worker.py 0 /input/take.mp4',
                                                        timeout_seconds=300)
                tag = self.client.disks.create.call_args.kwargs['name']
                prefix = f'runs/{tag}/'
                video, evidence, proof = [prefix + name for name in ('recovered.mp4', 'evidence.json', 'proof.html')]
                self.assertEqual(report['disk_artifacts'], [video, evidence, proof])
                self.assertEqual(report['disk'], self.disk.id)
                self.assertEqual(report['disk_mount'], '/input')
                self.assertIs(report['disk_read_only'], True)
                self.assertEqual(report['video_uploads'], 1)
                self.assertGreaterEqual(report['upload_ms'], 0)
                self.assertEqual(report['disk_kept'], keep)
                self.assertIs(report['disk_verified'], True)
                self.assertEqual(report['disk_readback_sha256'], sha(self.out/'recovered.mp4'))
                self.assertEqual(json.loads((self.out/'evidence.json').read_text()), report)
                embedded = (self.out/'proof.html').read_text().split('const r=', 1)[1]
                self.assertEqual(json.JSONDecoder().raw_decode(embedded)[0], report)
                self.assertEqual(self.trace.method_calls, self.startup_calls(tag) + [
                    call.delete_first(), call.delete_parent(),
                    call.put(video, (self.out/'recovered.mp4').read_bytes(), content_type='video/mp4'),
                    call.get(video),
                    call.put(evidence, (self.out/'evidence.json').read_bytes(), content_type='application/json'),
                    call.put(proof, (self.out/'proof.html').read_bytes(), content_type='text/html'),
                ] + ([] if keep else [call.delete_disk()]))
                self.assertIn(('Kept' if keep else 'Released') + ' disk disk-test', self.stdout.getvalue())

    def test_cloud_no_match_persists_only_evidence(self):
        self.mock_cloud()
        info = dict(input_sha256=sha(DATA), ok=False)
        self.first.exec.return_value = Mock(exit_code=0, stdout=json.dumps(info))
        report = main(DATA, [REFS[1]], self.out, archil=True)
        key = 'runs/' + self.client.disks.create.call_args.kwargs['name'] + '/evidence.json'
        self.assertEqual(report['status'], 'no match')
        self.assertEqual(report['disk_artifacts'], [key])
        self.assertNotIn('disk_verified', report)
        self.disk.get_object.assert_not_called()
        self.assertEqual(self.trace.method_calls[-4:], [
            call.delete_first(), call.delete_parent(),
            call.put(key, (self.out/'evidence.json').read_bytes(), content_type='application/json'),
            call.delete_disk()])

    def test_bad_readback(self):
        self.mock_recovery()
        self.disk.get_object.return_value = b'corrupt'
        with self.assertRaisesRegex(RuntimeError, 'Disk readback checksum differs'):
            main(DATA, [REFS[1]], self.out, archil=True)
        self.disk.delete.assert_called_once_with()
        self.assertNotIn('disk_verified', json.loads((self.out/'evidence.json').read_text()))

    def test_failed_vm_delete_blocks_persistence(self):
        self.mock_recovery()
        self.first.delete.side_effect = RuntimeError('delete refused')
        with self.assertRaisesRegex(RuntimeError, 'Sandbox deletion failed'):
            main(DATA, [REFS[1]], self.out, archil=True)
        self.stopped.delete.assert_called_once_with()
        self.disk.put_object.assert_called_once_with('input/take.mp4', ANY, content_type='video/mp4')
        self.disk.delete.assert_called_once_with()

    def test_disk_cleanup_after_upload_failure(self):
        self.mock_cloud()
        self.disk.put_object.side_effect = RuntimeError('upload failed')
        self.disk.delete.side_effect = RuntimeError('delete failed')
        with self.assertRaisesRegex(RuntimeError, 'upload failed'):
            main(DATA, [REFS[1]], self.out, archil=True)
        self.client.sandboxes.create.assert_not_called()
        self.disk.delete.assert_called_once_with()
        self.assertIn('delete failed', self.stderr.getvalue())


if __name__ == '__main__':
    unittest.main(verbosity=2)
