"""Keep the requested physical hand across frame-wise handedness label changes."""
import numpy as np


class HandIdentityTracker:
    """Associate wrist/palm geometry, never individual fingertips, before repair.

    Handedness seeds the track. Once seeded, spatial continuity takes precedence
    over a flickering label. Ambiguous or distant candidates become missing
    observations rather than a skeleton from the other hand.

    Two recovery rules stop a bad start from losing the whole clip:

    * Re-seed: while the track is lost, a hand that carries the requested label,
      is unambiguous and stays in place for ``reseed_frames`` consecutive frames
      replaces the old anchor (e.g. the track was seeded on a resting hand and
      the tapping hand was raised out of the gate, or changed apparent size).
    * Side fallback: if no hand carries the requested label for
      ``reseed_frames`` frames before the track is seeded, a single hand on the
      expected half of the subject crop seeds it.  In a frontal, non-mirrored
      recording the subject's right hand appears on the image left.
    """
    PALM = (0, 5, 9, 13, 17)

    def __init__(self, side, reseed_frames=15):
        if side not in ('Left', 'Right'):
            raise ValueError('Hand side must be Left or Right')
        self.side = side
        self.reseed_frames = max(1, int(reseed_frames))
        self.previous = None
        self.scale = None
        self.missed_frames = 0
        self.label_override_count = 0
        self.rejected_frame_count = 0
        self.reseed_count = 0
        self.side_fallback_count = 0
        self._pending = None  # (xy, run length) of a re-seed / fallback candidate

    def _seed_choice(self, candidates):
        """Label-based seed, or None when absent or ambiguous."""
        eligible = sorted((c for c in candidates if c[3] == self.side),
                          key=lambda c: c[4], reverse=True)
        # Two similarly confident hands with the same label cannot safely
        # establish anatomical identity from this frame alone.
        if not eligible or (len(eligible) > 1 and eligible[0][4] - eligible[1][4] < .1):
            return None
        return eligible[0]

    def _side_choice(self, candidates, image_width):
        """The only hand on the subject's expected side of the crop."""
        if any(c[3] == self.side for c in candidates):
            return None
        on_side = [c for c in candidates
                   if (c[1][:, 0].mean() < image_width / 2) == (self.side == 'Right')]
        return on_side[0] if len(on_side) == 1 else None

    def _persistent(self, choice):
        """True once ``choice`` has stayed in place for ``reseed_frames`` frames."""
        if choice is None:
            self._pending = None
            return False
        _, xy, scale, _, _ = choice
        if self._pending is not None:
            moved = float(np.median(np.linalg.norm(xy - self._pending[0], axis=1))) / scale
            run = self._pending[1] + 1 if moved <= 1.5 else 1
        else:
            run = 1
        self._pending = (xy, run)
        return run >= self.reseed_frames

    def _miss(self):
        self.rejected_frame_count += 1
        self.missed_frames += 1
        return None

    def select(self, result, image_width, image_height):
        candidates = []
        for index, landmarks in enumerate(result.hand_landmarks):
            if len(landmarks) != 21 or index >= len(result.handedness):
                continue
            labels = result.handedness[index]
            if not labels:
                continue
            xy = np.asarray([(landmarks[j].x * image_width,
                              landmarks[j].y * image_height) for j in self.PALM])
            scale = float(np.median(np.linalg.norm(xy[1:] - xy[0], axis=1)))
            if not np.isfinite(xy).all() or not np.isfinite(scale) or scale <= 1e-6:
                continue
            candidates.append((index, xy, scale, labels[0].category_name,
                               float(labels[0].score)))
        if self.previous is None:
            chosen = self._seed_choice(candidates)
            if chosen is None:
                fallback = self._side_choice(candidates, image_width)
                if not self._persistent(fallback):
                    return self._miss()
                chosen = fallback
                self.side_fallback_count += 1
        else:
            ranked = []
            # A detection gap can contain real hand motion. Allow bounded
            # travel since the last observation instead of freezing the gate.
            gap_factor = min(1 + self.missed_frames, 3)
            for candidate in candidates:
                _, xy, scale, label, score = candidate
                if not .5 <= scale / self.scale <= 2:
                    continue
                displacement = float(np.median(np.linalg.norm(xy - self.previous, axis=1))) / self.scale
                if displacement > 1.5 * gap_factor:
                    continue
                # A side-label disagreement is tolerated only very near the
                # established hand. No arbitrary fallback to the other hand.
                if label != self.side and displacement > .75 * gap_factor:
                    continue
                cost = displacement + (.15 if label != self.side else 0)
                ranked.append((cost, candidate))
            ranked.sort(key=lambda entry: entry[0])
            if not ranked or (len(ranked) > 1 and ranked[1][0] - ranked[0][0] < .25):
                # Lost track: re-seed only on a persistent, correctly labelled hand.
                if not self._persistent(self._seed_choice(candidates)):
                    return self._miss()
                chosen = self._seed_choice(candidates)
                self.reseed_count += 1
            else:
                chosen = ranked[0][1]
        self._pending = None
        self.missed_frames = 0
        index, self.previous, self.scale, label, _ = chosen
        self.label_override_count += int(label != self.side)
        return index

    def quality(self):
        return {
            "version": "visionmd-hand-identity-v2",
            "label_override_count": self.label_override_count,
            "rejected_frame_count": self.rejected_frame_count,
            "reseed_count": self.reseed_count,
            "side_fallback_count": self.side_fallback_count,
        }
