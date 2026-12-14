"""Controller. Local by default. Only --archil transfers data to a remote workspace."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack, suppress
from fractions import Fraction
import importlib.metadata
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
from threading import Lock
import time
import uuid

from worker import attempt, inspect, sha

HERE = Path(__file__).resolve().parent


def profile(file):
    probe = sp.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=codec_name,profile,extradata,width,height,has_b_frames,r_frame_rate',
        '-show_data', '-of', 'json', str(file.resolve())], timeout=15)
    st = json.loads(probe)['streams'][0]
    if st['codec_name'] != 'h264' or st.get('has_b_frames') != 0:
        raise ValueError(f'{file.name} must be H.264 with no B-frames')
    text = st['extradata'].strip().splitlines()
    avcc = bytes.fromhex(''.join(line.split(': ', 1)[1].split('  ', 1)[0] for line in text))
    if avcc[0] != 1 or (avcc[4] & 3) != 3:
        raise ValueError('Expected AVC configuration and 4-byte NAL lengths')
    p, headers = 5, []
    for kind in [7, 8]:
        n = avcc[p] & (31 if kind == 7 else 255)
        p += 1
        if not n:
            raise ValueError('Missing parameter set')
        for _ in range(n):
            size = int.from_bytes(avcc[p:p+2], 'big')
            data = avcc[p+2:p+2+size]
            if len(data) != size or (data[0] & 31) != kind:
                raise ValueError('Bad parameter set')
            headers.append(data.hex())
            p += size+2
    fps = Fraction(st['r_frame_rate'])
    if not 1 <= fps <= 240:
        raise ValueError('Invalid frame rate')
    return {'headers': headers, 'fps': str(fps), 'w': st['width'], 'h': st['height'],
            'profile': st['profile']}


def packet_hashes(data):
    out = []
    for line in data.splitlines():
        if line.startswith('#') or not line.strip():
            continue
        row = line.split(',')
        if len(row) < 6 or not re.fullmatch(r'[0-9a-f]{64}', row[5].strip()):
            raise ValueError('Invalid framehash receipt')
        out.append(row[5].strip())
    if not out:
        raise ValueError('Empty receipt')
    return out


def read_receipt(path):
    log = path.read_text()
    hashes = packet_hashes(log)
    tb = re.search(r'(?m)^#tb 0: (\d+/\d+)[ \t]*$', log)
    dims = re.search(r'(?m)^#dimensions 0: (\d+)x(\d+)[ \t]*$', log)
    if not tb or not dims:
        raise ValueError('Expected a CFR demo recording receipt with time base and size')
    try:
        time_base = Fraction(tb.group(1))
    except ZeroDivisionError as exc:
        raise ValueError('Invalid receipt time base') from exc
    size = tuple(map(int, dims.groups()))
    if time_base <= 0 or min(size) <= 0:
        raise ValueError('Invalid receipt time base or dimensions')
    return hashes, time_base, size


def receipt_for(file):
    return packet_hashes(sp.check_output(['ffmpeg', '-nostdin', '-v', 'error',
        '-i', str(file), '-map', '0:v:0', '-c:v', 'copy', '-f', 'framehash',
        '-hash', 'sha256', 'pipe:1'], text=True, timeout=120))


def run_remote(box, command):
    p = box.exec(command, timeout_seconds=300)
    if p.exit_code != 0:
        raise RuntimeError(f'{box.id} failed {p.exit_code}: {p.stderr[-600:]}')
    return p.stdout


def clean(box):
    def warn(message, exc):
        with suppress(Exception):
            print(message.format(box.id), f'{type(exc).__name__}: {exc}', file=sys.stderr)

    try:
        current = box.refresh() or box
    except Exception as exc:
        current = box
        warn('Warning: refresh failed for {}. Using original handle.', exc)

    try:
        if current.status not in ('stopped', 'failed', 'exited'):
            current = current.stop() or current
    except Exception as exc:
        warn('Warning: stop failed for {}. Trying delete.', exc)

    try:
        current.delete()
    except Exception as exc:
        warn('Cleanup incomplete for {}. Check Archil console.', exc)
        return False
    with suppress(Exception):
        print('Released', box.id)
    return True


def clean_disk(disk):
    try:
        disk.delete()
    except Exception as exc:
        with suppress(Exception):
            print(f'Cleanup incomplete for disk {disk.id}. Check Archil console.',
                  f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return False
    with suppress(Exception):
        print('Released disk', disk.id)
    return True


def write_report(out, report, render_html_fn):
    (out/'evidence.json').write_text(json.dumps(report, indent=2, ensure_ascii=False))
    render_html_fn()


@contextmanager
def cloud(file, configs, rig, report, keep_disk=False):
    from archil import Archil, SandboxMountSpec
    tag = 'lasttake-' + uuid.uuid4().hex[:8]
    region = os.getenv('ARCHIL_REGION', 'aws-us-east-1')
    with Archil(region=region, timeout=180, max_throttle_wait=30) as client, ExitStack() as disk_stack:
        created = client.disks.create(name=tag)
        disk = created.disk
        disk_failed = []
        if keep_disk:
            disk_stack.callback(lambda: print('Kept disk', disk.id, flush=True))
        else:
            def release_disk():
                if not clean_disk(disk):
                    disk_failed.append(disk.id)
            disk_stack.callback(release_disk)
        print('Archil disk', disk.id, flush=True)
        t_up = time.monotonic()
        disk.put_object('input/take.mp4', file.read_bytes(), content_type='video/mp4')
        report.update(disk=disk.id, disk_mount='/input', disk_read_only=True, disk_kept=keep_disk,
                      video_uploads=1, upload_ms=round(1000*(time.monotonic()-t_up)))

        with ExitStack() as vm_stack:
            unreleased = []

            def release(box):
                if not clean(box):
                    unreleased.append(box.id)

            def release_vms():
                vm_stack.close()
                if unreleased:
                    raise RuntimeError('Sandbox deletion failed: ' + ', '.join(unreleased))

            t = time.monotonic()
            mount = SandboxMountSpec(disk=disk, path='/input', subdirectory='input', read_only=True)
            parent = client.sandboxes.create(name=tag, base_image='python:3.12-slim-trixie',
                                             vcpu_count=2, mem_size_mib=2048, mounts=[mount],
                                             max_ttl_seconds=1200, idle_ttl_seconds=360)
            parent_ref = [parent]
            vm_stack.callback(lambda: release(parent_ref[0]))
            print('Archil parent', parent.id, flush=True)
            report.update(parent=parent.id, region=region, sdk=importlib.metadata.version('archil'))
            run_remote(parent, 'set -eu; apt-get update -qq >/dev/null; '
                       'DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends ffmpeg >/dev/null')
            report['tool'] = run_remote(parent, 'ffmpeg -version | head -1').strip()
            profile_file = rig / 'profiles.json'
            profile_file.write_text(json.dumps(configs))
            parent.files.upload_file(str(HERE/'worker.py'), '/work/worker.py')
            parent.files.upload_file(str(profile_file), '/work/profiles.json')
            # A parent with a Disk mount must be stopped before forking.
            parent = parent.stop()
            parent_ref[0] = parent
            report['prepare_ms'] = round(1000*(time.monotonic()-t))
            fork_lock = Lock()

            def create_fork(i):
                started = time.monotonic()
                child = parent.fork(name=f'{tag}-{i}')
                # Register even if validation or a sibling fails before map yields this child.
                with fork_lock:
                    vm_stack.callback(release, child)
                mounts = getattr(child, 'mounts', None) or []
                if (len(mounts) != 1 or mounts[0].read_only is not True
                        or mounts[0].path != '/input'):
                    raise RuntimeError('Fork missing read-only Disk mount')
                return child, round(1000*(time.monotonic()-started))

            children = []
            with ThreadPoolExecutor(max_workers=len(configs)) as pool:
                for i, (child, fork_ms) in enumerate(pool.map(create_fork, range(len(configs)))):
                    children.append(child)
                    report['candidates'][i].update(fork=child.id, fork_ms=fork_ms)
                    print('Fork', i+1, child.id, flush=True)

            def evaluate(i):
                return json.loads(run_remote(children[i], f'cd /work && python3 worker.py {i} /input/take.mp4'))

            def fetch(i, dst):
                children[i].files.download_file('/work/recovered.mp4', str(dst))

            def persist(out, recovered_path, render_html_fn):
                release_vms()
                prefix = f'runs/{tag}/'
                artifacts = []
                if recovered_path.exists():
                    key = prefix + 'recovered.mp4'
                    expected = report.get('output_sha256') or sha(recovered_path)
                    disk.put_object(key, recovered_path.read_bytes(), content_type='video/mp4')
                    got = hashlib.sha256(disk.get_object(key)).hexdigest()
                    if got != expected:
                        raise RuntimeError('Disk readback checksum differs')
                    report.update(disk_verified=True, disk_readback_sha256=got)
                    artifacts.append(key)
                files = [(out/'evidence.json', 'application/json')]
                if (out/'proof.html').exists():
                    files.append((out/'proof.html', 'text/html'))
                report['disk_artifacts'] = artifacts + [prefix + path.name for path, _ in files]
                write_report(out, report, render_html_fn)
                for path, content_type in files:
                    disk.put_object(prefix + path.name, path.read_bytes(), content_type=content_type)

            yield evaluate, fetch, release_vms, persist
        disk_stack.close()
        if disk_failed:
            raise RuntimeError('Disk deletion failed: ' + ', '.join(disk_failed))


@contextmanager
def local(file, configs, rig, report, keep_disk=False):
    report['tool'] = sp.check_output(['ffmpeg', '-version'], text=True).splitlines()[0]
    def evaluate(i):
        dest = rig / str(i)
        dest.mkdir()
        return attempt(file, dest, configs[i])

    def fetch(i, dst):
        shutil.copyfile(rig / str(i) / 'recovered.mp4', dst)

    def noop(*args):
        pass

    yield evaluate, fetch, noop, noop


def choose(rows, duration):
    # The local hash receipt is deliberately unavailable to this decision.
    possible = []
    for i, r in enumerate(rows):
        if not r['ok']:
            r['decision'] = 'decode failed'
        elif (r['w'], r['h']) != (r['width'], r['height']):
            r['decision'] = 'geometry mismatch'
        elif duration is not None and abs(r['seconds'] - duration) > duration * 0.10:
            r['decision'] = 'timing mismatch'
        else:
            r['decision'] = 'plausible'
            possible.append(i)
    if len(possible) == 1:
        rows[possible[0]]['decision'] = 'selected'
    return possible


def main(file, refs, out, receipt=None, archil=False, duration=None, compare=False, keep_disk=False):
    if receipt is not None:
        before, time_base, size = read_receipt(receipt)
    if duration is not None and not (0 < duration <= 3600):
        raise ValueError('Supply a positive duration in seconds, up to one hour')
    if compare and file.stat().st_size > 16 * 1024**2:
        raise ValueError('Use --compare for small demos up to 16 MiB')
    if archil and not os.getenv('ARCHIL_API_KEY'):
        raise SystemExit('Set ARCHIL_API_KEY in this shell. There is no automatic local fallback.')
    file = file.resolve()
    if not 0 < file.stat().st_size <= 256 * 1024**2:
        raise ValueError('Use a short recording up to 256 MiB for this prototype')
    if not 1 <= len(refs) <= 6:
        raise ValueError('Provide one to six reference clips')
    inspect(file)
    baseline = sp.run(['ffprobe', '-v', 'error', '-show_format', str(file)],
                      capture_output=True, text=True, timeout=20)
    if baseline.returncode == 0:
        raise ValueError('ffprobe already opens this input. No repair attempted.')
    configs, rows = [], []
    for ref in refs:
        cfg = profile(ref)
        if cfg in configs:
            continue
        configs.append(cfg)
        rows.append({k:v for k,v in cfg.items() if k != 'headers'})
        rows[-1]['ref'] = ref.name
    out.mkdir(parents=True, exist_ok=False)
    alternate = ''
    result = {'duration_hint': duration, 'mode': 'Archil' if archil else 'Local', 'candidates': rows, 'bytes': file.stat().st_size,
              'input_sha256': sha(file), 'status': 'no match',
              'probe': 'moov atom not found' if 'moov atom not found' in baseline.stderr else 'ffprobe failed'}
    print(result['probe'], '•', len(rows), 'decoder profiles', flush=True)
    t = time.monotonic()
    path = out / 'recovered.mp4'

    def render_html():
        template = HERE / 'report.html'
        if path.exists() and template.exists() and path.stat().st_size <= 32 * 1024**2:
            data = json.dumps(result, ensure_ascii=True).replace('<',r'\u003c')
            movie = base64.b64encode(path.read_bytes()).decode()
            html = template.read_text().replace('__ALT__', alternate).replace('__MOVIE__', movie)
            (out/'proof.html').write_text(html.replace('__RUN__', data))

    with tempfile.TemporaryDirectory() as tmp:
        backend = cloud if archil else local
        with backend(file, configs, Path(tmp), result, keep_disk=keep_disk) as (evaluate, fetch, release_vms, persist):
            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=len(rows)) as pool:
                for row, info in zip(rows, pool.map(evaluate, range(len(rows)))):
                    row.update(info)
                    if row['input_sha256'] != result['input_sha256']:
                        raise ValueError('Input mismatch')
                    print(row['ref'], row.get('frames', row.get('error', 'failed')), flush=True)
            result['race_ms'] = round(1000*(time.monotonic()-started))
            passed = choose(rows, duration)
            for i, r in enumerate(rows):
                print(f"  {i+1}   {r.get('seconds', '—')} s   {r['decision']}")
            if len(passed) > 1:
                result['status'] = 'ambiguous'
            if len(passed) == 1:
                i = passed[0]
                chosen = rows[i]
                temp = Path(tmp) / 'download.mp4'
                fetch(i, temp)
                if sha(temp) != chosen['output_sha256']:
                    raise RuntimeError('Downloaded file checksum differs')
                result.update(status='decoded', selected=i, frames=chosen['frames'],
                              seconds=chosen['seconds'],
                              output_sha256=chosen['output_sha256'])
                # These hashes stay on the controller. The workers never see the receipt.
                if receipt is not None:
                    truth = hashlib.sha256(''.join(before).encode('ascii')).hexdigest()
                    for row in rows:
                        if row['ok']:
                            row['packets_match'] = row['packet_digest'] == truth
                            row['timing_match'] = Fraction(row['rate']) * time_base == 1
                            row['size_match'] = (row['width'], row['height']) == size
                    after = receipt_for(temp)
                    matches = sum(a == b for a,b in zip(before, after))
                    result.update(matches=matches, expected=len(before), actual=len(after))
                    if not chosen['timing_match'] or not chosen['size_match']:
                        result['status'] = 'mismatch'
                    elif after == before and len(after) == chosen['frames']:
                        result['status'] = 'matched'
                    elif after == before[:len(after)] and len(after) < len(before):
                        result['status'] = 'partial'
                    else:
                        result['status'] = 'mismatch'
                if result['status'] != 'mismatch':
                    shutil.copyfile(temp, path)
                    if compare:
                        for j, branch in enumerate(rows):
                            if branch['decision'] != 'timing mismatch':
                                continue
                            alt = Path(tmp)/'comparison.mp4'
                            fetch(j, alt)
                            if sha(alt) != branch['output_sha256']:
                                raise RuntimeError('Comparison download checksum differs')
                            alternate = base64.b64encode(alt.read_bytes()).decode()
                            result['comparison'] = j
                            break
            release_vms()
            result['elapsed_ms'] = round(1000*(time.monotonic()-t))
            result['unchanged'] = sha(file) == result['input_sha256']
            write_report(out, result, render_html)
            persist(out, path, render_html)
    if result['status'] == 'decoded' and receipt is None:
        if duration is None:
            print('WARNING: RECOVERED — TIMING UNVERIFIED (no duration hint or recorder receipt)')
        else:
            print('WARNING: RECOVERED — UNVERIFIED BY RECEIPT (speed selected by duration hint only)')
    print(result['mode'], result['status'], '•', out.resolve())
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Salvage a short, interrupted video-only H.264 MP4')
    parser.add_argument('file', type=Path)
    parser.add_argument('refs', nargs='+', type=Path)
    parser.add_argument('--out', type=Path, required=True, help='A new folder')
    parser.add_argument('--duration', type=float, help='Approximate take length in seconds (10 percent tolerance)')
    parser.add_argument('--compare', action='store_true', help='Embed one rejected timing variant for comparison')
    parser.add_argument('--receipt', type=Path, help='Optional local SHA-256 framehash sidecar')
    parser.add_argument('--archil', action='store_true', help='Upload the damaged recording to Archil')
    parser.add_argument('--keep-disk', action='store_true', help='Keep the Archil Disk with the input and run artifacts')
    args = parser.parse_args()
    state = main(**vars(args))
    if state['status'] not in ('matched','decoded') or not state['unchanged']:
        raise SystemExit(2)
