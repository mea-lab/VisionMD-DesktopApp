from ._lower_limb_tap import LowerLimbTapTask


class ToeTappingLeftTask(LowerLimbTapTask):
    """toe tapping task for the left side. See _lower_limb_tap.py for signal definitions."""

    SIDE = "LEFT"
    MOVEMENT = "toe_tapping"
