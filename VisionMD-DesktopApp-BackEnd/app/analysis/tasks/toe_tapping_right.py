from ._lower_limb_tap import LowerLimbTapTask


class ToeTappingRightTask(LowerLimbTapTask):
    """toe tapping task for the right side. See _lower_limb_tap.py for signal definitions."""

    SIDE = "RIGHT"
    MOVEMENT = "toe_tapping"
