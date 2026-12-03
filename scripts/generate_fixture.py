import argparse
import csv
import io
import json
import subprocess
import tempfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile, ZipInfo

from backend.archive import GPS_COLUMNS, probe_video


def generate_fixture(output: Path, *, no_gps: bool = False, no_anchor: bool = False) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    trip_id = uuid5(NAMESPACE_URL, f"roadvision-ai/synthetic/v1/gps={not no_gps}/anchor={not no_anchor}")
    zip_path = output / f"trip_{trip_id}.zip"
    with tempfile.TemporaryDirectory() as directory:
        video = Path(directory) / "video.mp4"
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=duration=2:size=320x240:rate=10",
                "-an", "-c:v", "libx264", "-threads", "1", "-fflags", "+bitexact",
                "-flags:v", "+bitexact", "-output_ts_offset", "0.25",
                str(video),
            ],
            check=True, timeout=30,
        )
        recording = probe_video(video)
        points = (
            (1795000000000, 400000000000, 0.0, 0.0, 5.0),
            (1795000001000, 401000000000, 0.00002, 0.00001, 5.5),
            (1795000002000, 402000000000, 0.00004, 0.00002, 6.0),
        ) if not no_gps else ()
        metadata = {
            "schema_version": "1.0",
            "synthetic": True,
            "trip_id": str(trip_id),
            "device": {"platform": "android", "model": "Synthetic test fixture", "app_version": "0.0.0-test"},
            "created_at_utc": "2026-11-18T11:06:40Z",
            "recording": {
                **recording, "video_file": "video.mp4", "fps_nominal": 10, "rotation_deg": 0,
                "video_anchor_elapsed_realtime_ns": None if no_anchor else 400250000000,
                "video_anchor_utc_ms_estimate": None if no_anchor else 1795000000250,
                "sync_method": "unavailable" if no_anchor else "synthetic",
                "sync_uncertainty_ms": None if no_anchor else 0,
            },
            "gps": {
                "file": "gps.csv", "coordinate_system": "WGS84",
                "requested_interval_ms": 1000, "points_count": len(points),
            },
        }
        gps = io.StringIO(newline="")
        writer = csv.writer(gps)
        writer.writerow(GPS_COLUMNS)
        writer.writerows(points)
        with ZipFile(zip_path, "w") as bundle:
            bundle.writestr(ZipInfo("video.mp4"), video.read_bytes())
            bundle.writestr(ZipInfo("gps.csv"), gps.getvalue())
            bundle.writestr(ZipInfo("metadata.json"), json.dumps(metadata, indent=2))
    return zip_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Создать синтетический архив RoadVision ZIP v1.")
    parser.add_argument("output", type=Path)
    parser.add_argument("--no-gps", action="store_true")
    parser.add_argument("--no-anchor", action="store_true")
    args = parser.parse_args()
    print(generate_fixture(args.output, no_gps=args.no_gps, no_anchor=args.no_anchor))
