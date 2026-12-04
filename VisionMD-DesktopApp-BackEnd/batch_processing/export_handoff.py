"""Export batch leg agility / toe tapping results as a handoff folder for another
agent, in the same layout as the pronation-supination processing handoff
(manifest.json + usable-traces.jsonl, one JSON row per clip with
[seconds, value] points).

    python batch_processing/export_handoff.py OUT_DIR \
        --clinic CLINIC_RESULTS --controls CONTROL_RESULTS_ROOT \
        --decisions review_decisions_current.csv \
        --hand-traces usable-traces.jsonl [--hand-batch FTHM_RESULTS]

Usable = completed by the batch and either reviewed "good" or not flagged for
review.  Everything else goes to excluded-clips.csv with the reason.
"""
import argparse
import csv
import glob
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

TASK_CODES = {"leg_agility_left": ("LA", "L"), "leg_agility_right": ("LA", "R"),
              "toe_tapping_left": ("TT", "L"), "toe_tapping_right": ("TT", "R"),
              "finger_tap_left": ("FT", "L"), "finger_tap_right": ("FT", "R"),
              "hand_movement_left": ("HM", "L"), "hand_movement_right": ("HM", "R")}
CLINIC_RE = re.compile(r"^(?P<subject>\d{3}[-_]\d{3})_Visit(?P<visit>\d)_")
VNDB_RE = re.compile(r"^(?P<subject>VNDB_[A-Z]+_\d+)_(?P<visit>\d{8})_")
PPB_RE = re.compile(r"^(?P<subject>PPB_CON\d+|RBD\w*?\d+)_(?P<visit>V\d)_")


def parse_name(name):
    for rx, fmt in ((CLINIC_RE, lambda m: (m["subject"].replace("_", "-"), f"V{m['visit']}")),
                    (VNDB_RE, lambda m: (m["subject"], m["visit"])),
                    (PPB_RE, lambda m: (m["subject"], m["visit"]))):
        m = rx.match(name)
        if m:
            return fmt(m)
    return name.rsplit(".", 1)[0], ""


def clip_rows(group, manifests, decisions):
    for path in sorted(manifests):
        m = json.load(open(path))
        if m.get("task") not in TASK_CODES:
            continue
        video = m["video"]
        name = os.path.basename(video)
        task, hand = TASK_CODES[m["task"]]
        subject, visit = parse_name(name)
        d = decisions.get((name, m["task"]))
        if m.get("status") != "completed":
            status, reason = "failed", m.get("reason") or "analysis failed"
        elif d:
            status, reason = f"reviewed_{d['decision']}", d.get("note", "").strip()
        elif m.get("needs_review"):
            status, reason = "flagged_not_reviewed", "; ".join(m.get("review_reasons") or [])
        else:
            status, reason = "not_flagged", ""
        yield {"group": group, "subject": subject, "visit": visit, "task": task, "hand": hand,
               "video_path": video, "status": status, "reason": reason,
               "reviewer_note": (d or {}).get("note", "").strip(),
               "batch_flags": m.get("review_reasons") or [],
               "result_json": m.get("result_json"), "project_json": m.get("project_json"),
               "fps": (m.get("video_metadata") or {}).get("fps")}


def same_hand(new_json, old_json):
    """True when two results track the same hand (median essential-point
    distance under one normalization unit)."""
    import numpy as np
    a, b = json.load(open(new_json)), json.load(open(old_json))
    d = [((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** .5
         for fa, fb in zip(a.get("landMarks") or [], b.get("landMarks") or []) if fa and fb
         for p, q in zip(fa, fb)]
    factor = b.get("normalization_factor") or a.get("normalization_factor") or 1
    return bool(d) and float(np.median(d)) / factor < 1


def usable(row):
    return row["status"] in ("reviewed_good", "not_flagged")


def trace(row):
    res = json.load(open(row["result_json"]))
    lp = res.get("linePlot") or {}
    points = [[round(float(t), 6), None if v is None else float(v)]
              for t, v in zip(lp.get("time") or [], lp.get("data") or [])]
    return {
        "id": f"{row['group']}/{os.path.basename(row['video_path'])}/{row['task']}_{row['hand']}",
        "dataset": row["group"], "subject": row["subject"], "visit": row["visit"],
        "task": row["task"], "hand": row["hand"], "video_path": row["video_path"],
        "review_status": row["status"], "reviewer_note": row["reviewer_note"],
        "batch_flags": row["batch_flags"],
        "trace_source": {"kind": "visionmd_batch_result", "source_path": row["result_json"],
                         "project_path": row["project_json"],
                         "signal_version": res.get("signal_version")},
        "fps": row["fps"], "normalization_factor": res.get("normalization_factor"),
        "features": res.get("radarTable"),
        "points": points,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--clinic", type=Path, required=True)
    ap.add_argument("--controls", type=Path, required=True, help="folder with VNDB/ and RBD_CON/")
    ap.add_argument("--decisions", type=Path, required=True)
    ap.add_argument("--hand-traces", type=Path, required=True,
                    help="usable-traces.jsonl of the FT/HM/PS handoff (hand-validated)")
    ap.add_argument("--hand-reviewed", type=Path,
                    help="FT/HM batch results the review decisions were made on; a decision carries "
                         "over to --hand-batch only where both track the same hand")
    ap.add_argument("--hand-batch", type=Path, help="batch FT/HM results (exported too; the hand-validated "
                                                    "handoff stays the reference for FT/HM)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    decisions = {(r["video_name"], r["task"]): r for r in csv.DictReader(open(a.decisions))}
    rows = []
    for t in ("LA_L", "LA_R", "TT_L", "TT_R"):
        rows += clip_rows("clinic", glob.glob(str(a.clinic / t / "*_manifest.json")), decisions)
    for g in ("VNDB", "RBD_CON"):
        rows += clip_rows(g, glob.glob(str(a.controls / g / "*" / "*_manifest.json")), decisions)
    hand_rows = []
    if a.hand_batch:
        for t in ("FT_L", "FT_R", "HM_L", "HM_R"):
            hand_rows += clip_rows("clinic", glob.glob(str(a.hand_batch / t / "*_manifest.json")), decisions)
        if a.hand_reviewed:
            for r in hand_rows:
                if not r["status"].startswith("reviewed_") or not r.get("result_json"):
                    continue
                old = a.hand_reviewed / Path(r["result_json"]).parent.name / Path(r["result_json"]).name
                if not (old.is_file() and os.path.isfile(r["result_json"]) and same_hand(r["result_json"], old)):
                    r["reason"] = f"result changed since it was {r['status'].replace('_', ' ')}; review again"
                    r["status"] = "changed_since_review"

    # Copy every completed result JSON into json/<group>/<TASK>_<HAND>/.
    for r in rows + hand_rows:
        r["usable"] = "yes" if usable(r) else "no"
        r["json"] = ""
        if r["status"] != "failed" and r.get("result_json") and os.path.isfile(r["result_json"]):
            rel = Path("json") / r["group"] / f"{r['task']}_{r['hand']}" / os.path.basename(r["result_json"])
            (a.out / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(r["result_json"], a.out / rel)
            r["json"] = str(rel)

    with open(a.out / "usable-traces.jsonl", "w") as f:
        for r in rows + hand_rows:
            if usable(r):
                t = trace(r)
                t["json"] = r["json"]
                f.write(json.dumps(t, allow_nan=False) + "\n")
    fields = ["group", "subject", "visit", "task", "hand", "usable", "status", "reason", "json",
              "video_path", "result_json"]
    with open(a.out / "excluded-clips.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in rows + hand_rows if not usable(r))
    with open(a.out / "all-clips-index.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields + ["reviewer_note", "project_json"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows + hand_rows)

    # Completeness: FT/HM/PS from the hand-validated handoff, LA/TT usable here.
    slots = defaultdict(set)
    for line in open(a.hand_traces):
        r = json.loads(line)
        slots[(r["subject"], r["visit"])].add(f"{r['task']}_{r['hand']}")
    for r in rows:
        if r["group"] == "clinic" and usable(r):
            slots[(r["subject"], r["visit"])].add(f"{r['task']}_{r['hand']}")
    hand = {f"{t}_{h}" for t in ("FT", "HM", "PS") for h in "LR"}
    legs = {f"{t}_{h}" for t in ("LA", "TT") for h in "LR"}
    subjects = sorted({s for s, _ in slots if re.fullmatch(r"\d{3}-\d{3}", s)})

    def complete(s, visits, need):
        return all(need <= slots[(s, v)] for v in visits)

    combos = {"V1": ["V1"], "V2": ["V2"], "V4": ["V4"], "V6": ["V6"], "V2_and_V6": ["V2", "V6"],
              "V2_V4_V6": ["V2", "V4", "V6"], "all_four_visits": ["V1", "V2", "V4", "V6"]}
    complete_hand = {k: [s for s in subjects if complete(s, v, hand)] for k, v in combos.items()}
    complete_all = {k: [s for s in subjects if complete(s, v, hand | legs)] for k, v in combos.items()}

    counts = Counter((r["group"], r["task"], "usable" if usable(r) else "excluded") for r in rows + hand_rows)
    manifest = {
        "schema_version": 1,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "contents": "VisionMD batch result JSONs: leg agility (LA) and toe tapping (TT) for clinic subjects and "
                    "controls (VNDB, RBD_CON)" + (", finger tapping (FT) and hand movement (HM) for clinic subjects"
                                                   if hand_rows else "") +
                    ", plus all-five-task completeness combined with the hand-validated FT/HM/PS handoff.",
        "usable_traces_jsonl": str((a.out / "usable-traces.jsonl").resolve()),
        "hand_validated_handoff": str(a.hand_traces.resolve()),
        "instructions": [
            "json/<dataset>/<TASK>_<HAND>/ holds the full VisionMD result JSON of every completed clip "
            "(linePlot = normalized signal, peaks/valleys, radarTable = features, landMarks/allLandMarks, "
            "normalization_factor). all-clips-index.csv maps each clip to its JSON and says whether it is usable.",
            "usable-traces.jsonl repeats the usable clips one per line (dataset, subject, visit, task, hand L/R, json path, points, features).",
            "Each point is [seconds on the source video clock, normalized signal value]; the batch analyses the whole clip from 0 s.",
            "LA signal (v2): shoulder-midpoint to knee distance below its 95th percentile, scaled by torso length (97.5th percentile). "
            "TT signal (v2): heel minus toe height of the tapping foot above its 5th percentile, scaled by the non-tapping leg's knee-to-ankle length.",
            "features holds the VisionMD radar-table features computed by the app's PeakfinderSignalAnalyzer on these points.",
            "review_status: reviewed_good (a person checked it) or not_flagged (the batch raised no review flag; not inspected by a person).",
            "reviewer_note may ask for a trim (e.g. 'trial starts at 4s'); trims are NOT applied to points or features.",
            ("FT/HM here are automatic batch results over the whole clip (moving-hand selection). The hand-validated "
             "FT/HM/PS handoff (hand_validated_handoff) uses trimmed, hand-checked windows and stays the reference "
             "for FT/HM/PS; PS is not in this export." if hand_rows else
             "FT, HM and PS are not in this export: use the hand-validated handoff (hand_validated_handoff)."),
            "excluded-clips.csv lists clips that are not usable (reviewed bad/unsure, flagged but not reviewed, failed) with the reason; their JSONs are still in json/ when the analysis completed.",
            "Subject and visit come from the file name: clinic 001-002 / V2; VNDB_HC_001 / recording date; PPB_CON002 / V1.",
        ],
        "usable_rule": "completed by the batch and (reviewed good or not flagged for review)",
        "completeness_rule": "A visit is complete when every required task-hand slot has a usable clip. "
                             "FT/HM/PS: any row in the hand-validated handoff. LA/TT: usable rows here.",
        "required_slots_hand_tasks": sorted(hand),
        "required_slots_all_tasks": sorted(hand | legs),
        "clip_counts": {f"{g}/{t}/{u}": n for (g, t, u), n in sorted(counts.items())},
        "complete_subject_counts_hand_tasks": {k: len(v) for k, v in complete_hand.items()},
        "complete_subject_counts_all_five_tasks": {k: len(v) for k, v in complete_all.items()},
        "complete_subjects_all_five_tasks": complete_all,
        "complete_subjects_hand_tasks": complete_hand,
    }
    (a.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(json.dumps({k: manifest[k] for k in ("clip_counts", "complete_subject_counts_hand_tasks",
                                               "complete_subject_counts_all_five_tasks")}, indent=1))


if __name__ == "__main__":
    main()
