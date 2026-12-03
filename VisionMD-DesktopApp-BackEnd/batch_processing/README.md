# Batch analysis

Run this from `VisionMD-DesktopApp-BackEnd`. An invocation has one task and can
take one video or a folder of videos:

```bash
python batch_processing/batch_analyze.py /data/FT-right \
  --task finger_tap_right --weights /models/yolo11x-pose.pt \
  --output-dir /data/results/FT-right --device auto
```

`--device auto` is the default. It selects CUDA first, then Apple Metal (MPS),
then CPU. VisionMD enables PyTorch's native MPS CPU fallback and also retries a
whole model operation on CPU when PyTorch or a dependent library reports an
MPS/Metal operation as unsupported. After such a failure, new models stay on
CPU for the rest of the process instead of repeatedly failing. Use
`VISIONMD_TORCH_DEVICE=cpu` (or `--device cpu` in this batch tool) to disable
GPU inference explicitly.

Before localization or landmark inference, each input is copied into the
temporary batch workspace and normalized to a zero-based, constant-frame-rate
timeline. The source recording is never modified. Normalization preserves the
decoded frame count and aborts the video if FFmpeg and OpenCV do not agree,
preventing frame-indexed landmarks from drifting against browser playback.
FFmpeg and its matching FFprobe executable must be available on `PATH`.

For gait, also pass `--height-cm 175`. The static 5th--95th-percentile ROI is
derived with the supplied candidate-localization approach. Every stable
candidate is processed by VisionMD's existing task class. Candidates that fail
the task/pose pipeline are discarded; accepted candidates are ranked by signal
amplitude, peak count, and dominant-frequency feature.

Participant height also calibrates gait step length and speed. VisionMD applies
the versioned wearable-validation factor recorded in
`gait_quality.spatial_calibration`; timing, cadence, and step width are not
rescaled. The same metadata is stored in `gait_analysis_cache` so editing a turn
interval reproduces the original calibration without rerunning pose estimation.

Only the highest-ranked valid subject is exported. Candidate evaluation stays
internal; output filenames and the summary manifest contain no candidate list
or candidate-specific duplicates.

All task types shown by the desktop task selector are available, including
left/right pronation-supination and elbow-extended hand tremor. Use
`python batch_processing/batch_analyze.py --help` to see the exact task keys.

The batch writes one task-result JSON and one `*_visionmd_project.json` snapshot.
The snapshot can be selected directly with the desktop Home screen's **Load
Project JSON** action. The adjacent manifest records only the selected output
paths, completion status, and quality label.

## Signal and feature exports

The selected result also writes `*_signal.png` and `*_features.csv`.
The PNG overlays the same estimated technical quality label saved in
`analysisQuality`; multiple gait/tremor signals use separate panels. The
CSV has `feature,value` rows containing task/video, quality and reasons,
the original `radarTable` features, and top-level scalar gait/tremor features.
Feature names retain their original units; non-finite feature values become NA.
Landmarks, signals and internal caches remain in JSON, not the feature CSV.

The manifest records `signal_png`, `features_csv`, `result_json`,
`project_json`, and `analysis_quality` for each completed export. As with the
selected project, the highest-ranked accepted candidate also receives a PNG
and CSV without the candidate suffix. Ranking is a separate heuristic, not
the estimated technical quality label. A flat candidate can be discarded from
ranking while retaining its exported files. An inference failure has no result
to export; its exception is recorded in the manifest.

## Quality explanation

Click the Quality badge in Task Details to open a theme-aware dialog showing
the saved reasons, observed measurements, rules, and outcomes. The decision
algorithm is unchanged: fatal checks take precedence, then review warnings,
then Good. Only evaluated checks appear; early failures skip later checks.
P/S diagnostics and temporal-refinement acceptance are included when supplied.
These are technical checks, not a calibrated probability or clinical validity.

Older saved projects show their existing metrics/reasons, with an explicit
notice that detailed evidence was not recorded. New analyses and batch runs
save evidence alongside the quality label. No model rerun is performed by
opening the dialog. The generic screen uses the longest numeric signal, not
every gait/tremor channel; a Good label does not guarantee correctness.

Verification: `python -m pytest tests/test_batch_exports.py tests/test_analysis_infrastructure.py -q`
tests empty/flat/invalid/normal signals, P/S evidence, feature CSVs and PNGs
for ordinary, gait, and tremor result schemas without loading models.

## Full-person eligibility for gait

Gait localization uses pose weights (for example `yolo11n-pose.pt`) and evaluates
every decoded frame, independently of `--sample-fps`. Walking requires a visible
head landmark and both ankle landmarks above 0.25 confidence, a body box inside
the frame, and edge clearance for the top of the head and shoes. Missing or
uncertain detections are excluded; eligibility is never interpolated. Dynamic
subject boxes follow the detected walker as their image size changes.

Only continuous eligible portions of straight walking contribute gait events.
Turns and ineligible frames cannot bridge two walking segments. Short intervals
or intervals without enough events are skipped; no usable segment fails the
analysis rather than using partial-person frames. Spatial height calibration
uses only eligible poses. The result's `gait_quality.full_person_visibility` and
cache retain eligible/excluded counts and half-open frame intervals. Editing a
turn interval retains the visibility restriction. This is a conservative
automatic screen, so low-resolution or occluded recordings may lose coverage.


### Gait turn confirmation

Automatic turn detection identifies sustained body-orientation transitions and
checks surrounding movement consistency. A substantial rotation from standing
or in place can qualify without a preceding walking-direction reversal. Continued
translation in the same direction on both sides still contradicts a turnaround.
Nearby candidate windows are merged, and all separate confirmed turns are retained.
Returned boundaries estimate the orientation transition; no hidden one-second
padding is added. Each turn is excluded independently from walking measurements.
The editor supports adding/removing turns, changing their shared walking edges,
and redetecting turns from cached poses without rerunning landmark estimation.
Boundary estimates can be wrong in noisy or occluded footage and need review.


## Reviewing leg agility / toe tapping results (local review app)

`review_server.py` is a small stdlib-only web app for reviewing `LA_*` / `TT_*`
batch results: it plays each video next to its movement signal (with peaks and
cycle valleys), draws the selected subject's landmarks over the video, and
records Good / Bad / Unsure plus notes in a CSV. Result folders are only read.

```bash
.venv-visionmd-arm64/bin/python VisionMD-DesktopApp-BackEnd/batch_processing/review_server.py \
  /home/apkuser/Documents/ClinicTrialVideos/batch_process_results \
  /home/apkuser/Downloads/LegAgility_ToeTapping/batch_process_results/VNDB \
  /home/apkuser/Downloads/LegAgility_ToeTapping/batch_process_results/RBD_CON \
  --decisions /home/apkuser/Documents/ClinicTrialVideos/batch_process_results/lower_limb_review_decisions.csv \
  --port 8777
```

Open http://127.0.0.1:8777/. The server binds to 127.0.0.1 only (patient videos
never leave the machine, no external resources are loaded) and serves only files
referenced by scanned manifests. The list is re-scanned on every refresh (button),
so videos finished by a running batch appear. Decisions are upserted by
(group, video_name, task) and written atomically to the CSV.

Shortcuts (ignored while typing in the notes box): `g`/`b`/`u` = Good/Bad/Unsure
(saves and advances), `n`/`p` or Down/Up = next/previous, `Space` = play/pause,
`,` / `.` = previous/next frame. Clicking the signal plot seeks the video.
Some codecs (e.g. HEVC `.MOV`) may not play in every browser; Chrome/Chromium
generally works.
