"""Collect batch manifests into one review CSV.

    python batch_processing/summarize_manifests.py RESULTS_DIR [RESULTS_DIR ...] --out review.csv

One row per video/task: status, review flags, the selected candidate and its
movement metrics, the runner-up ratio, and video fps/resolution.
"""

import argparse
import csv
import json
from pathlib import Path


def rows_for(manifest_path):
    m = json.loads(Path(manifest_path).read_text())
    cands = m.get("candidates") or []
    accepted = [c for c in cands if c.get("status") == "accepted"]
    sel = next((c for c in cands if c.get("candidate_id") == m.get("selected_candidate")), None)
    mv = (sel or {}).get("movement") or {}
    scores = sorted((c["movement"]["movement_score"] for c in accepted if c.get("movement")), reverse=True)
    meta = m.get("video_metadata") or {}
    return {
        "VideoName": Path(m["video"]).name,
        "Task": m.get("task"),
        "Status": m.get("status"),
        "NeedsReview": "yes" if m.get("needs_review") or m.get("status") != "completed" else "no",
        "ReviewReason": "; ".join(m.get("review_reasons") or ([m["reason"]] if m.get("reason") else [])),
        "SelectedCandidate": m.get("selected_candidate"),
        "Candidates": len(cands),
        "AcceptedCandidates": len(accepted),
        "MovementScore": mv.get("movement_score"),
        "Amplitude": mv.get("amplitude"),
        "Periodicity": mv.get("periodicity"),
        "Selectivity": mv.get("selectivity"),
        "RunnerUpRatio": round(scores[0] / scores[1], 2) if len(scores) > 1 and scores[1] > 0 else "",
        "AnalysisQuality": m.get("analysis_quality"),
        "SignalVersion": m.get("signal_version"),
        "FPS": round(meta["fps"], 3) if meta.get("fps") else "",
        "Width": meta.get("width"),
        "Height": meta.get("height"),
        "ResultJSON": m.get("result_json"),
        "SelectionOverlay": m.get("selection_overlay"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rows = [rows_for(p) for d in args.results for p in sorted(d.rglob("*_manifest.json"))]
    if not rows:
        raise SystemExit("No manifests found")
    with open(args.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    flagged = sum(r["NeedsReview"] == "yes" for r in rows)
    print(f"{len(rows)} videos, {flagged} need review -> {args.out}")


if __name__ == "__main__":
    main()
