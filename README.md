# Last Take

**Recover an interrupted MP4 and catch the version that plays at the wrong speed.**

One damaged take, three H.264 reference profiles, two playable movies. Both have all 168 video packets from the test recording. One ends in 3.5 seconds. The original ran for seven.

Last Take tries each decoder configuration, decodes the full result, and uses an approximate duration supplied by the operator to reject implausible timing. If two candidates remain, it stops. A separate packet receipt can verify the decision after selection. This is a deterministic recovery tool. It uses no generative model.

![Offline proof.html generated from the verified Archil cloud run](docs/proof-archil.png)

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

Last Take combines **[Archil Disk](https://docs.archil.com/disks/files-and-objects)** and **[copy-on-write Sandbox Forks](https://docs.archil.com/compute/sandboxes/introduction)** so a damaged recording is uploaded **once**, mounted **read-only (`/input`)** across isolated FFmpeg workers, and archived back to Disk for **post-teardown SHA-256 verification** after every VM is destroyed.

### Verified run 1: Included sample (225 KB × 3 forks)

On **2026-12-14**, Last Take recovered `sample/take.mp4` on Archil in `aws-us-east-1` with `archil==0.27.0`. The controller uploaded the damaged video **once** (`video_uploads: 1`, `upload_ms: 1291`) to Archil Disk `dsk-00000000002b1f0e`, mounted it read-only at `/input` on parent sandbox `01a27379-3d1e-73fb-83f3-0932b74a4337`, stopped the parent, and forked three isolated children. All three forks reported the same input SHA-256 (`acbaa687...`) as the controller.

| Decoder profile | Archil fork ID | Fork creation | Worker run | Decision |
| --- | --- | ---: | ---: | --- |
| High, 48 fps | `01a27379-886c-7689-9e0b-c6b40f62f631` | 6.83 s | 0.58 s | Reject timing (3.5 s) |
| High, 24 fps | `01a27379-a31f-735b-bc10-b9faff7e36a7` | 6.12 s | 1.07 s | Select (7.0 s) |
| Constrained Baseline, 24 fps | `01a27379-bb06-71f6-908a-4193e6cf6726` | 2.23 s | 0.46 s | Reject decode |

Upload took **1.29 s** (`upload_ms: 1291`), parent preparation took **19.09 s** (`prepare_ms: 19086`), and the parallel race finished in **2.43 s** (`race_ms: 2428`). Recorded `elapsed_ms` was **45.62 s** (`elapsed_ms: 45617`), covering upload, provisioning, downloads, and full VM teardown (all three children and parent `Released`), before post-teardown Disk archiving/readback and Disk cleanup. Afterward, `recovered.mp4`, `evidence.json`, and `proof.html` were archived to Disk, `recovered.mp4` passed SHA-256 readback verification (`disk_verified: true`), and the ephemeral Disk was released (`Released disk dsk-00000000002b1f0e`).

The selected seven-second recovery matched **168/168** packet hashes in the recorder receipt, left the original input unchanged (`unchanged: true`), and produced the exact same `output_sha256` (`9c068a10ea326fb5412e8300cb90a437c263d08f867eb027dac2484c5a299690`) as both the Linux FFmpeg 7.1.6 local run and the post-teardown Disk readback (`disk_readback_sha256`).

### Verified run 2: Practical scale (90.1 MiB 1080p × 6 forks)

To validate the architecture beyond a tiny fixture, we also ran a **90.1 MiB** (`94,513,723 bytes`), 1080p, 30-second (720-frame) interrupted MP4 against **six** distinct 1080p H.264 reference profiles on **2026-12-14** (`aws-us-east-1`, `archil==0.27.0`, Disk `dsk-00000000002b1f7c`, parent `01a2737b-2797-79bd-9ce9-747fed6e8fb0`):

| Decoder profile (1920×1080) | Archil fork ID | Fork creation | Worker run | Measured length | Decision |
| --- | --- | ---: | ---: | ---: | --- |
| High, 48 fps | `01a2737b-6cad-7190-a9b2-1c7a27dc96dc` | 6.09 s | 9.20 s | 15.0 s (720 fr) | Reject timing |
| High, 24 fps | `01a2737b-847a-72ba-86fc-f0a7c9dd56af` | 4.48 s | 9.44 s | 30.0 s (720 fr) | **Select** |
| High, 30 fps | `01a2737b-95f8-7c13-b56c-647d5a89009d` | 7.57 s | 10.68 s | 24.0 s (720 fr) | Reject timing |
| High, 60 fps | `01a2737b-b395-7494-b8c9-47d0ec348df1` | 3.05 s | 9.31 s | 12.0 s (720 fr) | Reject timing |
| Main, 24 fps | `01a2737b-bfb5-7ed2-8c67-bc89c700f171` | 3.43 s | 0.56 s | — | Reject decode |
| Constrained Baseline, 24 fps | `01a2737b-ccdf-7cdd-a375-476c8256ce25` | 2.24 s | 0.78 s | — | Reject decode |

- **Single multipart upload**: 90.1 MiB uploaded **once** to Archil Disk in **6.66 s** (`upload_ms: 6662`) instead of uploading 540.6 MiB across six workers, then mounted read-only (`/input`) in all six forks with matching `input_sha256` (`4e7029da...`).
- **Four playable speeds, identical packets**: Four distinct frame rates (`12.0 s`, `15.0 s`, `24.0 s`, `30.0 s`) decoded all 720 frames with the exact same `packet_digest` (`98ef6b8f...`); the 30 s hint isolated `High, 24 fps`, and the receipt verified **720/720** packets.
- **Parallel isolated race**: Parent setup took **17.49 s** (`prepare_ms: 17491`); the six isolated microVMs completed **39.97 s** of cumulative worker compute in **11.96 s** wall-clock (`race_ms: 11963` — faster than the 13.37 s local 6-way parallel race on macOS FFmpeg 9.0.1).
- **Post-teardown Disk verification**: Recorded `elapsed_ms` through download and destruction of all 7 sandboxes (`parent` + 6 forks) was **87.90 s** (`elapsed_ms: 87904`). Afterward, `recovered.mp4` and `evidence.json` were archived to Disk and `recovered.mp4` was read back to confirm `disk_readback_sha256 == output_sha256` (`c765c76c...`, `disk_verified: true`) before releasing Disk `dsk-00000000002b1f7c`.

**Local vs. Archil trade-off:** End-to-end local wall-clock time is still faster on a single workstation (`0.58 s` on the Linux fixture vs. `45.62 s` recorded `elapsed_ms` on the 225 KB sample; `13.95 s` vs. `87.90 s` on the 90.1 MiB clip) because cloud runs include upload, VM provisioning, download, and VM teardown (with post-teardown Disk archiving/readback occurring after `elapsed_ms`). Archil's Disk + Fork architecture pays off when damaged recordings are large (one upload instead of one per candidate profile), when native media parsers (FFmpeg) should inspect untrusted/malformed containers inside disposable isolated microVMs with OS-enforced read-only input mounts, and when recovery artifacts should outlive compute sandboxes on durable Disk storage (`--keep-disk`).

### Reproduce the cloud run

Cloud mode requires an Archil account and key.

1. Read decoder parameter sets and frame rates locally from up to **six** reference clips. Collapse duplicate configurations. Keep the reference movies and the optional recorder receipt on the controller.
2. Create an Archil Disk and upload the damaged MP4 **once** via `disk.put_object()` (automatic 4-way multipart upload above 16 MiB). Create one parent [Archil sandbox](https://docs.archil.com/compute/sandboxes/introduction) with that Disk mounted **read-only at `/input`**, prepare FFmpeg plus the worker and profile JSON, and **stop** the parent before forking (Archil requires sandboxes with mounted disks to be stopped before `fork()`).
3. Create one independent copy-on-write fork per distinct profile. Every fork inherits both the prepared FFmpeg toolchain and the read-only `/input` mount while writing scratch and output files to its own isolated root filesystem. Provisioning is sequential, then all repair commands run concurrently.
4. Each child reads `/input/take.mp4`, extracts complete AVC units, adds decoder configuration, remuxes without re-encoding, tries a strict full decode, and measures length and packet digests. The controller verifies that every worker saw the same input SHA-256 and keeps only a unique plausible result. With **--compare** it also downloads one rejected timing variant for a visual audit.
5. Download outputs, stop and delete all children and the parent, then persist `recovered.mp4`, `evidence.json`, and (when generated) `proof.html` to the Archil Disk under `runs/<run-id>/` and read `recovered.mp4` back from Disk to verify its SHA-256 after VM teardown. By default the Disk is deleted afterward; pass **--keep-disk** to retain the vault Disk and artifacts on Archil. Output JSON records the Disk ID, mount metadata, parent/fork IDs, tool versions, timing, and hashes.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements-archil.txt
export ARCHIL_REGION=aws-us-east-1
# Supply ARCHIL_API_KEY through your shell or secret manager, outside the project.
python3 lasttake.py sample/take.mp4 sample/refs/*.mp4 --duration 7 --receipt sample/receipt.txt --compare --archil --out cloud-run
# Optional: pass --keep-disk to retain the Archil Disk and archived run artifacts after teardown.
```

This command sends a copy of the damaged recording to Archil and can consume credits. Use the supplied test data first. The SDK version is pinned to 0.27.0. Allow capacity for a parent plus up to six children (three for the included sample). If capacity is limited, supply fewer reference clips. To smoke-test one worker, supply `sample/refs/clip-02.mp4` as the only reference. Use a fresh output directory on each run. There is no automatic fallback to local mode.

Open `cloud-run/proof.html` and look under **Recovery trials** for the parent sandbox, Disk ID / `RO /input` status, post-teardown readback badge, shared input hash, and timing breakdown. Each row shows the truncated fork ID (full IDs are in **Inspect run details** and `evidence.json`), creation time (`fork_ms`) and worker time (`ms`).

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

