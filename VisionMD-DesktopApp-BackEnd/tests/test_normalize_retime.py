"""Re-timing variable-frame-rate input keeps every frame and the duration."""
import shutil
import subprocess
from fractions import Fraction

import pytest

from app.views import upload_video as U


def test_encoder_rate_fraction_keeps_mp4_timescale_small():
    for rate in ('29.560977051755', '30.075187969925', '59.940059940060', '23.976023976024'):
        fraction = U._encoder_rate_fraction(rate)
        assert fraction.numerator <= U.MP4_MAX_TIMESCALE
        assert abs(float(fraction) - float(Fraction(rate))) < 1e-5
    assert U._encoder_rate_fraction('4000/133') == Fraction(4000, 133)


@pytest.fixture
def jittered_video(tmp_path):
    """Slightly VFR H.264 with B-frames, a non-zero first timestamp and a
    600-tick track timescale, like the iPhone clips that failed with the
    pinned FFmpeg 7.0.2 (output duration one frame short)."""
    try:
        ffmpeg = U.get_ffmpeg_path()
    except FileNotFoundError:
        pytest.skip('ffmpeg unavailable')
    path = tmp_path / 'jitter.mp4'
    result = subprocess.run([
        ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=30',
        '-frames:v', '202', '-vf', "setpts='(N*0.033828382+0.004*mod(N\\,3))/TB'",
        '-video_track_timescale', '600',
        '-fps_mode', 'passthrough', '-c:v', 'libx264', '-bf', '3', '-pix_fmt', 'yuv420p',
        '-output_ts_offset', '0.013', str(path)], capture_output=True)
    if result.returncode:
        pytest.skip(result.stderr.decode(errors='replace'))
    return path


def test_retimed_normalization_keeps_frames_and_duration(jittered_video):
    source = U._normalization_probe(str(jittered_video), inspect_timestamps=True)
    assert not source['is_cfr']
    summary = U.normalize_video(str(jittered_video), add_audio=False, preserve_cfr=True)
    output = U._normalization_probe(summary['path'], inspect_timestamps=True)
    assert output['frame_count'] == source['frame_count']
    assert output['is_cfr']
    assert abs(output['duration'] - source['duration']) < source['duration'] / source['frame_count']


def test_trimmed_cfr_reencode_keeps_frames_and_duration(tmp_path):
    """CFR clip with a late first timestamp that still needs re-encoding."""
    try:
        ffmpeg = U.get_ffmpeg_path()
    except FileNotFoundError:
        pytest.skip('ffmpeg unavailable')
    path = tmp_path / 'trimmed.mp4'
    result = subprocess.run([
        ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=30',
        '-frames:v', '241', '-c:v', 'libx264', '-bf', '3', '-pix_fmt', 'yuv444p',
        '-video_track_timescale', '600', '-output_ts_offset', '0.935', str(path)],
        capture_output=True)
    if result.returncode:
        pytest.skip(result.stderr.decode(errors='replace'))
    source = U._normalization_probe(str(path), inspect_timestamps=True)
    summary = U.normalize_video(str(path), add_audio=False, preserve_cfr=True)
    output = U._normalization_probe(summary['path'], inspect_timestamps=True)
    assert output['frame_count'] == source['frame_count']
    assert abs(output['duration'] - source['duration']) < source['duration'] / source['frame_count']
    assert abs(U.probe_first_video_timestamp(summary['path'])) <= .001
