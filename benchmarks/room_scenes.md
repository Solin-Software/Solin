# Room scene delivery benchmark

Run from the checkout root with the [development environment and prepared native runtime](../CONTRIBUTING.md#run), FFmpeg with libx264, and a hardware-accelerated graphics session. On Linux, libobs needs an X11 display with EGL. The benchmark opens no UI.

```sh
python -m benchmarks.room_scenes --json room-scenes.json
```

The runner uses `src` directly. Keep the checkout unchanged during a run. It generates the clips once in a temporary directory and launches a fresh worker with the same interpreter for each trial. Use `--ffmpeg PATH` and `--runtime DIR` to override FFmpeg on PATH and `build/runtime`.

## Workloads

The default matrix covers one and four participants with thumbnails off and on. Each of the four cases runs three times, with eight cycles per trial and a 0.65 s hold after the initial take and each cut. Use `--participants 1` or `--participants 4` and `--thumbnails off` or `--thumbnails on` to isolate a case. Thumbnails add three throttled 256×144 feeds. `--part-preview` independently adds a 960×540 private grid feed at canvas cadence.

This short check enables all private feeds.

```sh
python -m benchmarks.room_scenes --participants 4 --thumbnails on --part-preview --cycles 1 --repeats 1 --hold 0.5
```

Each worker prepares the private inputs while the application remains on air, takes Participants, then repeats **Media → PiP → Participants**. It returns to the application before releasing the session. The worker checks both output routes on each room cut and samples pixel markers across the grid and lower-right PiP inset. Every requested private feed must render, and every participant must keep decoding while Media hides the grid on both audience outputs.

```mermaid
flowchart LR
    RTP["720p H.264 over loopback"] --> Grid["Private participant grid"]
    Grid --> Graph["Room scenes in libobs"]
    Video["1080p content clip"] --> Graph
    Graph --> Program["Program raw video callback"]
    Graph --> Projection["1080p Projection render probe"]
    Grid --> Preview["Optional Part preview"]
    Graph --> Cards["Optional thumbnails"]
```

## Reading results

| Metric | Measurement |
| --- | --- |
| Prepare | From preparation submission until the grid is ready and every slot has decoded a frame. Includes the wait for RTP keyframes. A grid with placeholders alone can be ready sooner. |
| Take, cuts and return | From command submission to the first matching pixels on each output. Program uses raw callback arrival. Projection timestamps offscreen render submission and verifies pixels by delayed sparse readback. |
| Frame gaps and missing ticks | Wall-clock gaps during the switching cycles. Missing ticks are inferred from OBS timestamps at the canvas rate. OBS lagged and skipped frames are separate counters. |
| Captures | Decoder opens, sampled peak count and count after release. The worker expects one open per slot and zero remaining after release. |
| RSS and CPU | Worker only, excluding RTP senders. RSS is sampled before switching and after each hold. Cycle growth compares the last and first completed cycles. Return growth compares post-release and pre-prepare RSS. CPU is measured in core equivalents during switching. |

P50 is the median and P95 uses nearest rank. Increase `--repeats` for more independent take and return samples, or `--cycles` for more cuts and a longer memory observation window. With fewer than 20 samples, P95 is the maximum. Both counts must be positive and `--hold` must be at least 0.5 s.

`--json FILE` saves the workload settings, platform and tool versions, individual trials and per-case summaries (schema 2). For comparisons, record the source version alongside each report and keep the hardware, driver, power mode, native runtime and background load consistent.

The probes cover native compositing and decode. They exclude IPC, Qt texture import, display scanout, audio, browser behavior and remote network conditions. RSS excludes GPU allocations.
