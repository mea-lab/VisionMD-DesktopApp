"""Compare batch finger-tapping / hand-movement results with hand-validated
VisionMD exports.

    python batch_processing/compare_with_validated.py VALIDATED_ROOT BATCH_RESULTS --out compare.csv

Hand-validated exports are the app's JSON files saved next to each clip
(``<clip>_Finger Tap Left.json``, ``<clip>_Hand Movement Right.json``...).
They cover a hand-trimmed window of the clip; the batch analyses the whole
clip.  For every clip four feature sets are compared, so that differences can
be attributed:

  A  stored     features stored in the validated export
  B  recomputed current code on the validated landmarks, validated window
                (A vs B: code changes since validation)
  C  batch/win  current code on the batch landmarks, validated window
                (B vs C: landmark differences - detector, crop, hand choice)
  D  batch/full batch result over the whole clip
                (C vs D: effect of not trimming the window)

Landmark agreement in the validated window: median distance between the
validated and batch fingertip positions, in normalisation-factor units
(a large value means the batch tracked another hand or person).
"""

import argparse
import csv
import glob
import importlib
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "VideoAnalysisToolBackend.settings")
import django  # noqa: E402

django.setup()

TASKS = {"Finger Tap Left": "finger_tap_left", "Finger Tap Right": "finger_tap_right",
         "Hand Movement Left": "hand_movement_left", "Hand Movement Right": "hand_movement_right"}
FEATURES = ["MeanAmplitude", "MeanSpeed", "MeanOpeningSpeed", "MeanClosingSpeed", "Frequency",
            "MeanCycleDuration", "CVCycleDuration", "CVAmplitude", "AmplitudeDecay", "VelocityDecay",
            "NumberofPauses", "numberofHesitations"]
VALIDATED_RE = re.compile(r"^(?P<clip>.+)_(?P<task>Finger Tap (?:Left|Right)|Hand Movement (?:Left|Right))\.json$")


def make_task(key, norm_strategy):
    module = importlib.import_module(f"app.analysis.tasks.{key}")
    cls = getattr(module, "".join(p.title() for p in key.split("_")) + "Task")
    task = cls()
    task.task_norm_strategy = norm_strategy or task.task_norm_strategy or "INDEXSIZE"
    return task


def features(task, essential, full, start, end):
    """Current-code features for the given landmark frames."""
    if len(essential) < 2:
        return None, None
    try:
        factor = task.calculate_normalization_factor(full)
        out = task.get_signal_analyzer().analyze(
            normalization_factor=factor, raw_signal=task.calculate_signal(essential),
            start_time=start, end_time=end)
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    return out.get("radarTable"), factor


def fingertip_distance(a, b, factor):
    """Median distance between matching essential points, in factor units."""
    d = [math.dist(p[:2], q[:2]) for fa, fb in zip(a, b) if fa and fb
         for p, q in zip(fa, fb)]
    return float(np.median(d)) / factor if d and factor else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("validated_root", type=Path)
    ap.add_argument("batch_results", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    batch = {}
    for m in glob.glob(str(args.batch_results / "**" / "*_manifest.json"), recursive=True):
        man = json.loads(Path(m).read_text())
        if man.get("task") in TASKS.values():
            batch[(Path(man["video"]).stem, man["task"])] = man

    rows = []
    seen = set()
    # Sorted so the export saved next to its clip (".../<subject>/<visit>/")
    # wins over a copy collected in a JSON/ folder.
    for p in sorted(glob.glob(str(args.validated_root / "**" / "*.json"), recursive=True)):
        if "/VisionMD/" in p:
            continue
        m = VALIDATED_RE.match(Path(p).name)
        if not m:
            continue
        key = TASKS[m["task"]]
        clip = m["clip"]
        if (clip, key) in seen:
            continue
        seen.add((clip, key))
        row = {"clip": clip, "task": key, "validated_json": p}
        man = batch.get((clip, key))
        if not man or man.get("status") != "completed":
            row["status"] = "no batch result" if not man else f"batch {man.get('status')}"
            rows.append(row)
            continue
        val = json.loads(Path(p).read_text())
        res = json.loads(Path(man["result_json"]).read_text())
        fps = float((man.get("video_metadata") or {}).get("fps") or res.get("landmark_fps") or 30)
        norm = res.get("normalization_strategy")
        t0 = float(val["rawData"]["time"][0])
        n = len(val["landMarks"])
        t1 = t0 + n / fps
        i0 = int(round(t0 * fps)) - int(res.get("landmark_start_frame") or 0)

        task = make_task(key, norm)
        A = val.get("radarTable") or {}
        B, fB = features(task, val["landMarks"], val["allLandMarks"], t0, t1)
        bess, ball = res["landMarks"][i0:i0 + n], res["allLandMarks"][i0:i0 + n]
        C, fC = features(task, bess, ball, t0, t1)
        D = res.get("radarTable") or {}
        row.update(status="ok", fps=round(fps, 3), window_start=round(t0, 2), window_end=round(t1, 2),
                   batch_frames=len(res["landMarks"]), overlap_frames=len(bess),
                   factor_validated=val.get("normalization_factor"), factor_B=fB, factor_C=fC,
                   landmark_dist=fingertip_distance(val["landMarks"], bess, val.get("normalization_factor") or fB),
                   needs_review=man.get("needs_review"), analysis_quality=man.get("analysis_quality"))
        for name, feats in (("A", A), ("B", B), ("C", C), ("D", D)):
            for f in FEATURES:
                row[f"{name}_{f}"] = (feats or {}).get(f) if isinstance(feats, dict) else None
        rows.append(row)

    fields = sorted({k for r in rows for k in r}, key=lambda k: (k[:2] in ("A_", "B_", "C_", "D_"), k))
    with open(args.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} validated exports; {sum(r.get('status') == 'ok' for r in rows)} matched -> {args.out}")


if __name__ == "__main__":
    main()
