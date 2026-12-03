import csv
import io
import json
import math
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from jsonschema import Draft202012Validator


ARCHIVE_FILES = ("video.mp4", "gps.csv", "metadata.json")
GPS_COLUMNS = ("utc_time_ms", "elapsed_realtime_ns", "lat", "lon", "horizontal_accuracy_m")
MAX_GPS_BYTES = 16 * 1024**2
MAX_METADATA_BYTES = 64 * 1024
MAX_GPS_POINTS = 200_000
INT64_MAX = 2**63 - 1
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "archive-v1.schema.json"
METADATA_VALIDATOR = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


class ArchiveError(ValueError):
    pass


@dataclass(frozen=True)
class ValidatedArchive:
    metadata: dict
    gps_points: list[dict]


def finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Число должно быть конечным.")
    return number


def unique_properties(pairs: list[tuple[str, object]]) -> dict:
    properties = dict(pairs)
    if len(properties) != len(pairs):
        raise ValueError("Имена полей JSON должны быть уникальны.")
    return properties


def check_json_text(metadata: dict) -> None:
    values: list[object] = [metadata]
    while values:
        value = values.pop()
        if isinstance(value, dict):
            values.extend(value)
            values.extend(value.values())
        elif isinstance(value, list):
            values.extend(value)
        elif isinstance(value, str):
            if "\0" in value:
                raise ValueError("Текст JSON содержит нулевой символ.")
            value.encode("utf-8", errors="strict")


def parse_metadata(raw: bytes, trip_id: UUID) -> dict:
    try:
        metadata = json.loads(
            raw.decode("utf-8"),
            parse_float=finite_number,
            parse_constant=finite_number,
            object_pairs_hook=unique_properties,
        )
        schema_error = next(METADATA_VALIDATOR.iter_errors(metadata), None)
        if schema_error is not None:
            field = ".".join(map(str, schema_error.absolute_path)) or "metadata.json"
            raise ArchiveError(f"Поле {field} не соответствует схеме ZIP v1.")
        check_json_text(metadata)
        created_at = datetime.fromisoformat(metadata["created_at_utc"])
        if created_at.utcoffset() is None or created_at.utcoffset().total_seconds() != 0:
            raise ArchiveError("created_at_utc должен быть в UTC.")
        if metadata["trip_id"] != str(trip_id):
            raise ArchiveError("UUID в метаданных не совпадает с UUID поездки.")
        return metadata
    except ArchiveError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise ArchiveError("metadata.json содержит некорректные данные.") from exc


def optional_number(row: dict, key: str) -> float | None:
    value = row.get(key, "")
    return finite_number(value) if value else None


def gps_point(row: dict) -> dict:
    utc_time_ms = int(row["utc_time_ms"])
    elapsed_realtime_ns = int(row["elapsed_realtime_ns"])
    lat, lon, accuracy = (finite_number(row[key]) for key in GPS_COLUMNS[2:])
    if not (0 <= utc_time_ms <= INT64_MAX and 0 <= elapsed_realtime_ns <= INT64_MAX):
        raise ValueError("Время GPS вне допустимого диапазона.")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and accuracy >= 0):
        raise ValueError("Координаты или точность GPS вне допустимого диапазона.")
    speed = optional_number(row, "speed_mps")
    bearing = optional_number(row, "bearing_deg")
    if (speed is not None and speed < 0) or (bearing is not None and not 0 <= bearing < 360):
        raise ValueError("Скорость или направление вне допустимого диапазона.")
    mock = row.get("mock", "")
    if mock not in ("", "true", "false"):
        raise ValueError("Поле mock должно быть true или false.")
    provider = row.get("provider") or None
    if provider and (len(provider) > 100 or "\0" in provider):
        raise ValueError("Некорректное имя провайдера GPS.")
    return {
        "utc_time_ms": utc_time_ms,
        "elapsed_realtime_ns": elapsed_realtime_ns,
        "lat": lat,
        "lon": lon,
        "horizontal_accuracy_m": accuracy,
        "altitude_m": optional_number(row, "altitude_m"),
        "speed_mps": speed,
        "bearing_deg": bearing,
        "provider": provider,
        "mock": None if not mock else mock == "true",
    }


def parse_gps(raw: bytes, expected_count: int) -> list[dict]:
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        columns = reader.fieldnames or []
        if not set(GPS_COLUMNS) <= set(columns) or len(set(columns)) != len(columns):
            raise ArchiveError("В gps.csv отсутствуют обязательные столбцы или повторяются имена.")
        points = []
        previous_time = -1
        for row in reader:
            if len(points) >= min(expected_count, MAX_GPS_POINTS):
                raise ArchiveError("В gps.csv больше точек, чем указано в метаданных.")
            if None in row or None in row.values():
                raise ArchiveError(f"Неверное число столбцов GPS в строке {reader.line_num}.")
            try:
                point = gps_point(row)
            except ValueError as exc:
                raise ArchiveError(f"Некорректная точка GPS в строке {reader.line_num}.") from exc
            if point["elapsed_realtime_ns"] < previous_time:
                raise ArchiveError("Монотонное время в gps.csv должно идти без убывания.")
            points.append(point)
            previous_time = point["elapsed_realtime_ns"]
        if len(points) != expected_count:
            raise ArchiveError("Число точек GPS не совпадает с метаданными.")
        return points
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ArchiveError("gps.csv должен быть корректным CSV в UTF-8.") from exc


def probe_video(path: Path) -> dict:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-format_whitelist", "mov", "-select_streams", "v:0",
                "-read_intervals", "%+#64", "-show_streams", "-show_frames", "-show_format",
                "-show_entries", "stream=width,height,codec_name:frame=pts_time:format=duration,format_name",
                "-of", "json", str(path),
            ],
            check=True, capture_output=True, timeout=30,
        )
        info = json.loads(result.stdout)
        stream, = info["streams"]
        first_pts = info["frames"][0]["pts_time"]
        if "mp4" not in info["format"]["format_name"].split(","):
            raise ValueError("Неподдерживаемый контейнер.")
        return {
            "width": int(stream["width"]),
            "height": int(stream["height"]),
            "codec": stream["codec_name"],
            "duration_ms": round(Decimal(info["format"]["duration"]) * 1000),
            "first_pts_us": round(Decimal(first_pts) * 1_000_000),
        }
    except (
        subprocess.CalledProcessError, subprocess.TimeoutExpired, KeyError,
        IndexError, TypeError, ValueError, ArithmeticError,
    ) as exc:
        raise ArchiveError("video.mp4 не удалось прочитать или получить PTS первого кадра.") from exc


def check_entries(bundle: ZipFile, max_bytes: int) -> None:
    entries = bundle.infolist()
    if sorted(info.filename for info in entries) != sorted(ARCHIVE_FILES):
        raise ArchiveError("ZIP должен содержать только video.mp4, gps.csv и metadata.json в корне.")
    limits = {"video.mp4": max_bytes, "gps.csv": MAX_GPS_BYTES, "metadata.json": MAX_METADATA_BYTES}
    for info in entries:
        file_type = stat.S_IFMT(info.external_attr >> 16)
        if file_type not in (0, stat.S_IFREG) or info.is_dir() or info.flag_bits & 1:
            raise ArchiveError("ZIP должен содержать обычные незашифрованные файлы.")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ArchiveError("ZIP поддерживает только STORED и DEFLATE.")
        if not 0 < info.file_size <= limits[info.filename]:
            raise ArchiveError("Файл в ZIP пуст или превышает лимит распаковки.")
    if sum(info.file_size for info in entries) > max_bytes:
        raise ArchiveError("Превышен общий лимит распаковки ZIP.")


def validate_archive(path: Path, trip_id: UUID, max_bytes: int) -> ValidatedArchive:
    if path.stat().st_size > max_bytes:
        raise ArchiveError("Размер ZIP превышает допустимый лимит.")
    try:
        with ZipFile(path) as bundle:
            check_entries(bundle, max_bytes)
            metadata = parse_metadata(bundle.read("metadata.json"), trip_id)
            points = parse_gps(bundle.read("gps.csv"), metadata["gps"]["points_count"])
            with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
                video = Path(scratch) / "video.mp4"
                with bundle.open("video.mp4") as source, video.open("wb") as target:
                    shutil.copyfileobj(source, target, length=1024**2)
                measured = probe_video(video)
    except (BadZipFile, EOFError, ZlibError) as exc:
        raise ArchiveError("ZIP повреждён или не прошёл проверку целостности.") from exc
    expected = metadata["recording"]
    for field in ("width", "height", "codec", "first_pts_us"):
        if expected[field] != measured[field]:
            raise ArchiveError(f"Поле recording.{field} не совпадает с видео.")
    if abs(expected["duration_ms"] - measured["duration_ms"]) > max(100, measured["duration_ms"] / 100):
        raise ArchiveError("Длительность video.mp4 не совпадает с метаданными.")
    return ValidatedArchive(metadata, points)
