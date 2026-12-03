import json
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from jsonschema import Draft202012Validator

from backend.archive import ArchiveError, METADATA_VALIDATOR, parse_gps, validate_archive
from scripts.export_openapi import contract
from scripts.generate_fixture import generate_fixture
from worker.geotag import LocationTimeline


ROOT = Path(__file__).resolve().parents[1]
HEADER = b"utc_time_ms,elapsed_realtime_ns,lat,lon,horizontal_accuracy_m\n"


def test_openapi_matches_versioned_contract():
    assert json.loads((ROOT / "contracts/openapi.yaml").read_text(encoding="utf-8")) == contract()


@pytest.mark.parametrize(("no_gps", "no_anchor"), [(False, False), (True, False), (False, True), (True, True)])
def test_fixture_contract(tmp_path, no_gps, no_anchor):
    Draft202012Validator.check_schema(METADATA_VALIDATOR.schema)
    path = generate_fixture(tmp_path, no_gps=no_gps, no_anchor=no_anchor)
    result = validate_archive(path, UUID(path.stem[5:]), 1024**2)
    assert result.metadata["synthetic"] is True
    assert result.metadata["recording"]["first_pts_us"] == 250_000
    assert len(result.gps_points) == (0 if no_gps else 3)
    assert (result.metadata["recording"]["video_anchor_elapsed_realtime_ns"] is None) == no_anchor


def test_fixture_is_repeatable(tmp_path):
    first = generate_fixture(tmp_path / "first")
    second = generate_fixture(tmp_path / "second")
    assert first.name == second.name
    assert first.read_bytes() == second.read_bytes()


def test_camerax_status_anchor_contract(tmp_path):
    path = generate_fixture(tmp_path)
    example = ROOT / "contracts/fixtures/camerax-recording.example.json"
    recording = json.loads(example.read_text(encoding="utf-8"))
    target = tmp_path / "android.zip"
    with ZipFile(path) as original, ZipFile(target, "w") as archive:
        metadata = json.loads(original.read("metadata.json")) | {"recording": recording}
        archive.writestr("metadata.json", json.dumps(metadata))
        for name in ("video.mp4", "gps.csv"):
            archive.writestr(name, original.read(name))

    fixture = validate_archive(target, UUID(path.stem[5:]), 1024**2)
    timeline = LocationTimeline(fixture.gps_points, fixture.metadata["recording"])
    found = timeline.at(recording["first_pts_us"] + 250_000)
    assert found["gps_method"] == "interpolated"
    assert found["lat"] is not None and found["lon"] is not None
    assert found["sync_uncertainty_ms"] == 125.5
    assert not METADATA_VALIDATOR.is_valid(metadata | {"recording": recording | {"sync_uncertainty_ms": 501}})


def test_archive_rejects_unknown_file_and_wrong_uuid(tmp_path):
    path = generate_fixture(tmp_path)
    trip_id = UUID(path.stem[5:])
    with pytest.raises(ArchiveError, match="UUID"):
        validate_archive(path, uuid4(), 1024**2)
    with ZipFile(path, "a") as archive:
        archive.writestr("notes.txt", "Unexpected extra member")
    with pytest.raises(ArchiveError, match="только"):
        validate_archive(path, trip_id, 1024**2)


def test_accepts_deflated_entries_with_zip64_headers(tmp_path):
    source = generate_fixture(tmp_path)
    target = tmp_path / "zip64.zip"
    with ZipFile(source) as original, ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for name in original.namelist():
            with archive.open(name, "w", force_zip64=True) as entry:
                entry.write(original.read(name))
    result = validate_archive(target, UUID(source.stem[5:]), 1024**2)
    assert len(result.gps_points) == 3


def test_impossible_coordinates_and_unsorted_gps_are_rejected():
    with pytest.raises(ArchiveError, match="строке 2"):
        parse_gps(HEADER + b"1,1,nan,0,5\n", 1)
    with pytest.raises(ArchiveError, match="без убывания"):
        parse_gps(HEADER + b"1,2,0,1,5\n1,1,1,0,5\n", 2)


def test_duplicate_gps_timestamps_are_preserved():
    points = parse_gps(HEADER + b"1,1,0,1,5\n1,1,1,0,4\n", 2)
    assert [point["horizontal_accuracy_m"] for point in points] == [5, 4]
