import ast
import hashlib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from math import hypot
from pathlib import Path

import av
import cv2
import numpy as np
import onnxruntime as ort


LABELS = ("longitudinal_crack", "transverse_crack", "alligator_crack", "pothole")
CODES = ("D00", "D10", "D20", "D40")
LABEL_MAP = dict(enumerate(LABELS))
MODEL_DIMENSION = 640
PATCH_SIZE = 40
PATCH_MARGIN = 8
APPEARANCE_MAX_STEP_US = 300_000
APPEARANCE_MIN_SCORE = 0.68
APPEARANCE_SCORE_MARGIN = 0.08
Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Detection:
    code: str
    confidence: float
    bbox: Box


class RoadDetector:
    def __init__(self, model: Path, confidence: float = 0.25, nms_iou: float = 0.45):
        self.session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        meta = self.session.get_modelmeta().custom_metadata_map
        if ast.literal_eval(meta.get("names", "{}")) != LABEL_MAP:
            raise ValueError("ONNX должен объявлять четыре дорожных класса в порядке D00/D10/D20/D40.")
        model_input, = self.session.get_inputs()
        if model_input.shape != [1, 3, MODEL_DIMENSION, MODEL_DIMENSION]:
            raise ValueError("ONNX должен принимать RGB-тензор [1, 3, 640, 640].")
        self.input_name = model_input.name
        self.confidence = confidence
        self.nms_iou = nms_iou
        with model.open("rb") as source:
            self.model_sha256 = hashlib.file_digest(source, "sha256").hexdigest()

    def detect(self, frame: np.ndarray) -> list[Detection]:
        height, width = frame.shape[:2]
        scale = MODEL_DIMENSION / max(height, width)
        resized_width, resized_height = max(1, round(width * scale)), max(1, round(height * scale))
        resized = cv2.resize(frame, (resized_width, resized_height))
        left = (MODEL_DIMENSION - resized_width) // 2
        top = (MODEL_DIMENSION - resized_height) // 2
        padded = np.full((MODEL_DIMENSION, MODEL_DIMENSION, 3), 114, dtype=np.uint8)
        padded[top:top + resized_height, left:left + resized_width] = resized
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        output, = self.session.run(None, {self.input_name: tensor})
        if output.shape != (1, 8, 8400) or not np.isfinite(output).all():
            raise ValueError("Неподдерживаемый выход дорожной модели.")
        rows = output[0].T
        class_scores = rows[:, 4:]
        confidences = class_scores.max(axis=1)
        categories = class_scores.argmax(axis=1)
        predictions = []
        for index, code in enumerate(CODES):
            keep = (categories == index) & (confidences >= self.confidence) & (rows[:, 2] > 0) & (rows[:, 3] > 0)
            boxes, scores = rows[keep, :4].copy(), confidences[keep]
            boxes[:, :2] -= boxes[:, 2:] / 2
            selected = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.confidence, self.nms_iou)
            for selected_index in selected:
                x, y, box_width, box_height = boxes[selected_index]
                sx, sy = resized_width / width, resized_height / height
                x1, x2 = (min(width, max(0, round((edge - left) / sx))) for edge in (x, x + box_width))
                y1, y2 = (min(height, max(0, round((edge - top) / sy))) for edge in (y, y + box_height))
                if x2 > x1 and y2 > y1:
                    predictions.append(Detection(code, float(scores[selected_index]), (x1, y1, x2, y2)))
        return predictions


def video_frames(path: Path, step_us: int, rotation: int) -> Iterator[tuple[int, np.ndarray]]:
    last_pts = None
    with av.open(str(path), format="mov", options={"protocol_whitelist": "file,pipe"}) as video:
        for frame in video.decode(video=0):
            if frame.pts is None or frame.time_base is None or frame.is_corrupt:
                continue
            pts_us = round(frame.pts * frame.time_base * 1_000_000)
            if last_pts is not None and pts_us - last_pts < step_us:
                continue
            last_pts = pts_us
            image = frame.to_ndarray(format="bgr24")
            if rotation:
                image = np.ascontiguousarray(np.rot90(image, -(rotation // 90)))
            yield pts_us, image


def intersection_over_union(first: Box, second: Box) -> float:
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    overlap = max(0, min(ax2, bx2) - max(ax1, bx1)) * max(0, min(ay2, by2) - max(ay1, by1))
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - overlap
    return overlap / union


def frame_quality(image: np.ndarray, candidate: Detection) -> float:
    x1, y1, x2, y2 = candidate.bbox
    region = cv2.cvtColor(image[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    sharpness = min(float(cv2.Laplacian(region, cv2.CV_32F).var()) / 1000, 1)
    coverage = ((y2 - y1) * (x2 - x1) / (image.shape[0] * image.shape[1])) ** 0.5
    return candidate.confidence * coverage * (1 + sharpness)


@dataclass
class Track:
    first_pts: int
    last_pts: int
    last: Detection
    best_pts: int
    best: Detection
    best_image: np.ndarray
    quality: float
    hits: int = 1
    last_patch: np.ndarray | None = None

    def extend(self, pts: int, image: np.ndarray, detection: Detection) -> None:
        self.last_pts = pts
        self.last = detection
        self.hits += 1
        quality = frame_quality(image, detection)
        if quality > self.quality:
            self.best_pts, self.best, self.best_image, self.quality = pts, detection, image, quality


def pothole_patch(image: np.ndarray, box: Box) -> np.ndarray | None:
    x1, y1, x2, y2 = box
    gray = cv2.cvtColor(image[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    patch = cv2.resize(gray, (PATCH_SIZE, PATCH_SIZE), interpolation=cv2.INTER_AREA)
    return patch if patch_center(patch).std() >= 6 else None


def patch_center(patch: np.ndarray) -> np.ndarray:
    return patch[PATCH_MARGIN:-PATCH_MARGIN, PATCH_MARGIN:-PATCH_MARGIN]


def nearby_boxes(first: Box, second: Box) -> bool:
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    aw, ah = ax2 - ax1, ay2 - ay1
    bw, bh = bx2 - bx1, by2 - by1
    dx, dy = (bx1 + bx2 - ax1 - ax2) / 2, (by1 + by2 - ay1 - ay2) / 2
    distance = hypot(dx / max(aw, bw), dy / max(ah, bh))
    scale_change = max(aw / bw, bw / aw, ah / bh, bh / ah)
    return distance <= 1.4 and scale_change <= 2.3


def patch_similarity(first: np.ndarray, second: np.ndarray) -> float:
    forward = cv2.matchTemplate(second, patch_center(first), cv2.TM_CCOEFF_NORMED)
    backward = cv2.matchTemplate(first, patch_center(second), cv2.TM_CCOEFF_NORMED)
    return min(float(forward.max()), float(backward.max()))


def distinct_best(pairs: list[tuple[float, int, int]]) -> tuple[float, int, int] | None:
    ordered = sorted(pairs, reverse=True)
    best = ordered[0]
    if best[0] >= APPEARANCE_MIN_SCORE and (
        len(ordered) == 1 or best[0] - ordered[1][0] >= APPEARANCE_SCORE_MARGIN
    ):
        return best
    return None


def match_potholes(
    tracks: dict[int, Track], candidates: dict[int, tuple[Detection, np.ndarray]],
) -> Iterator[tuple[int, int]]:
    by_track = defaultdict(list)
    by_candidate = defaultdict(list)
    for i, track in tracks.items():
        if track.last_patch is None:
            continue
        for j, (detection, patch) in candidates.items():
            if nearby_boxes(track.last.bbox, detection.bbox):
                pair = (patch_similarity(track.last_patch, patch), i, j)
                by_track[i].append(pair)
                by_candidate[j].append(pair)
    # Repetitive road texture can produce equally plausible matches for adjacent defects.
    best_candidates = {j: distinct_best(pairs) for j, pairs in by_candidate.items()}
    for pairs in by_track.values():
        best = distinct_best(pairs)
        if best is not None and best_candidates[best[2]] == best:
            yield best[1], best[2]


class Tracker:
    def __init__(self, gap_us: int = 600_000, match_iou: float = 0.25, min_hits: int = 1):
        self.gap_us = gap_us
        self.match_iou = match_iou
        self.min_hits = min_hits
        self.active: list[Track] = []
        self.previous_pts: int | None = None

    def add(self, pts: int, image: np.ndarray, detections: list[Detection]) -> list[Track]:
        ended = [track for track in self.active if pts - track.last_pts > self.gap_us]
        self.active = [track for track in self.active if pts - track.last_pts <= self.gap_us]
        pairs = sorted(
            (intersection_over_union(track.last.bbox, detection.bbox), i, j)
            for i, track in enumerate(self.active)
            for j, detection in enumerate(detections)
            if track.last.code == detection.code
        )
        matches = {}
        used_detections = set()
        for overlap, i, j in reversed(pairs):
            if overlap < self.match_iou:
                break
            if i not in matches and j not in used_detections:
                matches[i] = j
                used_detections.add(j)
        patches = {
            j: pothole_patch(image, detection.bbox)
            for j, detection in enumerate(detections) if detection.code == "D40"
        }
        if self.previous_pts is not None and 0 < pts - self.previous_pts <= APPEARANCE_MAX_STEP_US:
            # Use appearance only after IoU matching and on consecutive sampled frames.
            unmatched = {
                i: track for i, track in enumerate(self.active)
                if i not in matches and track.last_pts == self.previous_pts
            }
            candidates = {
                j: (detections[j], patch) for j, patch in patches.items()
                if patch is not None and j not in used_detections
            }
            for i, j in match_potholes(unmatched, candidates):
                matches[i] = j
                used_detections.add(j)
        for i, j in matches.items():
            self.active[i].extend(pts, image, detections[j])
            self.active[i].last_patch = patches.get(j)
        for j, detection in enumerate(detections):
            if j not in used_detections:
                self.active.append(Track(
                    pts, pts, detection, pts, detection, image, frame_quality(image, detection),
                    last_patch=patches.get(j),
                ))
        self.previous_pts = pts
        return [track for track in ended if track.hits >= self.min_hits]

    def finish(self) -> list[Track]:
        tracks, self.active = self.active, []
        self.previous_pts = None
        return [track for track in tracks if track.hits >= self.min_hits]
