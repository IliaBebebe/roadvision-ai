from bisect import bisect_left


class LocationTimeline:
    def __init__(self, points: list[dict], recording: dict):
        best_by_time = {}
        for point in points:
            if point.get("mock") or point["horizontal_accuracy_m"] > 50:
                continue
            timestamp = point["elapsed_realtime_ns"]
            current = best_by_time.get(timestamp)
            if current is None or point["horizontal_accuracy_m"] < current["horizontal_accuracy_m"]:
                best_by_time[timestamp] = point
        self.times = sorted(best_by_time)
        self.points = [best_by_time[timestamp] for timestamp in self.times]
        self.first_pts_us = recording["first_pts_us"]
        self.anchor_ns = recording["video_anchor_elapsed_realtime_ns"]
        self.uncertainty_ms = recording["sync_uncertainty_ms"]

    def at(self, pts_us: int) -> dict:
        result = {
            "lat": None, "lon": None, "gps_method": "missing", "gps_accuracy_m": None,
            "gps_time_offset_ms": None, "sync_uncertainty_ms": self.uncertainty_ms,
        }
        if self.anchor_ns is None or not self.points:
            return result
        timestamp = self.anchor_ns + (pts_us - self.first_pts_us) * 1000
        i = bisect_left(self.times, timestamp)
        if i < len(self.times) and self.times[i] == timestamp:
            return result | self.nearest(i, timestamp)
        if 0 < i < len(self.times) and self.times[i] - self.times[i - 1] <= 3_000_000_000:
            before, after = self.points[i - 1:i + 1]
            fraction = (timestamp - self.times[i - 1]) / (self.times[i] - self.times[i - 1])
            delta_lon = after["lon"] - before["lon"]
            if abs(delta_lon) > 180:
                delta_lon -= 360 if delta_lon > 0 else -360
            lon = before["lon"] + delta_lon * fraction
            if abs(lon) > 180:
                lon -= 360 if lon > 0 else -360
            return result | {
                "lat": before["lat"] + (after["lat"] - before["lat"]) * fraction,
                "lon": lon, "gps_method": "interpolated",
                "gps_accuracy_m": max(before["horizontal_accuracy_m"], after["horizontal_accuracy_m"]),
                "gps_time_offset_ms": 0,
            }
        close = [index for index in (i - 1, i) if 0 <= index < len(self.times)]
        index = min(close, key=lambda j: abs(self.times[j] - timestamp))
        if abs(self.times[index] - timestamp) <= 1_000_000_000:
            return result | self.nearest(index, timestamp)
        return result

    def nearest(self, index: int, timestamp: int) -> dict:
        point = self.points[index]
        return {
            "lat": point["lat"], "lon": point["lon"], "gps_method": "nearest",
            "gps_accuracy_m": point["horizontal_accuracy_m"],
            "gps_time_offset_ms": (self.times[index] - timestamp) / 1_000_000,
        }
