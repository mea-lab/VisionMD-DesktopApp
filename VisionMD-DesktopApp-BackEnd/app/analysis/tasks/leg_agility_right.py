from ._lower_limb_tap import LowerLimbTapTask


class LegAgilityRightTask(LowerLimbTapTask):
    """leg agility task for the right side. See _lower_limb_tap.py for signal definitions."""

    SIDE = "RIGHT"
    MOVEMENT = "leg_agility"
