"""Recover a P/S hand track using the selected participant's wrist and forearm."""
from contextlib import closing

import cv2
import numpy as np

from app.analysis.model_registry import reset_yolo_runtime
from app.analysis.torch_device import run_with_device_fallback

from ._ps_hand_search import track_search_quality
from .base_task import BaseTask


def _overlap(first, second):
    intersection = np.maximum(0, np.minimum(first[2:], second[2:]) - np.maximum(first[:2], second[:2]))
    union = np.prod(first[2:] - first[:2]) + np.prod(second[2:] - second[:2]) - np.prod(intersection)
    return np.prod(intersection) / max(union, 1)


def _participant(observations, fps, subject):
    tracks = []
    active = []
    for index, people, _ in observations:
        people = [(np.asarray(box), confidence, np.asarray(points)) for box, confidence, points in people
                  if _overlap(np.asarray(box), subject) >= .15]
        active = [track for track in active if index - track[-1][0] <= .5 * fps]
        matches = []
        for track_id, track in enumerate(active):
            _, prior, _, prior_points = track[-1]
            scale = max(prior[2:] - prior[:2])
            for person_id, (box, _, points) in enumerate(people):
                shared = (prior_points[:13, 2] > .30) & (points[:13, 2] > .30)
                if shared.sum() < 3:
                    continue
                motion = np.median(np.linalg.norm(prior_points[:13, :2][shared] - points[:13, :2][shared], axis=1))
                area = _overlap(prior, box)
                if area >= .15 and motion <= .28 * scale:
                    matches.append((area - motion / scale, track_id, person_id))
        used_tracks, used_people = set(), set()
        for _, track_id, person_id in sorted(matches, reverse=True):
            if track_id in used_tracks or person_id in used_people:
                continue
            active[track_id].append((index, *people[person_id]))
            used_tracks.add(track_id)
            used_people.add(person_id)
        for person_id, item in enumerate(people):
            if person_id not in used_people:
                track = [(index, *item)]
                tracks.append(track)
                active.append(track)

    def support(track):
        torso = [np.mean(points[[5, 6, 11, 12], 2]) for _, _, _, points in track]
        subject_overlap = np.median([_overlap(box, subject) for _, box, _, _ in track])
        return len(track) * np.mean(torso) * subject_overlap

    return max(tracks, key=support, default=[])


def _wrist_observations(person, hand, frames, fps):
    ids = [9, 7, 10, 8] if hand == "L" else [10, 8, 9, 7]
    result = np.zeros((len(frames), len(ids), 3))
    row_for_frame = {f: index for index, f in enumerate(frames)}
    for frame, _, _, points in person:
        result[row_for_frame[frame]] = points[ids]
    # Interpolate short bracketed pose gaps. Reduced confidence prevents
    # interpolated wrist locations from overriding a clear detection.
    for point in range(len(ids)):
        valid = np.flatnonzero(result[:, point, 2] >= .30)
        for first, last in zip(valid[:-1], valid[1:]):
            if last - first < 2 or frames[last] - frames[first] > .32 * fps:
                continue
            fractions = (frames[first+1:last] - frames[first]) / (frames[last] - frames[first])
            a, b = result[first, point], result[last, point]
            result[first+1:last, point, :2] = (1 - fractions[:, None]) * a[:2] + fractions[:, None] * b[:2]
            result[first+1:last, point, 2] = min(a[2], b[2]) * .65
    return result


def _distance_to_hand(point, box):
    # A wrist can lie near the edge of the hand box or just outside it.
    side = max(box[2:] - box[:2])
    outside = np.maximum(0, np.maximum(box[:2] - point, point - box[2:]))
    center = (box[:2] + box[2:]) / 2
    return (np.linalg.norm(outside) + .20 * np.linalg.norm(center - point)) / max(side, 1)


def _wrist_candidates(boxes, pose, target_side):
    wrist, elbow, other_wrist, _ = pose
    ranked = []
    for value, confidence, side in boxes:
        box = np.asarray(value)
        if min(box[2:] - box[:2]) <= 1:
            continue
        score = .55 * confidence + (.18 if side == target_side else -.12) - .25
        anchored = wrist[2] >= .30
        distance = _distance_to_hand(wrist[:2], box) if anchored else None
        if anchored:
            if distance > 1.05:
                continue
            score += 1.30 - 1.90 * distance
            if other_wrist[2] >= .4:
                opposite_distance = _distance_to_hand(other_wrist[:2], box)
                if opposite_distance + .20 < distance:
                    score -= 1.0
            forearm = wrist[:2] - elbow[:2]
            hand_direction = (box[:2] + box[2:]) / 2 - wrist[:2]
            if elbow[2] >= .4 and np.linalg.norm(forearm) >= .60 * max(box[2:] - box[:2]):
                limit = np.linalg.norm(forearm) * max(box[2:] - box[:2])
                score += .20 * np.clip(np.dot(forearm, hand_direction) / limit, -1., 1.)
        elif other_wrist[2] >= .45 and _distance_to_hand(other_wrist[:2], box) < .25:
            continue
        if score > -.40:
            ranked.append((box, side, float(score), anchored, distance))
    return sorted(ranked, key=lambda option: option[2], reverse=True)[:6]


def _wrist_track(observations, poses, fps, step, target_side):
    # A path may skip frames. Any skipped frame stays unobserved when the
    # production coverage and longest-gap gates are applied afterward.
    frames, alternatives, totals, parents = [], [], [], []
    active = []
    for (frame, _, hands), pose in zip(observations, poses, strict=True):
        active = [index for index in active if frame - frames[index] <= .5 * fps + step]
        options = _wrist_candidates(hands, pose, target_side)
        if not options:
            continue
        completed = []
        for option in options:
            box, _, score, anchored, _ = option
            center = (box[:2] + box[2:]) / 2
            size = max(box[2:] - box[:2])
            best, parent = (score, -1) if anchored else (-np.inf, -1)
            for previous in active:
                old_box = alternatives[previous][0]
                old_size = max(old_box[2:] - old_box[:2])
                hop = (frame - frames[previous]) / step
                delta = np.linalg.norm(center - (old_box[:2] + old_box[2:]) / 2) / max(old_size, size)
                ratio = abs(np.log(size / old_size))
                if delta > min(2.5, .90 + .32 * hop) or ratio > .9:
                    continue
                # Wrist evidence determines identity; continuity mainly
                # rejects jumps or switches between nearby boxes.
                transition = .26 * delta + .20 * ratio + .26 * (hop - 1)
                candidate = totals[previous] + score - transition
                if candidate > best:
                    best, parent = candidate, previous
            if np.isfinite(best):
                completed.append(len(frames))
                frames.append(frame)
                alternatives.append(option)
                totals.append(best)
                parents.append(parent)
        active.extend(completed)
    path = []
    index = int(np.argmax(totals)) if totals else -1
    while index >= 0:
        path.append((frames[index], *alternatives[index]))
        index = parents[index]
    return path[::-1]


def _sample_frames(video, start, count, step, rotation, cancelled):
    cap = cv2.VideoCapture(video)
    try:
        if not cap.isOpened():
            raise OSError("Cannot open video for wrist-guided hand localization")
        cap.set(cv2.CAP_PROP_POS_FRAMES, start)
        for index in range(count):
            if cancelled():
                raise RuntimeError("Analysis cancelled")
            if not cap.grab():
                break
            if index % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                continue
            yield index, BaseTask.correct_frame_orientation(frame, rotation)
    finally:
        cap.release()


def _batches(frames):
    batch = []
    for frame in frames:
        batch.append(frame)
        if len(batch) == 12:
            yield batch
            batch = []
    if batch:
        yield batch


def _predict(model, frames, device, size, conf, label):
    return run_with_device_fallback(
        lambda active: model.predict(frames, device=active, imgsz=size, conf=conf, verbose=False),
        device, label=label, on_cpu_fallback=lambda: reset_yolo_runtime(model),
    )


def _hand_boxes(result, scale=1., offset=(0, 0)):
    boxes = result.boxes
    coordinates = boxes.xyxy.cpu().numpy() / scale + [*offset, *offset]
    return [(box, float(confidence), int(side)) for box, confidence, side in
            zip(coordinates, boxes.conf.cpu().numpy(), boxes.cls.cpu().numpy(), strict=True)]


def _retry_regions(observations, poses, person, path, width, height):
    selected = {item[0] for item in path}
    typical = np.median([max(box[2:] - box[:2]) for _, box, *_ in path]) if path else 0.
    person_boxes = {frame: box for frame, box, _, _ in person}
    for (frame, _, _), (wrist, elbow, *_) in zip(observations, poses, strict=True):
        if frame in selected or frame not in person_boxes or wrist[2] < .35:
            continue
        box = person_boxes[frame]
        extent = max(box[2:] - box[:2])
        side = int(np.clip(max(112, .45 * extent, 3 * typical), 1, min(width, height)))
        center = wrist[:2].copy()
        arm = wrist[:2] - elbow[:2]
        length = np.linalg.norm(arm)
        if elbow[2] >= .35 and length > 1:
            center += min(.07 * side, .18 * length) * arm / length
        x, y = np.clip(np.rint(center - side / 2).astype(int), 0, [width - side, height - side])
        yield frame, (x, y, side, wrist[:2])


def _retry_hands(frames, regions, hand_model, device, observations):
    def crops():
        for index, frame in frames:
            if index in regions:
                x, y, side, wrist = regions[index]
                yield index, frame[y:y + side, x:x + side].copy(), (x, y), wrist

    by_frame = {frame: hands for frame, _, hands in observations}
    for batch in _batches(crops()):
        results, device = _predict(hand_model, [crop for _, crop, _, _ in batch], device,
                                   640, .05, "Wrist-centered YOLO hand search")
        for (index, _, offset, wrist), result in zip(batch, results, strict=True):
            hands = by_frame[index]
            for box, confidence, side in _hand_boxes(result, offset=offset):
                if (_distance_to_hand(wrist, box) <= .60 and
                        not any(side == prior_side and _overlap(box, prior) > .65
                                for prior, _, prior_side in hands)):
                    hands.append((box, confidence, side))


def recover_wrist_track(task, hand_model, pose_model, device, count, step, width, height):
    """Return detected hand boxes and diagnostics for the current task interval."""
    fps = task.video_fps
    target_side = int(task.HAND_LABEL == "Right")
    subject = task.original_bounding_box
    selection = np.array([subject["x"], subject["y"], subject["x"] + subject["width"],
                          subject["y"] + subject["height"]])
    search = np.array([0, 0, width, height])
    observations = []
    pose_device = hand_device = device

    def frames():
        return _sample_frames(task.video_file_path, task.task_start_frame_idx, count, step,
                              task.video_rotation, task._cancelled)

    with closing(frames()) as sampled:
        for batch in _batches(sampled):
            images, scales = [], []
            for _, frame in batch:
                h, w = frame.shape[:2]
                scale = min(1., 1280 / max(h, w))
                images.append(cv2.resize(frame, (round(w * scale), round(h * scale)),
                                         interpolation=cv2.INTER_AREA) if scale < 1. else frame)
                scales.append(scale)
            poses, pose_device = _predict(pose_model, images, pose_device, 960, .25, "P/S participant pose")
            hands, hand_device = _predict(hand_model, images, hand_device, 640, .05, "Wrist-guided YOLO hand search")
            for (index, _), scale, pose, hand in zip(batch, scales, poses, hands, strict=True):
                people = []
                if pose.keypoints is not None:
                    points = pose.keypoints.data.cpu().numpy().copy()
                    points[:, :, :2] /= scale
                    people = list(zip(pose.boxes.xyxy.cpu().numpy() / scale,
                                      pose.boxes.conf.cpu().numpy(), points, strict=True))
                observations.append((index, people, _hand_boxes(hand, scale)))

    sampled_indices = np.array([index for index, _, _ in observations])
    person = _participant(observations, fps, selection)
    poses = _wrist_observations(person, "R" if target_side else "L", sampled_indices, fps)
    path = _wrist_track(observations, poses, fps, step, target_side)
    boxes = [(frame, box) for frame, box, *_ in path]
    initial = track_search_quality(boxes, count, step, fps, search, width, height)
    attempts = [{"association": "participant_wrist", **initial}]
    if not initial["pass"]:
        regions = dict(_retry_regions(observations, poses, person, path, width, height))
        if regions:
            with closing(frames()) as sampled:
                _retry_hands(sampled, regions, hand_model, hand_device, observations)
            boxes = [(frame, box) for frame, box, *_ in _wrist_track(observations, poses, fps, step, target_side)]
            attempts.append({"association": "wrist_centered_retry", "retry_regions": len(regions),
                             **track_search_quality(boxes, count, step, fps, search, width, height)})
    return boxes, attempts
