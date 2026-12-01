"""Participant-height calibration for MeTRAbs gait distance estimates."""

from __future__ import annotations

import numpy as np


ANKLE_HEIGHT_FRACTION = 0.04
HEIGHT_CALIBRATION_VERSION = "height-stature-k2-v1"


def height_spatial_calibration(poses_mm, height_cm, poses_mirrored_mm, extrinsic_matrix=None):
    """Estimate a k2 scale for each MeTRAbs pass using the mpi_inf_3dhp_17 order."""
    height_m = float(height_cm) / 100.0
    if not np.isfinite(height_m) or height_m <= 0:
        raise ValueError("Height calibration requires a positive finite participant height.")

    # With extrinsics, MeTRAbs returns world coordinates. Only the camera-Y
    # rotation row is needed here because the translation cancels in the extent.
    camera_y = None if extrinsic_matrix is None else np.asarray(extrinsic_matrix, dtype=float)[1, :3]
    statures = []
    for name, pose_pass in (("original", poses_mm), ("mirrored", poses_mirrored_mm)):
        poses = np.asarray(pose_pass, dtype=float)
        if poses.ndim != 3 or poses.shape[1] < 14 or poses.shape[2] != 3:
            raise ValueError("Height calibration requires mpi_inf_3dhp_17 3D poses.")
        joints = poses[:, [0, 10, 13]]
        y = joints[..., 1] if camera_y is None else joints @ camera_y
        ankle_extent_mm = np.maximum(y[:, 1], y[:, 2]) - y[:, 0]
        valid = ankle_extent_mm[np.isfinite(ankle_extent_mm) & (ankle_extent_mm > 0)]
        if not valid.size:
            raise ValueError(f"Height calibration could not estimate MeTRAbs stature for the {name} pass.")
        statures.append(float(np.median(valid)) / 1000.0 / (1.0 - ANKLE_HEIGHT_FRACTION))

    original_stature_m, mirrored_stature_m = statures
    return {
        "version": HEIGHT_CALIBRATION_VERSION,
        "method": "measured height / estimated standing height, computed per pose pass",
        "ankle_height_fraction": ANKLE_HEIGHT_FRACTION,
        "participant_height_m": height_m,
        "model_standing_height_m": original_stature_m,
        "mirrored_model_standing_height_m": mirrored_stature_m,
        "scale_factor": height_m / original_stature_m,
        "mirrored_scale_factor": height_m / mirrored_stature_m,
        "applied_to": ["step_length", "stride_length", "step_speed"],
    }
