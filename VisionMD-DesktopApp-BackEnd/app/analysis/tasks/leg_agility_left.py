from ._lower_limb_tap import LowerLimbTapTask


class LegAgilityLeftTask(LowerLimbTapTask):
    """leg agility task for the left side. See _lower_limb_tap.py for signal definitions."""

    SIDE = "LEFT"
    MOVEMENT = "leg_agility"
