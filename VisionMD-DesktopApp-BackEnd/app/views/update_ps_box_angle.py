"""Reanalyse P/S after image-plane box adjustments, without editing landmarks."""
import json
import math

from rest_framework.decorators import api_view
from rest_framework.response import Response
from app.analysis.signal_analyzers.peakfinder_signal_analyzer import PeakfinderSignalAnalyzer
from app.analysis.analysis_quality import assess_analysis_quality


@api_view(['POST'])
def update_ps_box_angle(request):
    try:
        payload = json.loads(request.POST['json_data'])
        if payload['task_name'] not in ('Hand Pronation Left', 'Hand Pronation Right'):
            raise ValueError('Expected a pronation/supination task.')
        data = payload['task_data']
        frames = data['landMarks']
        # The finalized automatic angle is embedded in the original analysis
        # landmarks, including automatically repaired frames. Never mutate them.
        original = [float(frame[0][5]) for frame in frames]
        if len(original) < 2 or not all(math.isfinite(v) for v in original):
            raise ValueError('This result does not contain cached P/S angles. Rerun the analysis.')
        fps = float(data['landmark_fps'])
        start, end = float(payload['start_time']), float(payload['end_time'])
        first = int(data.get('landmark_start_frame', round(start * fps)))
        if not all(math.isfinite(x) for x in (fps, start, end)) or fps <= 0 or end <= start:
            raise ValueError('Invalid frame rate or task interval.')
        corrected = original[:]
        edits = payload['boxes']
        if not isinstance(edits, dict): raise ValueError('Invalid hand boxes.')
        for frame_key, box in edits.items():
            idx = int(frame_key) - first
            if not 0 <= idx < len(corrected): raise ValueError('A box is outside the cached frame range.')
            angle, baseline = float(box['angle']), float(box['baseline_angle'])
            if not all(math.isfinite(x) for x in (angle, baseline)):
                raise ValueError('Invalid box angle.')
            delta = (angle - baseline + 180) % 360 - 180
            corrected[idx] += delta
        output = PeakfinderSignalAnalyzer().analyze(corrected, 1., start, end)
        quality_data = {**data, **output}
        if 'featureEstimationQuality' not in output:
            quality_data.pop('featureEstimationQuality', None)
        output['analysisQuality'] = assess_analysis_quality(quality_data)
        output['manual_ps_angle_correction'] = {
            'method': 'image_plane_rotation_delta',
            'approximate': True,
            'corrected_frame_count': len(edits),
            'corrected_angles': corrected,
        }
        return Response(output)
    except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
        return Response({'detail': f'Could not recalculate P/S angles: {exc}'}, status=400)
