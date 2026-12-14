# Last Take

**Recover an interrupted MP4 and catch the version that plays at the wrong speed.**

One damaged take, three H.264 reference profiles, two playable movies. Both have all 168 video packets from the test recording. One ends in 3.5 seconds. The original ran for seven.

Last Take tries each decoder configuration, decodes the full result, and uses an approximate duration supplied by the operator to reject implausible timing. If two candidates remain, it stops. A separate packet receipt can verify the decision after selection. This is a deterministic recovery tool. It uses no generative model.

## Reproduce the case

Use Python 3.10+ and FFmpeg with ffprobe on PATH. Tested locally with Python 3.12 and FFmpeg 7.1.6 on Linux. The included diagnostic fixture was created by killing a dedicated test encoder before it finalized an MP4. It has an automatic test pattern, no audio and no intact copy of the target. The candidate reference clips show unrelated solid colors.

```bash
python3 lasttake.py sample/take.mp4 sample/refs/*.mp4 --duration 7 --receipt sample/receipt.txt --compare --out local-run
python3 tests.py
```

Open `local-run/proof.html` in a browser and press **Play both**. The report includes the two actual MP4s. No network, player library, server or key is needed to view it. The original failed input is `sample/take.mp4`. To inspect the failure, run `ffprobe -v error sample/take.mp4` and expect a nonzero exit.

| Profile | Full decode | Measured length | Packet hashes vs. recorder | Decision with 7 s hint |
| --- | --- | --- | --- | --- |
| High, 48 fps | 168 frames | 3.5 s | 168 / 168 | Reject timing |
| High, 24 fps | 168 frames | 7.0 s | 168 / 168 | Select |
| Constrained Baseline, 24 fps | Failed | — | — | Reject decode |

The table describes the **local fixture**. A packet hash excludes the MP4 container and timing metadata. Identical payloads alone cannot establish the original playback speed. The optional receipt contains per-packet SHA-256 digests, a time base and dimensions. It does not contain playable footage. For this CFR test, Last Take verifies the packet sequence, dimensions and average frame rate. It does not verify each timestamp, prove authenticity of the receipt or recover missing video bytes.

## How Archil is used

The cloud mode below requires a real account and key. The local fixture and tests do not establish a successful Archil run.

1. Read decoder parameter sets and frame rates locally from up to three reference clips. Collapse duplicate configurations. Keep the reference movies and the optional recorder receipt on the controller.
2. Prepare FFmpeg in one [Archil sandbox](https://docs.archil.com/compute/sandboxes/introduction). Upload the damaged MP4 once, plus the worker and profile JSON, to the parent's root filesystem. Pause the parent.
3. Create one independent copy-on-write fork per distinct profile. The forks inherit the same input and toolchain. Children can use the exact same scratch paths without overwriting one another. Additional shared mounts are avoided. Provisioning is sequential, then all repair commands run concurrently.
4. Each child extracts complete AVC units, adds decoder configuration, remuxes without re-encoding, tries a strict full decode, and measures length and packet digests. The controller checks that workers read the same input SHA-256. It keeps only a unique plausible result. With **--compare** it also downloads one rejected timing variant for a visual audit.
5. Download before shutting down. The controller attempts to stop and delete the children, then the parent. Review the console after any error or interruption. Output JSON records the parent ID, child IDs, tool versions, timing and hashes for a completed cloud run.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements-archil.txt
export ARCHIL_REGION=aws-us-east-1
# Supply ARCHIL_API_KEY through your shell or secret manager, outside the project.
python3 lasttake.py sample/take.mp4 sample/refs/*.mp4 --duration 7 --receipt sample/receipt.txt --compare --archil --out cloud-run
```

This command sends a copy of the damaged recording to Archil and can consume credits. Use the supplied test data first. The SDK version is pinned to 0.27.0. Allow capacity for a parent plus three children. If capacity is limited, supply only the first two profiles. To smoke-test one worker, supply `sample/refs/clip-02.mp4` as the only reference. Use a fresh output directory on each run. There is no automatic fallback to local mode.

The tiny sample demonstrates correctness. It cannot establish a cloud speedup. To measure infrastructure costs, inspect `prepare_ms`, the individual `fork_ms` fields, `race_ms` and `elapsed_ms` separately. The last value covers the backend through cleanup, excluding local profiling and report rendering. The input upload is shared, but each child still writes its own raw stream and output.

## Make a new interrupted test

```bash
python3 record.py test-fresh --seconds 7
python3 lasttake.py test-fresh/take.mp4 test-fresh/refs/*.mp4 --duration 7 --receipt test-fresh/receipt.txt --compare --out local-fresh
```

This test requires libx264. A local FFmpeg build with drawtext and a default font gives the generated test card a run ID and frame counter. Without drawtext the encoder uses a plain pattern. Results can differ by a few packets depending on scheduling. Use the counts in your new report.

To show your own footage, pass `--source path/to/your-clip.mp4` to record.py. This starts and interrupts a **new encode of that clip**, leaving your original file untouched. Explain the re-encoding in your demo. For a separate challenge, remove **both** the duration and receipt arguments. With the sample, two plausible results remain, so Last Take returns exit code 2 and writes evidence without exporting a movie.

## Scope

- Only use trusted, non-sensitive test files. The local path runs native media parsers. This prototype is neither a public upload service nor a general-purpose recovery utility.
- Intended for conventional, video-only MP4s that lost the final moov box and contain one contiguous mdat, 4-byte AVC lengths, fixed frame rate, one slice per picture, an opening IDR, no B-frames, and matching parameter sets in a reference. It stops at an incomplete final unit. It does not restore audio, HEVC, fragmented MP4, overwritten data or arbitrary device recordings.
- A duration hint rejects candidates outside ±10%. A wrong hint can choose the wrong movie. Without an independent receipt, a selected result is marked **decoded**, with no proof of original timing or completeness. A contradictory receipt withholds output. A shorter matching packet prefix is marked **partial** and returns code 2 for review.
- Inputs are capped at 256 MiB. Use **--compare** only up to 16 MiB. HTML is generated for recoveries up to 32 MiB. Reports embed footage and may include filenames and sandbox IDs. Review before sharing.
- Local code is Python standard library plus FFmpeg. See [FFmpeg's MP4 muxer documentation](https://ffmpeg.org/ffmpeg-formats.html#Fragmentation) for why an interrupted non-fragmented recording can be unreadable. [untrunc](https://github.com/anthwlock/untrunc) is an established reference-based repair tool. Last Take implements its own narrow AVC extraction path to study candidate selection and evidence.

