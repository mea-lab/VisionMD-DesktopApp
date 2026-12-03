#!/usr/bin/env python3
"""Batch-run VisionMD task models for stable, detected person candidates.

The per-candidate result JSON is produced by the same task class used by the
desktop app and can therefore be imported in its Task Details view.
"""
import argparse
import importlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

# The script is intentionally runnable by path from any working directory.
# Bootstrap Django before importing VisionMD modules or DRF response classes.
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "VideoAnalysisToolBackend.settings")
import django
django.setup()

import cv2
import numpy as np
from django.conf import settings
from django.test import RequestFactory
from rest_framework.response import Response
from ultralytics import YOLO
from app.analysis.gait_visibility import full_person_visible, visible_ranges
from app.analysis.analysis_quality import assess_analysis_quality
from app.analysis.model_registry import reset_yolo_runtime
from app.analysis.torch_device import preferred_device, run_with_device_fallback
from batch_processing.export_results import export_companions
from batch_processing.lower_limb_selection import (
    LOWER_LIMB_TASKS, apply_context_penalties, leg_keypoint_confidence, movement_metrics, selection_score,
    review_reasons, save_selection_overlay,
)
from batch_processing.result_flags import (
    HAND_TASKS, hand_review_reasons, hand_selection_score, hand_task_candidate, jump_reason,
)
from app.views.upload_video import (
    normalize_video, get_rotation, _fast_cfr_probe,
    probe_decoded_video_timing,
)

TASKS = {
    "finger_tap_left": "Finger Tap Left",
    "finger_tap_right": "Finger Tap Right",
    "gait": "Gait",
    "hand_movement_left": "Hand Movement Left",
    "hand_movement_right": "Hand Movement Right",
    "hand_pronation_left": "Hand Pronation Left",
    "hand_pronation_right": "Hand Pronation Right",
    "hand_tremor_left_elbow_extended": "Hand Tremor Left Elbow Extended",
    "hand_tremor_right_elbow_extended": "Hand Tremor Right Elbow Extended",
    "leg_agility_left": "Leg agility Left",
    "leg_agility_right": "Leg agility Right",
    "toe_tapping_left": "Toe tapping Left",
    "toe_tapping_right": "Toe tapping Right",
}
VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".mkv", ".m4v"}
DEFAULT_NORM_STRATEGY = {
    "hand_movement_left": "PALMSIZE",
    "hand_movement_right": "PALMSIZE",
}

def iou(a, b):
    ax1, ay1, ax2, ay2 = a["box"]; bx1, by1, bx2, by2 = b["box"]
    inter = max(0, min(ax2,bx2)-max(ax1,bx1))*max(0, min(ay2,by2)-max(ay1,by1))
    union = (ax2-ax1)*(ay2-ay1)+(bx2-bx1)*(by2-by1)-inter
    return inter/union if union else 0

def centre_distance(a, b, diagonal):
    ac=np.array([(a["box"][0]+a["box"][2])/2,(a["box"][1]+a["box"][3])/2])
    bc=np.array([(b["box"][0]+b["box"][2])/2,(b["box"][1]+b["box"][3])/2])
    return float(np.linalg.norm(ac-bc)/diagonal)

def pose_distance(a, b, diagonal):
    ka,kb=a.get("keypoints"),b.get("keypoints")
    if ka is None or kb is None: return 1.
    valid=(ka[:,2]>.25)&(kb[:,2]>.25)
    return float(np.linalg.norm(ka[valid,:2]-kb[valid,:2],axis=1).mean()/diagonal) if valid.sum()>=3 else 1.

def static_box(observations, width, height, padding):
    boxes=np.asarray([x["box"] for x in observations],dtype=float)
    x1,y1=np.quantile(boxes[:,:2],.05,axis=0); x2,y2=np.quantile(boxes[:,2:],.95,axis=0); bw,bh=x2-x1,y2-y1
    return [int(round(x)) for x in (max(0,x1-padding*bw),max(0,y1-padding*bh),min(width,x2+padding*bw),min(height,y2+padding*bh))]

def prepare_analysis_video(video, root):
    """Return the video to analyse.

    Constant-frame-rate input (proven from packet timestamps) without
    rotation metadata is analysed as is: the batch needs no browser
    playback, so there is nothing to convert.  Other input gets the upload's
    frame-preserving CFR normalization (``preserve_cfr=True``, as in
    upload_video), which also bakes rotation into the pixels."""
    if not get_rotation(str(video)) and _fast_cfr_probe(str(video)) is not None:
        return Path(video)
    destination=root/"normalized_inputs"/video.name
    destination.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(video,destination)
    normalized=normalize_video(str(destination),add_audio=False,preserve_cfr=True)
    return Path(normalized["path"])

def discover(video, model, sample_fps, device, imgsz, conf, min_coverage, padding, gait_visibility=False):
    """Static-ROI association method from discover_person_candidates.py."""
    cap=cv2.VideoCapture(str(video))
    if not cap.isOpened(): raise FileNotFoundError(video)
    count,duration=probe_decoded_video_timing(str(video)); fps=count/duration
    width,height=int(cap.get(3)),int(cap.get(4))
    device=preferred_device(device)
    step=1 if gait_visibility else max(1,round(fps/sample_fps)); diagonal=float(np.hypot(width,height)); tracks=[]; frame=sample=0
    while True:
        ok,image=cap.read()
        if not ok: break
        if frame % step: frame+=1; continue
        def predict(active_device):
            return model.predict(image,classes=[0],conf=conf,imgsz=imgsz,
                                 device=active_device,verbose=False)[0]
        result,device=run_with_device_fallback(
            predict,device,label="batch YOLO person detection",
            on_cpu_fallback=lambda: reset_yolo_runtime(model))
        boxes=result.boxes.xyxy.cpu().numpy() if result.boxes else np.empty((0,4)); scores=result.boxes.conf.cpu().numpy() if result.boxes else []
        keypoints=result.keypoints.data.cpu().numpy() if result.keypoints is not None else []
        detections=[{"box":box.tolist(),"confidence":float(scores[i]),"keypoints":keypoints[i] if len(keypoints) else None,"sample":sample,"frame":frame} for i,box in enumerate(boxes)]
        pairs=[]
        for ti,track in enumerate(tracks):
            prior=track["observations"][-1]
            if sample-prior["sample"] <= (max(3, round(.5*fps)) if gait_visibility else 3):
                for di,det in enumerate(detections):
                    overlap,distance=iou(prior,det),centre_distance(prior,det,diagonal); pose=pose_distance(prior,det,diagonal)
                    if overlap>=.03 or distance<.16: pairs.append((.55*overlap+.25*max(0,1-3*distance)+.20*max(0,1-3*pose),ti,di))
        used_t,used_d=set(),set()
        for score,ti,di in sorted(pairs,reverse=True):
            if score>=.22 and ti not in used_t and di not in used_d:
                tracks[ti]["observations"].append(detections[di]); used_t.add(ti); used_d.add(di)
        for di,det in enumerate(detections):
            if di not in used_d: tracks.append({"observations":[det]})
        sample+=1; frame+=1
    cap.release()
    if frame!=count:
        raise RuntimeError(
            f"OpenCV decoded {frame} frames from the normalized video, but "
            f"FFprobe counted {count}. Refusing to export a misaligned project.")
    candidates=[]
    for n,track in enumerate(tracks,1):
        coverage=len(track["observations"])/max(1,sample)
        if coverage < min_coverage:
            continue
        candidate={"candidate_id":f"candidate_{n:03d}","bbox_xyxy":static_box(track["observations"],width,height,padding),"coverage":round(coverage,4),"mean_confidence":round(float(np.mean([x["confidence"] for x in track["observations"]])),4)}
        candidate["leg_keypoint_conf"]=leg_keypoint_confidence(track["observations"])
        if gait_visibility:
            observations=track["observations"]
            observed_frames=np.array([o["frame"] for o in observations])
            boxes=np.asarray([o["box"] for o in observations])
            dense=np.column_stack([np.interp(np.arange(count),observed_frames,boxes[:,j]) for j in range(4)])
            candidate["subject_bounding_boxes"]=[{"frameNumber":i,"data":[{"id":candidate["candidate_id"],"x":float(box[0]),"y":float(box[1]),"width":float(box[2]-box[0]),"height":float(box[3]-box[1]),"Subject":True}]} for i,box in enumerate(dense)]
            eligible=np.zeros(count,dtype=bool)
            for observation in observations:
                eligible[observation["frame"]]=full_person_visible(observation["keypoints"],observation["box"],width,height)
            candidate["full_person_visibility"]={"version":"gait-full-person-v1","method":"every decoded frame: head landmark and both ankles, confidence >0.25, body/head/shoe edge margins; missing detections excluded","frame_ranges":visible_ranges(eligible),"eligible_frame_count":int(eligible.sum()),"excluded_frame_count":int(count-eligible.sum()),"frame_count":count}
        candidates.append(candidate)
    return {"fps":fps,"width":width,"height":height,"frame_count":count,
            "duration":duration,"rotation":get_rotation(str(video)),
            "candidates":candidates}

def task_class(key):
    module=importlib.import_module(f"app.analysis.tasks.{key}")
    return getattr(module,"".join(x.capitalize() for x in key.split("_"))+"Task")

def stage(video, info, root):
    folder=root/"video_uploads"/uuid.uuid4().hex; folder.mkdir(parents=True); target=folder/video.name
    try: os.symlink(video.resolve(),target)
    except OSError: shutil.copy2(video,target)
    metadata={"fps":info["fps"],"rotation":info["rotation"],
              "video_name":video.name,"frame_count":info["frame_count"],
              "source_frame_count":info["frame_count"],
              "source_duration":info["duration"]}
    (folder/"metadata.json").write_text(json.dumps({"metadata":metadata}))
    return folder.name

def analyze(video, info, candidate, key, height_cm, norm_strategy, root):
    video_id=stage(video,info,root); x1,y1,x2,y2=candidate["bbox_xyxy"]; duration=info["duration"]
    data={"boundingBox":{"x":x1,"y":y1,"width":x2-x1,"height":y2-y1},"task_name":TASKS[key],"start_time":0.,"end_time":duration,"norm_strategy":norm_strategy}
    if key=="gait":
        if height_cm is None: raise ValueError("--height-cm is required for gait")
        data.update({"full_video":True,"id":candidate["candidate_id"],"height":height_cm,"subject_bounding_boxes":[{"frameNumber":i,"data":[{"id":candidate["candidate_id"],"x":x1,"y":y1,"width":x2-x1,"height":y2-y1,"Subject":True}]} for i in range(info["frame_count"])]})
    if key=="gait":
        if "full_person_visibility" not in candidate:
            raise ValueError("Gait batch analysis requires head/feet visibility screening.")
        if not candidate["full_person_visibility"].get("frame_ranges"):
            raise ValueError("No frames show the full person (head and both feet).")
        data["full_person_visibility"]=candidate["full_person_visibility"]
        data["subject_bounding_boxes"]=candidate["subject_bounding_boxes"]
    request=RequestFactory().post("/",{"json_data":json.dumps(data)}); request.GET=request.GET.copy(); request.GET["id"]=video_id
    result=task_class(key)().api_response(request)
    if isinstance(result,Response): raise RuntimeError(result.data)
    return result

def quality(result):
    radar=result.get("radarTable") or {}; candidates=[]  # None when no complete cycles were found
    line=result.get("linePlot",{})
    if isinstance(line,dict): candidates.append(line.get("data",[]))
    signals=result.get("signals",{})
    if isinstance(signals,dict): candidates.extend(signals.values())
    numeric=[]
    for values in candidates:
        try:
            array=np.asarray(values,dtype=float).reshape(-1)
        except (TypeError,ValueError):
            continue
        if array.size: numeric.append(array)
    signal=max(numeric,key=lambda value:value.size,default=np.empty(0,dtype=float))
    amplitude=float(np.ptp(signal)) if signal.size else 0.; frequency=float(radar.get("Frequency",0)); peaks=len(result.get("peaks",{}).get("data",[]))
    # A flat non-gait trace is not a movement candidate.  Gait has a different
    # result schema and is left to its own task pipeline to validate.
    if signal.size and amplitude <= 1e-8:
        raise ValueError("discarded: no measurable movement in the analyzed signal")
    return round(100*min(1,amplitude)+20*min(peaks,6)+10*min(frequency,5),3),{"signal_amplitude":amplitude,"frequency_hz":frequency,"peaks":peaks}

def project_snapshot(video, info, candidate, key, norm_strategy, result):
    """Build a complete document accepted by Home -> Load Project JSON."""
    x1,y1,x2,y2=candidate["bbox_xyxy"]; duration=info["duration"]
    person_id=1
    box={"id":person_id,"x":x1,"y":y1,"width":x2-x1,"height":y2-y1,"Subject":True}
    bounding_boxes=[{"frameNumber":item["frameNumber"],"data":[dict(person,id=person_id) for person in item["data"]]} for item in candidate["subject_bounding_boxes"]] if candidate.get("subject_bounding_boxes") else [{"frameNumber":frame,"data":[dict(box)]} for frame in range(info["frame_count"])]
    persons=[{"id":person_id,"name":"Person 1","frameNumber":0,"timestamp":"0.00","isSubject":True}]
    task={"id":1,"name":TASKS[key],"start":0.0,"end":duration,
          "x":x1,"y":y1,"box_width":x2-x1,"box_height":y2-y1,
          "norm_strategy":norm_strategy,"full_video":True,"data":result}
    return {"format":"visionmd-project","version":1,
            "video":{"name":video.name,"fps":info["fps"],
                     "frame_count":info["frame_count"],"duration":duration,
                     "width":info["width"],"height":info["height"],
                     "rotation":info["rotation"]},
            "data":{"fps":info["fps"],"persons":persons,
                    "boundingBoxes":bounding_boxes,"tasks":[task]}}

TASK_CODES={("LA","L"):"leg_agility_left",("LA","R"):"leg_agility_right",
            ("TT","L"):"toe_tapping_left",("TT","R"):"toe_tapping_right",
            ("FT","L"):"finger_tap_left",("FT","R"):"finger_tap_right",
            ("HM","L"):"hand_movement_left",("HM","R"):"hand_movement_right"}
TASK_FOLDER={task:f"{code}_{side}" for (code,side),task in TASK_CODES.items()}

def infer_task(video):
    """Task from a file name such as 001-031_Visit2_TT_R.mp4 (``auto`` mode)."""
    import re
    match=re.search(r"_(LA|TT|FT|HM)_([LR])(?:_|$)",video.stem)
    return TASK_CODES.get(match.groups()) if match else None

def candidate_summary(entry):
    c=entry.get("candidate") or {}
    return {"candidate_id":c.get("candidate_id"),"bbox_xyxy":c.get("bbox_xyxy"),
            "coverage":c.get("coverage"),"mean_confidence":c.get("mean_confidence"),
            "leg_keypoint_conf":c.get("leg_keypoint_conf"),"status":entry.get("status"),
            "reason":entry.get("reason"),"quality_score":entry.get("quality_score"),
            "movement":entry.get("movement")}

def process_video(video, task, model, args, output_dir):
    norm_strategy=args.norm_strategy or DEFAULT_NORM_STRATEGY.get(task,"INDEXSIZE")
    stem=f"{video.stem}_{task}"
    manifest_path=output_dir/f"{stem}_manifest.json"
    if args.resume and manifest_path.exists():
        try:
            if json.loads(manifest_path.read_text()).get("status")=="completed":
                print(f"{video.name}: already completed, skipped"); return
        except json.JSONDecodeError: pass
    # One workspace per video so normalized copies do not accumulate.
    with tempfile.TemporaryDirectory(prefix="visionmd-batch-") as temporary:
        settings.MEDIA_ROOT=temporary
        analysis_video=prepare_analysis_video(video,Path(temporary))
        info=discover(analysis_video,model,args.sample_fps,args.device,args.imgsz,args.conf,args.min_coverage,args.padding,task=="gait"); entries=[]
        lower_limb=task in LOWER_LIMB_TASKS; hand=task in HAND_TASKS
        for candidate in info["candidates"]:
            if hand: candidate=hand_task_candidate(candidate)
            entry={"candidate":candidate}
            try:
                result=analyze(analysis_video,info,candidate,task,args.height_cm,norm_strategy,Path(temporary))
                result["analysisQuality"]=assess_analysis_quality(result)
                score,metrics=quality(result)
                if task=="gait":
                    score=float(sum(segment.get("step_count",0) for segment in result.get("segment_metrics",[])))
                    metrics["full_person_visible_frames"]=candidate["full_person_visibility"]["eligible_frame_count"]
                if lower_limb:
                    entry["movement"]=movement_metrics(result,task,info["fps"])
                    score=entry["movement"]["selection_score"]=selection_score(entry["movement"],candidate)
                if hand:
                    score=hand_selection_score(result,candidate)
                entry.update(result=result,status="accepted",quality_score=score,quality=metrics)
            except Exception as exc: entry.update(status="discarded",reason=str(exc))
            entries.append(entry)
        if lower_limb: apply_context_penalties(entries,info,task,analysis_video)
        entries.sort(key=lambda x:x.get("quality_score",-1),reverse=True)
        accepted=[entry for entry in entries if entry.get("status")=="accepted"]
        # Remove candidate-specific artifacts made by older versions
        # for this exact video/task before writing the selected result.
        for legacy in output_dir.glob(f"{video.stem}_candidate_*_{task}*"):
            if legacy.is_file(): legacy.unlink()
        video_meta={"fps":info["fps"],"width":info["width"],"height":info["height"],
                    "frame_count":info["frame_count"],"duration":info["duration"],"rotation":info["rotation"]}
        if accepted:
            selected=accepted[0]; result=selected["result"]; candidate=selected["candidate"]
            output=output_dir/f"{stem}.json"
            output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
            project_output=output_dir/f"{stem}_visionmd_project.json"
            snapshot=project_snapshot(video,info,candidate,task,norm_strategy,result)
            project_output.write_text(json.dumps(snapshot,indent=2,allow_nan=False)+"\n")
            companions=export_companions(result,output,fps=info["fps"],
                task=TASKS[task],video=video.name,candidate=None)
            manifest={"video":str(video),"task":task,"status":"completed",
                "result_json":str(output),"project_json":str(project_output),
                **companions,"analysis_quality":result["analysisQuality"]["status"],
                "video_metadata":video_meta}
            if hand:
                reasons=hand_review_reasons(task,selected,accepted[1] if len(accepted)>1 else None,info)
                manifest.update(selected_candidate=candidate["candidate_id"],
                    selection_method="hand movement x person confidence (result_flags.py)",
                    needs_review=bool(reasons),review_reasons=reasons,
                    hand_selection=result.get("handSelectionQuality"),
                    candidates=[candidate_summary(e) for e in entries])
            if lower_limb:
                reasons=review_reasons(task,selected,accepted[1] if len(accepted)>1 else None,info)
                jump=jump_reason(result,info["height"])
                if jump: reasons.append(jump)
                overlay=save_selection_overlay(analysis_video,info,entries,selected,output_dir/f"{stem}_selection.jpg")
                manifest.update(selected_candidate=candidate["candidate_id"],
                    selection_method="movement_score (lower_limb_selection.py)",
                    needs_review=bool(reasons),review_reasons=reasons,selection_overlay=overlay,
                    signal_version=result.get("signal_version"),
                    candidates=[candidate_summary(e) for e in entries])
            print(f"{video.name}: selected result exported"+(" (needs review)" if manifest.get("needs_review") else ""))
        else:
            reasons=[entry.get("reason","Candidate was not accepted") for entry in entries]
            manifest={"video":str(video),"task":task,"status":"failed",
                      "reason":"; ".join(reasons) or "No subject candidate was found",
                      "video_metadata":video_meta,"candidates":[candidate_summary(e) for e in entries]}
            print(f"{video.name}: no valid result")
        manifest_path.write_text(json.dumps(manifest,indent=2,default=float)+"\n")

def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument("source",type=Path); parser.add_argument("--task",choices=[*TASKS,"auto"],required=True,help="'auto' reads the task from names like <id>_LA_L.mp4 and writes into <output-dir>/<LA_L|TT_R|...>/"); parser.add_argument("--weights",type=Path,required=True); parser.add_argument("--output-dir",type=Path,required=True); parser.add_argument("--height-cm",type=float); parser.add_argument("--norm-strategy",help="Override the task default normalization"); parser.add_argument("--sample-fps",type=float,default=2.); parser.add_argument("--device",default="auto",help="Torch device: auto, cpu, cuda, cuda:N, or mps"); parser.add_argument("--imgsz",type=int,default=960); parser.add_argument("--conf",type=float,default=.25); parser.add_argument("--min-coverage",type=float,default=.20); parser.add_argument("--padding",type=float,default=.12)
    parser.add_argument("--recursive",action="store_true",help="search sub-folders of SOURCE for videos")
    parser.add_argument("--only",choices=["LA","TT","FT","HM"],nargs="+",help="with --task auto, restrict to these task codes")
    parser.add_argument("--list",type=Path,help="text file of video paths to process (overrides SOURCE scanning)")
    parser.add_argument("--resume",action="store_true",help="skip videos whose manifest says completed")
    args=parser.parse_args()
    if args.list:
        videos=[Path(line.strip()) for line in args.list.read_text().splitlines() if line.strip()]
    elif args.source.is_file():
        videos=[args.source]
    else:
        pattern=args.source.rglob("*") if args.recursive else args.source.iterdir()
        videos=sorted(p for p in pattern if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES and not p.name.startswith("._"))
    if not videos: parser.error("No supported videos found");
    if args.sample_fps<=0: parser.error("--sample-fps must be positive")
    jobs=[]
    for video in videos:
        task=infer_task(video) if args.task=="auto" else args.task
        if task is None or (args.only and TASK_FOLDER.get(task,"")[:2] not in args.only):
            continue
        output_dir=args.output_dir/TASK_FOLDER[task] if args.task=="auto" else args.output_dir
        jobs.append((video,task,output_dir))
    if not jobs: parser.error("No videos matched the requested tasks")
    print(f"{len(jobs)} videos to process")
    model=YOLO(str(args.weights)); original_root=settings.MEDIA_ROOT
    try:
        for n,(video,task,output_dir) in enumerate(jobs,1):
            output_dir.mkdir(parents=True,exist_ok=True)
            print(f"[{n}/{len(jobs)}] {video.name} -> {task}",flush=True)
            try:
                process_video(video,task,model,args,output_dir)
            except Exception as exc:
                # One unreadable video must not stop a long batch.
                (output_dir/f"{video.stem}_{task}_manifest.json").write_text(json.dumps(
                    {"video":str(video),"task":task,"status":"failed","reason":f"{type(exc).__name__}: {exc}"},indent=2)+"\n")
                print(f"{video.name}: FAILED {type(exc).__name__}: {exc}",flush=True)
    finally: settings.MEDIA_ROOT=original_root

if __name__=="__main__":
    main()
