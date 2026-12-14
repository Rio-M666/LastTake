"""Bounded, video-only H.264 salvage. This file runs inside every fork."""
import hashlib
import json
from pathlib import Path
import subprocess as sp
import sys
import time


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def inspect(path):
    """Only accept a conventional unfinished single-mdat MP4."""
    end = path.stat().st_size
    pos, payload, brands = 0, [], []
    with path.open('rb') as f:
        for _ in range(100):
            if pos >= end:
                break
            f.seek(pos)
            b = f.read(8)
            if len(b) != 8:
                raise ValueError('Incomplete box header')
            n, kind, header = int.from_bytes(b[:4], 'big'), b[4:], 8
            if n == 1:
                n, header = int.from_bytes(f.read(8), 'big'), 16
            elif n == 0:
                n = end - pos
            if n < header:
                raise ValueError('Invalid box size')
            brands.append(kind)
            if kind == b'mdat':
                payload.append((pos + header, min(end, pos+n)))
            pos += n
    if b'moov' in brands:
        raise ValueError('moov present. Leave this file alone.')
    if pos < end or b'ftyp' not in brands or b'moof' in brands or len(payload) != 1:
        raise ValueError('Expected ftyp, one mdat, no fragments and no moov')
    return payload[0]


def rebuild(path, raw, cfg):
    start, end = inspect(path)
    mark = b'\x00\x00\x00\x01'
    count, tail = 0, 0
    with path.open('rb') as src, raw.open('wb') as dst:
        src.seek(start)
        for header in cfg['headers']:
            dst.write(mark + bytes.fromhex(header))
        while src.tell() < end:
            offset = src.tell()
            size = int.from_bytes(src.read(4), 'big')
            if offset + 4 + size > end:
                tail = end - offset
                break
            if not 0 < size <= 32 * 1024**2:
                raise ValueError('Unsupported sample length')
            block = src.read(size)
            kind = block[0] & 31
            if (block[0] & 128) or kind not in (1, 5, 6, 9, 12):
                raise ValueError('Unsupported stream layout or mixed audio')
            if kind in (1, 5):
                if count == 0 and kind != 5:
                    raise ValueError('Missing opening keyframe')
                count += 1
            dst.write(mark + block)
    if not count:
        raise ValueError('No complete video slices')
    return count, tail


def ff(args):
    p = sp.run(['ffmpeg', '-nostdin', '-v', 'error', '-y'] + args,
               capture_output=True, timeout=120)
    if p.returncode or p.stderr.strip():
        lines = p.stderr.decode(errors='replace').strip().splitlines()
        raise ValueError(lines[0][:190] if lines else f'FFmpeg exited {p.returncode}')
    return p.stdout.decode()


def metrics(output):
    meta = sp.check_output(['ffprobe', '-v', 'error', '-select_streams','v:0',
                           '-show_entries', 'stream=duration,avg_frame_rate,width,height',
                           '-of','json', str(output)], timeout=60)
    stream = json.loads(meta)['streams'][0]
    hashes = ff(['-i', str(output), '-map', '0:v:0', '-c:v', 'copy',
                 '-f', 'framehash', '-hash', 'sha256', 'pipe:1'])
    packets = [line.split(',')[5].strip() for line in hashes.splitlines() if line and line[0] != '#']
    digest = hashlib.sha256(''.join(packets).encode('ascii')).hexdigest()
    return {'seconds': float(stream['duration']), 'rate': stream['avg_frame_rate'],
            'width': stream['width'], 'height': stream['height'], 'packet_digest': digest}


def attempt(path, target, cfg):
    begin = time.monotonic()
    data = {'input_sha256': sha(path), 'ok': False}
    try:
        raw = target / 'video.h264'
        output = target / 'recovered.mp4'
        slices, tail = rebuild(path, raw, cfg)
        ff(['-r', cfg['fps'], '-f', 'h264', '-i', str(raw), '-map', '0:v:0', '-an',
            '-c:v', 'copy', '-bsf:v', 'extract_extradata=remove=1',
            '-movflags', '+faststart', str(output)])
        progress = ff(['-xerror', '-err_detect', 'explode', '-threads', '1',
                       '-i', str(output), '-map', '0:v:0', '-fps_mode', 'passthrough',
                       '-progress', 'pipe:1', '-f', 'null', '-'])
        frames = int([x.split('=')[1] for x in progress.splitlines() if x.startswith('frame=')][-1])
        if frames != slices:
            raise ValueError(f'{slices} coded slices, {frames} frames. Requires one slice per frame.')
        data.update(ok=True, frames=frames, tail_bytes=tail, output_sha256=sha(output), **metrics(output))
    except (ValueError, IndexError, KeyError, OSError, sp.SubprocessError) as exc:
        data['error'] = str(exc)[:200]
    data['ms'] = round(1000 * (time.monotonic() - begin))
    return data


if __name__ == '__main__':
    conf = json.loads(Path('profiles.json').read_text())[int(sys.argv[1])]
    src = Path(sys.argv[2]) if len(sys.argv) > 2 else Path('take.mp4')
    print(json.dumps(attempt(src, Path('.'), conf)))
