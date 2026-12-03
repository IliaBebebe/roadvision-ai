from zipfile import ZipFile

import cv2
import numpy as np
import pytest

from scripts.generate_fixture import generate_fixture
from worker.detection import Detection, Tracker, video_frames
from worker.geotag import LocationTimeline


def test_sampled_frames_keep_nonzero_source_pts(tmp_path):
    archive = generate_fixture(tmp_path)
    with ZipFile(archive) as bundle:
        video = tmp_path / "raw.mp4"
        video.write_bytes(bundle.read("video.mp4"))
    frames = list(video_frames(video, 200_000, rotation=90))
    assert [pts for pts, _ in frames] == list(range(250_000, 2_250_000, 200_000))
    assert frames[0][1].shape == (320, 240, 3)


def test_tracker_preserves_two_adjacent_defects():
    frame = np.zeros((120, 160, 3), np.uint8)
    tracker = Tracker()
    for index in range(4):
        detections = [
            Detection("D40", 0.8, (20 + index, 20, 45 + index, 50)),
            Detection("D40", 0.7, (47 + index, 20, 71 + index, 49)),
        ]
        assert tracker.add(index * 200_000, frame, detections) == []
    assert sorted(track.hits for track in tracker.finish()) == [4, 4]


def textured_frame(*patches):
    frame = np.zeros((140, 150, 3), np.uint8)
    for detection, texture in patches:
        x1, y1, x2, y2 = detection.bbox
        resized = cv2.resize(texture, (x2 - x1, y2 - y1))
        frame[y1:y2, x1:x2] = resized[:, :, None]
    return frame


def test_tracker_links_a_displaced_pothole_without_absorbing_neighbor():
    rng = np.random.default_rng(123)
    same = rng.integers(25, 230, (40, 40), dtype=np.uint8)
    different = rng.integers(25, 230, (40, 40), dtype=np.uint8)
    first = Detection("D40", 0.8, (20, 20, 60, 60))
    moved = Detection("D40", 0.85, (28, 62, 84, 118))
    neighbor = Detection("D40", 0.9, (76, 27, 110, 61))
    tracker = Tracker()
    assert tracker.add(0, textured_frame((first, same)), [first]) == []
    assert tracker.add(208_333, textured_frame((neighbor, different), (moved, same)), [neighbor, moved]) == []
    tracks = {track.last: track for track in tracker.finish()}
    assert set(tracks) == {moved, neighbor}
    assert (tracks[moved].first_pts, tracks[moved].last_pts, tracks[moved].hits) == (0, 208_333, 2)
    assert tracks[neighbor].hits == 1


def test_tracker_leaves_ambiguous_appearance_matches_separate():
    texture = np.random.default_rng(123).integers(25, 230, (40, 40), dtype=np.uint8)
    previous = Detection("D40", 0.8, (40, 20, 80, 60))
    left = Detection("D40", 0.85, (18, 68, 58, 108))
    right = Detection("D40", 0.9, (64, 68, 104, 108))
    tracker = Tracker()
    assert tracker.add(0, textured_frame((previous, texture)), [previous]) == []
    assert tracker.add(208_333, textured_frame((left, texture), (right, texture)), [left, right]) == []
    assert [track.hits for track in tracker.finish()] == [1, 1, 1]


def test_tracker_does_not_match_appearance_across_a_missed_frame():
    texture = np.random.default_rng(123).integers(25, 230, (40, 40), dtype=np.uint8)
    first = Detection("D40", 0.8, (20, 20, 60, 60))
    moved = Detection("D40", 0.85, (20, 62, 60, 102))
    tracker = Tracker()
    assert tracker.add(0, textured_frame((first, texture)), [first]) == []
    assert tracker.add(125_000, textured_frame(), []) == []
    assert tracker.add(250_000, textured_frame((moved, texture)), [moved]) == []
    assert [track.hits for track in tracker.finish()] == [1, 1]


def gps(time_ns: int, lat: float, lon: float, accuracy: float = 5) -> dict:
    return {
        "elapsed_realtime_ns": time_ns, "lat": lat, "lon": lon,
        "horizontal_accuracy_m": accuracy,
    }


def test_geotag_uses_monotonic_anchor_for_nonzero_pts():
    recording = {"first_pts_us": 250_000, "video_anchor_elapsed_realtime_ns": 2_000_000_000, "sync_uncertainty_ms": 100}
    timeline = LocationTimeline(
        [gps(3_000_000_000, 50, 0), gps(2_000_000_000, 52, 2, 21), gps(2_000_000_000, 48, 2)],
        recording,
    )
    point = timeline.at(750_000)
    assert point["gps_method"] == "interpolated"
    assert (point["lat"], point["lon"], point["gps_accuracy_m"]) == (49, 1, 5)
    near = timeline.at(1_750_000)
    assert near["gps_method"] == "nearest" and near["gps_time_offset_ms"] == -500


@pytest.mark.parametrize("anchor", [None, 2_000_000_000])
def test_missing_geotag_on_unknown_anchor_or_large_gap(anchor):
    recording = {"first_pts_us": 0, "video_anchor_elapsed_realtime_ns": anchor, "sync_uncertainty_ms": None}
    result = LocationTimeline([gps(0, 37, 40), gps(7_000_000_000, 38, 41)], recording).at(2_000_000)
    assert result["gps_method"] == "missing" and result["lat"] is None and result["lon"] is None
