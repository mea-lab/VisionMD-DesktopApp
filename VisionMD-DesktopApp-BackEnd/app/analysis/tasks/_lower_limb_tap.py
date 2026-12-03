"""Shared implementation of the MDS-UPDRS leg agility (3.8) and toe tapping
(3.7) tasks.

Two signal definitions are available, selected with ``signal_version`` in the
request's ``json_data`` (default ``"v2"``; saved results without a
version are treated as ``"v1"`` when recalculated):

``v1`` (legacy, unchanged behaviour)
    leg agility : |shoulder_mid_y - knee_y|
    toe tapping : |shoulder_mid_y - toe_y|
    normalised by the mean shoulder-midpoint to hip-midpoint distance.

    Image y grows downwards, so these signals are largest when the limb is at
    rest and smallest at maximum lift.  The peak finder defines a cycle as
    valley -> rise -> peak -> fall -> valley, so v1 cycles are phase-shifted:
    the floor contact is treated as the cycle peak.

``v2`` (default)
    leg agility : knee lift = rest distance - |shoulder_mid - knee| (2D
                  Euclidean, as in Morinan et al. 2023 and Guarin et al.
                  2024), where the rest distance is the 95th percentile of
                  the distance over the window.  Largest at maximum lift.
    toe tapping : toe lift = (heel_y - toe_y) of the same foot, shifted so the
                  5th percentile is zero.  Referencing the heel cancels trunk
                  sway and whole-leg motion.
    normalisation (chosen on a 12 PD / 12 control development set, where
    these gave the best PD-control separation and left/right agreement):
      leg agility : 97.5th percentile of the median-filtered (15 frames)
                    shoulder-midpoint to hip-midpoint distance.
      toe tapping : median knee-to-ankle (shank) length of the *other*
                    (non-tapping) leg, from the full pose; an error is raised
                    when that knee/ankle is unavailable (no substitute
                    scale).  The non-tapping shank takes no part in the
                    movement (within-clip IQR/median 1 %; its length
                    followed the toe lift in 19 of 204 clips vs 79 for the
                    tapping-side shank); both shanks agree within ~5 %.
    The heel-to-toe (foot) length was the first toe-tapping scale but was
    dropped: in the frontal view the image foot length shrinks as the
    forefoot lifts toward the camera (within-clip correlation with the toe
    lift r = -0.98, IQR/median 17 % vs 2 % for the shank), so the scale
    depended on the tapping itself.  The thigh is foreshortened in the
    frontal view.

Essential landmark layout (``landMarks``):
    leg agility : [shoulder_mid, knee, hip_mid]                (v1 and v2)
    toe tapping : [shoulder_mid, toe, hip_mid]                 (v1)
                  [shoulder_mid, toe, hip_mid, heel]           (v2)
"""

import json
import math
import os

import cv2
import mediapipe as mp
import numpy as np
from django.conf import settings
from scipy.ndimage import median_filter

from .base_task import BaseTask
from app.analysis.detectors.mp_poseheavy_detector import PoseHeavyDetector
from app.analysis.signal_analyzers.peakfinder_signal_analyzer import PeakfinderSignalAnalyzer

SIGNAL_VERSIONS = ("v1", "v2")
DEFAULT_SIGNAL_VERSION = "v2"
LEGACY_SIGNAL_VERSION = "v1"  # results saved before signal_version existed

# MediaPipe Pose landmark indices.
MP = {
    "LEFT_SHOULDER": 11, "RIGHT_SHOULDER": 12,
    "LEFT_HIP": 23, "RIGHT_HIP": 24,
    "LEFT_KNEE": 25, "RIGHT_KNEE": 26,
    "LEFT_ANKLE": 27, "RIGHT_ANKLE": 28,
    "LEFT_HEEL": 29, "RIGHT_HEEL": 30,
    "LEFT_FOOT_INDEX": 31, "RIGHT_FOOT_INDEX": 32,
}
MP_NUM_LANDMARKS = 33
TORSO_MEDIAN_WINDOW = 15  # frames

# Essential landmark positions.
SHOULDER_MID, TARGET, HIP_MID, HEEL = 0, 1, 2, 3


def normalize_signal_version(value):
    value = str(value or DEFAULT_SIGNAL_VERSION).lower()
    if value not in SIGNAL_VERSIONS:
        raise ValueError(f"Unknown signal_version '{value}'. Expected one of {SIGNAL_VERSIONS}.")
    return value


def _is_full_pose(frame):
    return isinstance(frame, (list, tuple)) and len(frame) >= MP_NUM_LANDMARKS


def _xy(point):
    return float(point[0]), float(point[1])


def _mid(a, b):
    return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]


LEG_PAIRS = [(MP[f"LEFT_{n}"], MP[f"RIGHT_{n}"]) for n in ("HIP", "KNEE", "ANKLE", "HEEL", "FOOT_INDEX")]
# A frame's legs are swapped back when the swapped assignment fits the previous
# frame this much better, and the kept assignment moved by at least
# SWAP_MIN_MOVE shank lengths (so overlapping legs in side views do not flip on
# noise).
SWAP_RATIO = 0.5
SWAP_MIN_MOVE = 0.25


def repair_leg_swaps(frames):
    """Undo frame-level left/right leg swaps in 33-point pose frames.

    MediaPipe Pose sometimes assigns the left-leg landmarks to the right leg
    for a few frames (leg crossing the body, overlapping legs in side views).
    Each frame is compared with the last observed frame: if exchanging the
    left and right leg points fits much better, they are exchanged.  If most
    frames end up exchanged the start itself was swapped, so the labels are
    kept as detected instead.  Returns (frames, number of frames changed).
    """
    frames = [[list(p) for p in f] if _is_full_pose(f) else f for f in frames]
    shanks = [math.dist(_xy(f[MP["LEFT_KNEE"]]), _xy(f[MP["LEFT_ANKLE"]])) for f in frames if _is_full_pose(f)] + \
             [math.dist(_xy(f[MP["RIGHT_KNEE"]]), _xy(f[MP["RIGHT_ANKLE"]])) for f in frames if _is_full_pose(f)]
    shanks = [v for v in shanks if v > 0]
    if not shanks:
        return frames, 0
    scale = float(np.median(shanks))

    def cost(f, prev, swap):
        total = 0.0
        for l, r in LEG_PAIRS:
            a, b = (f[r], f[l]) if swap else (f[l], f[r])
            total += math.dist(_xy(a), _xy(prev[l])) + math.dist(_xy(b), _xy(prev[r]))
        return total / (2 * len(LEG_PAIRS))

    swapped = [False] * len(frames)
    prev = None
    for i, f in enumerate(frames):
        if not _is_full_pose(f):
            continue
        if prev is not None:
            keep, swap = cost(f, prev, False), cost(f, prev, True)
            if keep > SWAP_MIN_MOVE * scale and swap < SWAP_RATIO * keep:
                swapped[i] = True
                for l, r in LEG_PAIRS:
                    f[l], f[r] = f[r], f[l]
        prev = f
    observed = sum(_is_full_pose(f) for f in frames)
    if observed and sum(swapped) > observed / 2:
        # The consistent sequence disagrees with most raw labels: flip it all.
        for f in frames:
            if _is_full_pose(f):
                for l, r in LEG_PAIRS:
                    f[l], f[r] = f[r], f[l]
        swapped = [_is_full_pose(f) and not s for f, s in zip(frames, swapped)]
    return frames, int(sum(swapped))


def _fill_forward(values):
    """Replace None with the previous valid value (first valid value at the start)."""
    first = next((v for v in values if v is not None), 0.0)
    out, prev = [], first
    for v in values:
        if v is None:
            v = prev
        out.append(v)
        prev = v
    return out


class LowerLimbTapTask(BaseTask):
    """Base class; subclasses set SIDE ('LEFT'/'RIGHT') and MOVEMENT."""

    SIDE = None          # "LEFT" or "RIGHT"
    MOVEMENT = None      # "leg_agility" or "toe_tapping"

    def __init__(self):
        self.video_id = None
        self.video_fps = None
        self.video_rotation = None
        self.video_file_path = None
        self.video_file_name = None

        self.task_name = None
        self.task_norm_strategy = None
        self.task_start_time = None
        self.task_start_frame_idx = None
        self.task_end_time = None
        self.task_end_frame_idx = None

        self.original_bounding_box = None
        self.enlarged_bounding_box = None
        self.subject_bounding_boxes = None

        self.signal_version = DEFAULT_SIGNAL_VERSION

    # ------------------------------------------------------------------ #
    # Task description
    # ------------------------------------------------------------------ #
    @property
    def LANDMARKS(self):
        return MP

    @property
    def label(self):
        return f"{self.MOVEMENT.replace('_', ' ')} {self.SIDE.lower()}"

    def _idx(self, name):
        return MP[f"{self.SIDE}_{name}"]

    @property
    def target_name(self):
        return "KNEE" if self.MOVEMENT == "leg_agility" else "FOOT_INDEX"

    # ------------------------------------------------------------------ #
    # Pipeline
    # ------------------------------------------------------------------ #
    def api_response(self, request):
        self.prepare_video_parameters(request)
        signal_analyzer = self.get_signal_analyzer()

        essential_landmarks, all_landmarks = self.extract_landmarks()

        if self.signal_version == "v1" and self.MOVEMENT == "toe_tapping":
            # Legacy order: toe tapping normalised before gap interpolation.
            normalization_factor = self.calculate_normalization_factor(essential_landmarks)
            essential_landmarks = self.interpolate_missing_landmarks(essential_landmarks)
            all_landmarks = self.interpolate_missing_landmarks(all_landmarks)
        else:
            essential_landmarks = self.interpolate_missing_landmarks(essential_landmarks)
            all_landmarks = self.interpolate_missing_landmarks(all_landmarks)
            if self.signal_version == "v1":
                normalization_factor = self.calculate_normalization_factor(essential_landmarks)
            else:
                # Same input the landmark-edit endpoint uses, so the factor
                # does not change when the user recalculates.
                normalization_factor = self.calculate_normalization_factor(all_landmarks)

        raw_signal = self.calculate_signal(essential_landmarks)

        results = signal_analyzer.analyze(
            normalization_factor=normalization_factor,
            raw_signal=raw_signal,
            start_time=self.task_start_time,
            end_time=self.task_end_time,
        )

        output = {"File name": self.video_file_name, "Task name": self.task_name}
        output = output | results
        output["landMarks"] = essential_landmarks
        output["allLandMarks"] = all_landmarks
        output["normalization_factor"] = normalization_factor
        output["landmarkGapQuality"] = self.landmark_gap_quality
        output["legSwapQuality"] = getattr(self, "leg_swap_quality", None)
        output["signal_version"] = self.signal_version
        return output

    def prepare_video_parameters(self, request):
        video_id = request.GET.get('id', None)
        if not video_id:
            raise Exception("Video project id not provided.")

        json_raw = request.POST.get('json_data')
        if not json_raw:
            raise Exception("Missing 'json_data' in POST data")
        try:
            json_data = json.loads(json_raw)
        except json.JSONDecodeError:
            raise Exception("Invalid JSON in 'json_data'")

        folder_path = os.path.join(settings.MEDIA_ROOT, "video_uploads", video_id)
        if not os.path.isdir(folder_path):
            raise Exception("Video project folder does not exist.")
        metadata_path = os.path.join(folder_path, "metadata.json")
        if not os.path.exists(metadata_path):
            raise Exception("Metadata file for video does not exist.")
        try:
            with open(metadata_path, 'r', encoding='utf-8') as f:
                metadata = json.load(f)
        except Exception as e:
            raise Exception(f"Metadata file '{metadata_path}' cannot be decoded {e}")

        video_fps = metadata["metadata"]["fps"]
        video_rotation = metadata["metadata"]["rotation"]
        video_file_name = metadata["metadata"]["video_name"]
        video_file_path = os.path.join(settings.MEDIA_ROOT, "video_uploads", video_id, video_file_name)
        video_width, video_height = BaseTask.get_video_width_height(video_file_path, video_rotation)

        task_start_time = json_data['start_time']
        task_end_time = json_data['end_time']

        original_bounding_box = json_data['boundingBox']
        enlarged_bounding_box = BaseTask.enlarge_bounding_box(original_bounding_box, video_width, video_height)

        self.video_id = video_id
        self.video_fps = video_fps
        self.video_rotation = video_rotation
        self.video_file_name = video_file_name
        self.video_file_path = video_file_path

        self.task_name = json_data["task_name"]
        self.task_start_time = task_start_time
        self.task_end_time = task_end_time
        self.task_start_frame_idx = round(video_fps * task_start_time)
        self.task_end_frame_idx = round(video_fps * task_end_time)

        self.original_bounding_box = original_bounding_box
        self.enlarged_bounding_box = enlarged_bounding_box

        self.signal_version = normalize_signal_version(json_data.get("signal_version"))

    def get_detector(self):
        return PoseHeavyDetector().get_detector()

    def get_signal_analyzer(self):
        return PeakfinderSignalAnalyzer()

    def essential_from_pose(self, landmarks, crop):
        """Build the essential landmark list from one MediaPipe pose result."""
        x1, y1, x2, y2 = crop

        def px(lm):
            return [lm.x * (x2 - x1) + x1, lm.y * (y2 - y1) + y1]

        shoulder_mid = _mid(px(landmarks[MP["LEFT_SHOULDER"]]), px(landmarks[MP["RIGHT_SHOULDER"]]))
        hip_mid = _mid(px(landmarks[MP["LEFT_HIP"]]), px(landmarks[MP["RIGHT_HIP"]]))
        target = px(landmarks[self._idx(self.target_name)])
        essential = [shoulder_mid, target, hip_mid]
        if self.MOVEMENT == "toe_tapping" and self.signal_version == "v2":
            essential.append(px(landmarks[self._idx("HEEL")]))
        return essential

    def essential_from_points(self, points):
        """Essential landmarks from a 33-point frame already in pixel coordinates."""
        essential = [_mid(_xy(points[MP["LEFT_SHOULDER"]]), _xy(points[MP["RIGHT_SHOULDER"]])),
                     list(_xy(points[self._idx(self.target_name)])),
                     _mid(_xy(points[MP["LEFT_HIP"]]), _xy(points[MP["RIGHT_HIP"]]))]
        if self.MOVEMENT == "toe_tapping" and self.signal_version == "v2":
            essential.append(list(_xy(points[self._idx("HEEL")])))
        return essential

    def extract_landmarks(self) -> tuple:
        detector = self.get_detector()

        x1 = self.enlarged_bounding_box['x']
        y1 = self.enlarged_bounding_box['y']
        x2 = x1 + self.enlarged_bounding_box['width']
        y2 = y1 + self.enlarged_bounding_box['height']
        enlarged_coords = (x1, y1, x2, y2)

        ox1 = self.original_bounding_box['x']
        oy1 = self.original_bounding_box['y']
        ox2 = self.original_bounding_box['x'] + self.original_bounding_box['width']
        oy2 = self.original_bounding_box['y'] + self.enlarged_bounding_box['height']
        original_coords = (ox1, oy1, ox2, oy2)

        essential_landmarks, all_landmarks = [], []

        video = cv2.VideoCapture(self.video_file_path)
        video.set(cv2.CAP_PROP_POS_FRAMES, self.task_start_frame_idx)
        current_frame_idx = self.task_start_frame_idx

        while current_frame_idx < self.task_end_frame_idx:
            success, frame = video.read()
            if not success:
                break

            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            rgb_frame = BaseTask.correct_frame_orientation(rgb_frame, self.video_rotation)
            cropped_frame = rgb_frame[y1:y2, x1:x2, :].astype(np.uint8)
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cropped_frame)

            timestamp = int((current_frame_idx / self.video_fps) * 1000)
            detection_result = detector.detect_for_video(image, timestamp)

            if not detection_result.pose_landmarks:
                essential_landmarks.append([])
                all_landmarks.append([])
            else:
                landmarks = detection_result.pose_landmarks[0]
                essential_landmarks.append(self.essential_from_pose(landmarks, enlarged_coords))
                all_landmarks.append(BaseTask.get_all_landmarks_coord(landmarks, enlarged_coords, original_coords))
            current_frame_idx += 1

        video.release()
        detector.close()

        all_landmarks, swapped = repair_leg_swaps(all_landmarks)
        self.leg_swap_quality = {"version": "visionmd-leg-swap-v1", "swapped_frame_count": swapped,
                                 "frame_count": len(all_landmarks)}
        if swapped:
            essential_landmarks = [self.essential_from_points(f) if _is_full_pose(f) else []
                                   for f in all_landmarks]
        self.check_landmark_gaps(essential_landmarks, self.label)
        return essential_landmarks, all_landmarks

    # ------------------------------------------------------------------ #
    # Signal
    # ------------------------------------------------------------------ #
    def calculate_signal(self, essential_landmarks):
        if self.signal_version == "v1":
            return self._signal_v1(essential_landmarks)
        if self.MOVEMENT == "leg_agility":
            return self._signal_v2_leg_agility(essential_landmarks)
        return self._signal_v2_toe_tapping(essential_landmarks)

    @staticmethod
    def _signal_v1(essential_landmarks):
        signal, prev = [], 0
        for frame in essential_landmarks:
            if len(frame) < 2:
                signal.append(prev)
                continue
            prev = abs(frame[SHOULDER_MID][1] - frame[TARGET][1])
            signal.append(prev)
        return signal

    @staticmethod
    def _signal_v2_leg_agility(essential_landmarks):
        distances = [
            math.dist(_xy(f[SHOULDER_MID]), _xy(f[TARGET])) if len(f) >= 2 else None
            for f in essential_landmarks
        ]
        valid = [d for d in distances if d is not None]
        if not valid:
            return [0.0] * len(essential_landmarks)
        rest = float(np.percentile(valid, 95))
        return [rest - d for d in _fill_forward(distances)]

    @staticmethod
    def _signal_v2_toe_tapping(essential_landmarks):
        lift = [
            float(f[HEEL][1]) - float(f[TARGET][1]) if len(f) > HEEL else None
            for f in essential_landmarks
        ]
        valid = [v for v in lift if v is not None]
        if not valid:
            raise Exception(
                "Toe tapping v2 needs heel landmarks; re-run the analysis with signal_version 'v2'."
            )
        baseline = float(np.percentile(valid, 5))
        return [v - baseline for v in _fill_forward(lift)]

    # ------------------------------------------------------------------ #
    # Normalization
    # ------------------------------------------------------------------ #
    def calculate_normalization_factor(self, landmarks):
        """
        Accepts either essential landmark frames or full 33-point MediaPipe
        frames (the landmark-edit endpoint passes the full pose).
        """
        if self.signal_version == "v2":
            if self.MOVEMENT == "toe_tapping":
                shank = self._median_shank_length(landmarks)
                if not shank:
                    # No substitute: any other segment would silently change
                    # the amplitude units by several-fold.
                    raise ValueError(
                        "Toe tapping v2 needs the non-tapping leg's knee and ankle landmarks (full pose) "
                        "to compute the shank-length scale."
                    )
                return shank
            return self._robust_torso_length(landmarks)
        return self._mean_torso_length(landmarks)

    @staticmethod
    def _torso_lengths(landmarks):
        distances = []
        for frame in landmarks:
            if _is_full_pose(frame):
                shoulder_mid = _mid(_xy(frame[MP["LEFT_SHOULDER"]]), _xy(frame[MP["RIGHT_SHOULDER"]]))
                hip_mid = _mid(_xy(frame[MP["LEFT_HIP"]]), _xy(frame[MP["RIGHT_HIP"]]))
            elif len(frame) >= 3:
                shoulder_mid, hip_mid = _xy(frame[SHOULDER_MID]), _xy(frame[HIP_MID])
            else:
                continue
            distances.append(math.dist(shoulder_mid, hip_mid))
        return distances

    @classmethod
    def _mean_torso_length(cls, landmarks):
        distances = cls._torso_lengths(landmarks)
        return float(np.mean(distances)) if distances else 1.0

    @classmethod
    def _robust_torso_length(cls, landmarks):
        """97.5th percentile of the median-filtered torso length (the
        finger-tapping / hand-movement scale convention)."""
        distances = cls._torso_lengths(landmarks)
        if not distances:
            return 1.0
        smoothed = median_filter(np.asarray(distances, float), size=TORSO_MEDIAN_WINDOW, mode="nearest")
        return float(np.percentile(smoothed, 97.5))

    def _median_shank_length(self, landmarks):
        """Median knee-to-ankle distance of the non-tapping leg (full
        33-point frames only; essential frames do not carry the knee/ankle)."""
        other = "LEFT" if self.SIDE == "RIGHT" else "RIGHT"
        knee, ankle = MP[f"{other}_KNEE"], MP[f"{other}_ANKLE"]
        lengths = [math.dist(_xy(f[knee]), _xy(f[ankle])) for f in landmarks if _is_full_pose(f)]
        lengths = [l for l in lengths if l > 0]
        return float(np.median(lengths)) if lengths else None

    def _median_foot_length(self, landmarks):
        """Median same-side heel-to-toe distance."""
        heel, toe = self._idx("HEEL"), self._idx("FOOT_INDEX")
        lengths = []
        for f in landmarks:
            if _is_full_pose(f):
                lengths.append(math.dist(_xy(f[heel]), _xy(f[toe])))
            elif len(f) > HEEL:
                lengths.append(math.dist(_xy(f[HEEL]), _xy(f[TARGET])))
        lengths = [l for l in lengths if l > 0]
        return float(np.median(lengths)) if lengths else None
