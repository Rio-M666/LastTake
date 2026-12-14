"""Make three independent calibration clips and interrupt a *new* FFmpeg recorder.
The only side channel is an ordered list of SHA-256 packet hashes.
"""
import argparse
import json
from pathlib import Path
import secrets
import subprocess as sp


def encode(width, height, profile, fps=24):
    return ['-map', '0:v:0', '-an', '-vf',
            f'scale={width}:{height}:force_original_aspect_ratio=decrease,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p',
            '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', profile,
            '-threads', '2', '-bf', '0', '-g', '48', '-sc_threshold', '0',
            '-flags', '+global_header', '-x264-params', 'annexb=0']


def create(folder, source=None, length=7):
    folder.mkdir(parents=True, exist_ok=False)
    refs = folder / 'refs'
    refs.mkdir()
    profiles = [(960, 540, 'high', 48), (960, 540, 'high', 24), (960, 540, 'baseline', 24)]
    # Capture the calibration clips from a *different* source. The repair program
    # exports only decoder parameter sets and timing from these local files.
    for idx, (w, h, profile, fps) in enumerate(profiles):
        sp.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                f'color=c=teal:s={w}x{h}:r={fps}', '-t', '1'] +
               encode(w, h, profile, fps) + [str(refs / f'clip-{idx+1:02d}.mp4')], check=True)
    token = secrets.token_hex(3).upper()
    filters = sp.check_output(['ffmpeg', '-hide_banner', '-filters'], text=True)
    if source:
        # This interrupts a new encode of a user-chosen clip, never the original.
        inp = ['-stream_loop', '-1', '-i', str(source.resolve())]
        label, token = 're-encoded clip', None
    else:
        pattern = 'testsrc2=size=960x540:rate=24'
        label = 'synthetic test pattern'
        if 'drawtext' in filters:
            pattern += (',drawbox=x=42:y=52:w=876:h=436:color=0x101729@0.98:t=fill'
                        ',drawbox=x=90:y=100:w=16:h=16:color=0xff6147:t=fill'
                        ",drawtext=text='REC   /   TAKE 01':fontsize=20:fontcolor=white:x=121:y=98"
                        ",drawtext=text='If you can read this,':fontsize=62:fontcolor=white:x=88:y=180"
                        ",drawtext=text='it worked.':fontsize=62:fontcolor=0x80edc1:x=88:y=257"
                        f",drawtext=text='RUN   {token}     /     FRAME   %{{n}}':fontsize=24:fontcolor=white:x=90:y=399")
        else:
            token = None
        inp = ['-f', 'lavfi', '-i', pattern]
    # The tee muxer hashes encoded packets while recording. No intact target
    # movie is written here. A recorder crash means there is no final moov box.
    cmd = (['ffmpeg', '-v', 'error', '-nostdin', '-nostats', '-stats_period', '0.05',
            '-progress', 'pipe:1', '-re'] + inp + ['-t', str(length + 6)] +
           encode(960, 540, 'high') + ['-f', 'tee',
            '[f=mp4:flush_packets=1]take.mp4|[f=framehash:hash=sha256:flush_packets=1]receipt.txt'])
    print(f'Recording {label} to {folder}. Interrupting only this test encoder.', flush=True)
    p = sp.Popen(cmd, cwd=folder, stdout=sp.PIPE, text=True)
    interrupted = False
    try:
        for line in p.stdout:
            if line.startswith('frame=') and int(line.split('=')[1]) >= 24 * length:
                p.kill()
                interrupted = True
                break
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
    if not interrupted or p.returncode == 0:
        raise RuntimeError('Could not interrupt recording. Check FFmpeg, libx264 and input length.')
    meta = {'input': label, 'exit_code': p.returncode, 'test_token': token,
            'version': sp.check_output(['ffmpeg','-version'], text=True).splitlines()[0]}
    (folder / 'recording.json').write_text(json.dumps(meta, indent=2))
    print('Encoder exit:', p.returncode, '• bytes left:', (folder/'take.mp4').stat().st_size)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('folder', type=Path)
    parser.add_argument('--source', type=Path, help='Use your own non-sensitive movie as the test source')
    parser.add_argument('--seconds', type=int, default=7, choices=range(3, 61), metavar='3..60')
    args = parser.parse_args()
    create(args.folder, args.source, args.seconds)
