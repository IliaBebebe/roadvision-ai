import hashlib
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, text, update
from sqlalchemy.engine import make_url

from backend.archive import probe_video
from backend.config import Settings, database_engine
from backend.devices import create_invite
from backend.main import create_app
from backend.tables import gps_points, observations, processing_jobs, trips, upload_devices
from scripts.generate_fixture import generate_fixture
from worker.__main__ import prepare_next


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "roadvision-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BINARY = AUTH | {"Content-Type": "application/octet-stream"}


@pytest.fixture
def settings(tmp_path, monkeypatch):
    test_url = os.environ.get("ROADVISION_TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Set ROADVISION_TEST_DATABASE_URL to run the PostgreSQL integration tests.")
    url = make_url(test_url)
    database = f"roadvision_test_{uuid4().hex}"
    admin = database_engine(url.set(database="postgres").render_as_string(hide_password=False))

    def admin_command(statement):
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(statement))

    try:
        admin_command(f'CREATE DATABASE "{database}" TEMPLATE template0')
        try:
            database_url = url.set(database=database).render_as_string(hide_password=False)
            monkeypatch.setenv("ROADVISION_DATABASE_URL", database_url)
            command.upgrade(Config(ROOT / "alembic.ini"), "head")
            yield Settings(database_url, TOKEN, tmp_path / "storage", 4096, 1024**2)
        finally:
            admin_command(f'DROP DATABASE "{database}" WITH (FORCE)')
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def fixture_archive(tmp_path_factory):
    path = generate_fixture(tmp_path_factory.mktemp("fixture"))
    return path, path.read_bytes()


def descriptor(path, data):
    return {
        "trip_id": path.stem[5:], "filename": path.name, "total_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(), "schema_version": "1.0",
    }


def start_upload(client, payload):
    response = client.post("/api/v1/uploads", json=payload, headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


def put_chunk(client, upload, index, data, headers=BINARY):
    size = upload["chunk_size_bytes"]
    return client.put(
        f"/api/v1/uploads/{upload['upload_id']}/chunks/{index}",
        content=data[index * size:(index + 1) * size], headers=headers,
    )


def test_upload_token_is_scoped_and_can_deliver_an_archive(settings, fixture_archive):
    key = "roadvision-test-upload-key"
    auth = {"Authorization": f"Bearer {key}"}
    access = "/api/v1/uploads/access"
    path, data = fixture_archive
    settings = replace(settings, upload_token=key)
    with TestClient(create_app(settings)) as client:
        assert client.get(access).status_code == 401
        assert client.get(access, headers=AUTH).json()["status"] == "ok"
        assert client.get(access, headers=auth).json()["status"] == "ok"
        assert client.get("/api/v1/trips", headers=auth).status_code == 401
        assert client.delete(f"/api/v1/trips/{uuid4()}", headers=auth).status_code == 401

    with TestClient(create_app(replace(settings, upload_only=True))) as client:
        assert client.get(access, headers=AUTH).status_code == 401
        assert client.get("/api/v1/trips", headers=AUTH).status_code == 404
        assert client.get(access, headers=auth).json()["status"] == "ok"
        upload = client.post("/api/v1/uploads", json=descriptor(path, data), headers=auth).raise_for_status().json()
        url = f"/api/v1/uploads/{upload['upload_id']}"
        assert client.get(url, headers=auth).json() == upload
        for index in upload["missing_chunk_indices"]:
            put_chunk(client, upload, index, data, auth | {"Content-Type": "application/octet-stream"}).raise_for_status()
        receipt = client.post(url + "/complete", headers=auth).raise_for_status().json()
        assert receipt["trip_id"] == descriptor(path, data)["trip_id"]


def test_one_time_device_enrollment_resumes_own_upload_and_is_revocable(settings, fixture_archive):
    engine = database_engine(settings.database_url)
    try:
        device, invite = create_invite(engine)
        another, other_invite = create_invite(engine)
        _, expired = create_invite(engine, timedelta(seconds=-1))
        path, data = fixture_archive
        credentials = {"invitation": invite, "installation_key": "a" * 64}
        auth = {"Authorization": f"Bearer rv1.{device}.{'a' * 64}"}
        other = {"Authorization": f"Bearer rv1.{another}.{'b' * 64}"}
        endpoint = "/api/v1/devices/enroll"
        access = "/api/v1/uploads/access"
        with TestClient(create_app(replace(settings, upload_only=True))) as client:
            assert client.get(access, headers=auth).status_code == 401
            assert client.post(endpoint, json=credentials | {"invitation": expired}).status_code == 403
            assert client.post(endpoint, json=credentials).json() == {"device_id": str(device)}
            assert client.post(endpoint, json=credentials).json() == {"device_id": str(device)}
            assert client.post(endpoint, json=credentials | {"installation_key": "b" * 64}).status_code == 409
            client.post(endpoint, json={"invitation": other_invite, "installation_key": "b" * 64}).raise_for_status()
            assert client.get(access, headers=auth).status_code == 200
            assert client.get("/api/v1/trips", headers=auth).status_code == 404
            assert client.get(access, headers=AUTH).status_code == 401
            upload = client.post("/api/v1/uploads", json=descriptor(path, data), headers=auth).raise_for_status().json()
            url = f"/api/v1/uploads/{upload['upload_id']}"
            assert client.get(url, headers=other).status_code == 404
            assert client.post(url + "/complete", headers=other).status_code == 404
            assert client.put(url + "/chunks/0", content=data[:4096], headers=other | {
                "Content-Type": "application/octet-stream",
            }).status_code == 404
            assert client.post("/api/v1/uploads", json=descriptor(path, data), headers=other).status_code == 409
            for index in upload["missing_chunk_indices"]:
                put_chunk(client, upload, index, data, auth | {"Content-Type": "application/octet-stream"}).raise_for_status()
            assert client.post(url + "/complete", headers=auth).raise_for_status().json()["trip_id"] == upload["trip_id"]
            assert client.post(url + "/complete", headers=auth).raise_for_status().json()["trip_id"] == upload["trip_id"]
            with engine.begin() as connection:
                connection.execute(update(upload_devices).where(upload_devices.c.id == device).values(revoked_at=func.now()))
            assert client.get(access, headers=auth).status_code == 401
            assert client.post(endpoint, json=credentials).status_code == 403
    finally:
        engine.dispose()


def test_resume_finalize_extract_and_read_trip(settings, fixture_archive):
    path, data = fixture_archive
    payload = descriptor(path, data)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/health").json()["status"] == "ok"
        assert client.post("/api/v1/uploads", json=payload).json()["code"] == "unauthorized"
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(lambda _: start_upload(client, payload), range(2))
        assert first == second
        assert len(first["missing_chunk_indices"]) > 1
        chunk = put_chunk(client, first, 0, data)
        assert chunk.status_code == 200, chunk.text
        assert put_chunk(client, first, 0, data).json() == chunk.json()
        assert put_chunk(client, first, 0, b"?" + data[1:]).json()["code"] == "chunk_conflict"
        missing = client.post(f"/api/v1/uploads/{first['upload_id']}/complete", headers=AUTH)
        assert missing.status_code == 409
        assert missing.json()["code"] == "chunks_missing"
        assert missing.json()["details"]["missing_chunk_indices"] == chunk.json()["missing_chunk_indices"]

    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, payload)
        assert upload == chunk.json()
        assert 0 not in upload["missing_chunk_indices"]
        status_url = f"/api/v1/uploads/{upload['upload_id']}"
        assert client.get(status_url, headers=AUTH).json() == upload
        wrong = client.post("/api/v1/uploads", json=payload | {"sha256": "0" * 64}, headers=AUTH)
        assert wrong.status_code == 409 and wrong.json()["code"] == "trip_conflict"
        for index in reversed(upload["missing_chunk_indices"]):
            response = put_chunk(client, upload, index, data)
            assert response.status_code == 200, response.text

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: client.post(status_url + "/complete", headers=AUTH), range(2)))
        for response in results:
            assert response.status_code == 200, response.text
            assert response.json() == {"trip_id": upload["trip_id"], "status": "QUEUED"}
        assert start_upload(client, payload)["status"] == "ACCEPTED"
        assert (settings.storage_dir / "archives" / f"{upload['trip_id']}.zip").read_bytes() == data
        assert len(client.get("/api/v1/trips", headers=AUTH).json()) == 1
        trip_url = f"/api/v1/trips/{upload['trip_id']}"
        trip = client.get(trip_url, headers=AUTH).json()
        assert trip["stage"] == "extracting" and trip["gps_points_count"] == 3 and trip["synthetic"]
        assert client.get(trip_url + "/track", headers=AUTH).json() == {
            "type": "MultiLineString",
            "coordinates": [[[0, 0], [0.00001, 0.00002], [0.00002, 0.00004]]],
            "reason": None,
        }
        engine = database_engine(settings.database_url)
        try:
            assert str(prepare_next(settings, engine)[0]) == upload["trip_id"]
            assert prepare_next(settings, engine) is None
        finally:
            engine.dispose()
        assert client.get(trip_url, headers=AUTH).json()["stage"] == "ready_for_detection"
        assert set(file.name for file in (settings.storage_dir / "trips" / upload["trip_id"]).iterdir()) == {
            "video.mp4", "metadata.json", "gps.csv",
        }
        assert not list((settings.storage_dir / "incoming" / upload["trip_id"] / "chunks").glob("*.part"))


def test_wrong_hash_resets_chunks_for_retry(settings, fixture_archive):
    path, data = fixture_archive
    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, descriptor(path, data))
        url = f"/api/v1/uploads/{upload['upload_id']}"
        bad = client.put(url + "/chunks/0", content=b"short", headers=BINARY)
        assert bad.status_code == 422 and bad.json()["code"] == "invalid_chunk_size"
        for index in upload["missing_chunk_indices"]:
            assert put_chunk(client, upload, index, b"?" + data[1:]).status_code == 200
        rejected = client.post(url + "/complete", headers=AUTH)
        assert rejected.status_code == 422 and rejected.json()["code"] == "archive_hash_mismatch"
        assert client.get(url, headers=AUTH).json()["missing_chunk_indices"] == upload["missing_chunk_indices"]
        for index in upload["missing_chunk_indices"]:
            assert put_chunk(client, upload, index, data).status_code == 200
        assert client.post(url + "/complete", headers=AUTH).status_code == 200


def test_invalid_archive_does_not_create_trip(settings):
    path = Path(f"trip_{uuid4()}.zip")
    data = b"Broken test archive"
    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, descriptor(path, data))
        assert put_chunk(client, upload, 0, data).status_code == 200
        response = client.post(f"/api/v1/uploads/{upload['upload_id']}/complete", headers=AUTH)
        assert response.status_code == 422 and response.json()["code"] == "invalid_archive"
        assert client.get("/api/v1/trips", headers=AUTH).json() == []


def test_delete_trip_retries_blocked_file_cleanup_and_rejects_reupload(settings, fixture_archive, monkeypatch):
    path, data = fixture_archive
    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, descriptor(path, data))
        for index in upload["missing_chunk_indices"]:
            assert put_chunk(client, upload, index, data).status_code == 200
        assert client.post(f"/api/v1/uploads/{upload['upload_id']}/complete", headers=AUTH).status_code == 200
        url = f"/api/v1/trips/{upload['trip_id']}"
        archive = (settings.storage_dir / "archives" / f"{upload['trip_id']}.zip").resolve()
        assert client.delete(url).status_code == 401
        unlink = Path.unlink

        def blocked(path, *args, **kwargs):
            if path == archive:
                raise PermissionError("Test file lock")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as blocked_file:
            blocked_file.setattr(Path, "unlink", blocked)
            assert client.delete(url, headers=AUTH).json()["status"] == "PENDING"
        assert client.get(url, headers=AUTH).status_code == 404 and archive.is_file()
        replay = client.post("/api/v1/uploads", json=descriptor(path, data), headers=AUTH)
        assert replay.status_code == 409 and replay.json()["code"] == "trip_deleted"
        assert client.delete(url, headers=AUTH).json()["status"] == "DELETED"
        assert client.delete(url, headers=AUTH).json()["status"] == "DELETED"
        assert not archive.exists()


def test_dashboard_and_trips_filter_sources_with_legacy_archives(settings):
    field, legacy, synthetic = uuid4(), uuid4(), uuid4()
    reclassified = uuid4()
    endpoint = "/api/v1/dashboard"
    empty_classes = {"D00": 0, "D10": 0, "D20": 0, "D40": 0}
    with TestClient(create_app(settings)) as client:
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint + "?source=missing", headers=AUTH).status_code == 422
        empty = client.get(endpoint, headers=AUTH).raise_for_status().json()
        assert empty["source"] == "field" and empty["trips_count"] == 0
        assert empty["observations_by_class"] == empty_classes
        assert empty["route_distance_m"] is None and empty["unique_defects_count"] == 0

        engine = database_engine(settings.database_url)
        try:
            with engine.begin() as connection:
                for trip_id, fields, status in [
                    (field, {"synthetic": False}, "COMPLETED"), (legacy, {}, "QUEUED"),
                    (synthetic, {"synthetic": True}, "FAILED"),
                ]:
                    connection.execute(insert(trips).values(
                        id=trip_id, archive_path=f"archives/{trip_id}.zip", archive_sha256="0" * 64,
                        recorded_at=func.now(), archive_metadata={
                            "fixture": "dashboard test", "device": {"model": "Synthetic test metadata"},
                            "recording": {"duration_ms": 2000}, "gps": {"points_count": 0}, **fields,
                        },
                    ))
                    connection.execute(insert(processing_jobs).values(
                        id=uuid4(), trip_id=trip_id, status=status, stage="extracting",
                    ))
                for sequence, (trip_id, seconds, lon) in enumerate([
                    (field, 0, 0), (field, 1, 0.001), (field, 5, 1), (field, 8, 1.001), (legacy, 2, 2),
                ]):
                    connection.execute(insert(gps_points).values(
                        trip_id=trip_id, sequence=sequence, utc_time_ms=seconds * 1_000,
                        elapsed_realtime_ns=seconds * 1_000_000_000, lat=0, lon=lon, horizontal_accuracy_m=4,
                    ))
                for observation, trip_id, code, status in [
                    (reclassified, field, "D20", "needs_review"), (uuid4(), field, "D00", "auto_detected"),
                    (uuid4(), synthetic, "D10", "rejected"),
                ]:
                    connection.execute(insert(observations).values(
                        id=observation, trip_id=trip_id, best_pts_us=0,
                        detection={"class_code": code, "review_status": status},
                    ))
        finally:
            engine.dispose()

        field_summary = client.get(endpoint, headers=AUTH).raise_for_status().json()
        assert field_summary["trips_count"] == 2
        assert field_summary["trips_by_status"] == {"QUEUED": 1, "PROCESSING": 0, "COMPLETED": 1, "FAILED": 0}
        assert field_summary["trips_with_routes"] == 1
        assert field_summary["route_distance_m"] == pytest.approx(222.39, abs=0.03)
        assert field_summary["observations_count"] == field_summary["pending_review_count"] == 2
        assert field_summary["observations_by_class"] == empty_classes | {"D00": 1, "D20": 1}

        assert client.post(f"/api/v1/observations/{reclassified}/review", headers=AUTH, json={
            "request_id": str(uuid4()), "action": "reclassify", "class_code": "D40",
        }).status_code == 200
        all_summary = client.get(endpoint + "?source=all", headers=AUTH).raise_for_status().json()
        assert all_summary["trips_count"] == all_summary["observations_count"] == 3
        assert all_summary["pending_review_count"] == 1
        assert all_summary["route_distance_m"] == field_summary["route_distance_m"]
        assert all_summary["observations_by_class"] == {"D00": 1, "D10": 1, "D20": 0, "D40": 1}
        assert all_summary["unique_defects_count"] == 0

        test_summary = client.get(endpoint + "?source=test", headers=AUTH).raise_for_status().json()
        assert test_summary["trips_count"] == test_summary["observations_count"] == 1
        assert test_summary["pending_review_count"] == test_summary["trips_with_routes"] == 0
        assert test_summary["route_distance_m"] is None
        assert test_summary["observations_by_class"] == empty_classes | {"D10": 1}

        trip_list = "/api/v1/trips"
        for params, expected in [
            ({}, {field, legacy, synthetic}),
            ({"source": "all"}, {field, legacy, synthetic}),
            ({"source": "field"}, {field, legacy}),
            ({"source": "test", "limit": 1}, {synthetic}),
            ({"source": "test", "limit": 1, "offset": 1}, set()),
            ({"source": "field", "status": "QUEUED"}, {legacy}),
        ]:
            rows = client.get(trip_list, params=params, headers=AUTH).raise_for_status().json()
            assert {row["trip_id"] for row in rows} == {str(trip_id) for trip_id in expected}
        assert client.get(trip_list, params={"source": "missing"}, headers=AUTH).status_code == 422


def test_review_queue_pages_across_trips_and_removes_resolved_observations(settings):
    first_trip, second_trip, test_trip = uuid4(), uuid4(), uuid4()
    first, second, third, rejected, synthetic = (uuid4() for _ in range(5))
    engine = database_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            for index, trip in enumerate((first_trip, second_trip, test_trip)):
                connection.execute(insert(trips).values(
                    id=trip, archive_path=f"archives/{trip}.zip", archive_sha256="0" * 64,
                    recorded_at=func.now(), received_at=func.now() + timedelta(seconds=index),
                    archive_metadata={"synthetic": trip == test_trip, "device": {"model": "Queue fixture"}},
                ))
                connection.execute(insert(processing_jobs).values(
                    id=uuid4(), trip_id=trip, status="COMPLETED", stage="completed",
                ))
            for observation, trip, pts, code, status in [
                (first, first_trip, 0, "D40", "auto_detected"), (second, first_trip, 1, "D00", "needs_review"),
                (third, second_trip, 0, "D40", "needs_review"), (rejected, second_trip, 1, "D40", "rejected"),
                (synthetic, test_trip, 0, "D40", "needs_review"),
            ]:
                connection.execute(insert(observations).values(
                    id=observation, trip_id=trip, best_pts_us=pts,
                    detection={"class_code": code, "review_status": status},
                ))
    finally:
        engine.dispose()

    endpoint = "/api/v1/review-queue"
    with TestClient(create_app(settings)) as client:
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint + "?class=D99", headers=AUTH).status_code == 422
        page = client.get(endpoint + "?limit=2", headers=AUTH).raise_for_status().json()
        assert [item["id"] for item in page["items"]] == [str(first), str(second)]
        assert page["has_more"] and page["items"][0]["review_status"] == "auto_detected"
        assert all(not item["synthetic"] and item["device_model"] == "Queue fixture" for item in page["items"])
        tail = client.get(endpoint + "?limit=2&offset=2", headers=AUTH).raise_for_status().json()
        assert [item["trip_id"] for item in tail["items"]] == [str(second_trip)] and not tail["has_more"]
        test_page = client.get(endpoint + "?source=test", headers=AUTH).raise_for_status().json()
        assert [item["id"] for item in test_page["items"]] == [str(synthetic)] and not test_page["has_more"]
        filtered = client.get(endpoint + "?class=D40&source=all", headers=AUTH).raise_for_status().json()
        assert [item["id"] for item in filtered["items"]] == [str(first), str(third), str(synthetic)]

        event = client.post(f"/api/v1/observations/{first}/review", headers=AUTH, json={
            "request_id": str(uuid4()), "action": "reclassify", "class_code": "D10", "comment": "Тест очереди",
        }).raise_for_status().json()
        assert event["status"] == "confirmed"
        refreshed = client.get(endpoint + "?limit=2", headers=AUTH).raise_for_status().json()
        assert [item["id"] for item in refreshed["items"]] == [str(second), str(third)]
        assert not refreshed["has_more"]
        assert client.get("/api/v1/dashboard", headers=AUTH).json()["pending_review_count"] == 2


def test_review_history_preserves_detector_output_and_replays_once(settings, fixture_archive):
    path, data = fixture_archive
    observation_id = uuid4()
    detection = {
        "class_code": "D20", "confidence": 0.8, "bbox": [10, 10, 20, 20],
        "first_pts_us": 250_000, "last_pts_us": 500_000, "hits": 3,
        "model_sha256": "0" * 64, "review_status": "needs_review", "lat": None, "lon": None,
        "gps_method": "missing", "gps_accuracy_m": None, "gps_time_offset_ms": None, "sync_uncertainty_ms": None,
    }
    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, descriptor(path, data))
        for index in upload["missing_chunk_indices"]:
            assert put_chunk(client, upload, index, data).status_code == 200
        assert client.post(f"/api/v1/uploads/{upload['upload_id']}/complete", headers=AUTH).status_code == 200

    engine = database_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            connection.execute(insert(observations).values(
                id=observation_id, trip_id=upload["trip_id"], best_pts_us=250_000, detection=detection,
            ))
    finally:
        engine.dispose()

    observation_url = f"/api/v1/observations/{observation_id}"
    review_url = observation_url + "/review"
    correction = {"request_id": str(uuid4()), "action": "reclassify", "class_code": "D40", "comment": "  Тестовая правка  "}
    with TestClient(create_app(settings)) as client:
        assert client.get(observation_url, headers=AUTH).json()["reviews"] == []
        assert client.post(review_url, json=correction).status_code == 401
        assert client.post(review_url, json=correction | {"class_code": None}, headers=AUTH).status_code == 422
        assert client.post(review_url, json=correction | {"action": "confirm"}, headers=AUTH).status_code == 422
        assert client.post(review_url, json=correction | {"comment": "\x00"}, headers=AUTH).status_code == 422
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(lambda _: client.post(review_url, json=correction, headers=AUTH), range(2))
        assert first.status_code == second.status_code == 200, first.text
        assert first.json() == second.json()
        assert first.json()["comment"] == "Тестовая правка"
        assert first.json()["previous_class_code"] == "D20"
        assert first.json()["previous_status"] == "needs_review"
        assert first.json()["status"] == "confirmed"
        assert client.post(review_url, json=correction | {"class_code": "D00"}, headers=AUTH).status_code == 409
        for action, status in [("confirm", "confirmed"), ("reject", "rejected")]:
            response = client.post(review_url, json={"request_id": str(uuid4()), "action": action}, headers=AUTH)
            assert response.status_code == 200, response.text
            assert response.json()["class_code"] == "D40"
            assert response.json()["status"] == status

    with TestClient(create_app(settings)) as client:
        assert client.post(review_url, json=correction, headers=AUTH).json() == first.json()
        detail = client.get(observation_url, headers=AUTH).json()
        assert detail["class_code"] == "D40" and detail["review_status"] == "rejected"
        assert detail["detected_class_code"] == "D20" and detail["confidence"] == detection["confidence"]
        assert [event["action"] for event in detail["reviews"]] == ["reject", "confirm", "reclassify"]
        listing = client.get(f"/api/v1/trips/{upload['trip_id']}/observations", headers=AUTH).json()
        assert listing == [{key: value for key, value in detail.items() if key != "reviews"}]


def test_confirmed_defect_links_two_trips_preserves_history_and_counts_once(settings):
    first, second, synthetic = uuid4(), uuid4(), uuid4()
    engine = database_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            for observation_id, is_synthetic in [(first, False), (second, False), (synthetic, True)]:
                trip = uuid4()
                connection.execute(insert(trips).values(
                    id=trip, archive_path=f"archives/{trip}.zip", archive_sha256="0" * 64, recorded_at=func.now(),
                    archive_metadata={"fixture": "defect integration test", "synthetic": is_synthetic},
                ))
                connection.execute(insert(processing_jobs).values(
                    id=uuid4(), trip_id=trip, status="COMPLETED", stage="completed",
                ))
                connection.execute(insert(observations).values(
                    id=observation_id, trip_id=trip, best_pts_us=250_000, detection={
                        "class_code": "D40", "confidence": 0.8, "bbox": [10, 10, 20, 20],
                        "first_pts_us": 250_000, "last_pts_us": 500_000, "hits": 2,
                        "model_sha256": "0" * 64, "review_status": "needs_review", "lat": 55.0, "lon": 37.0,
                        "gps_method": "nearest", "gps_accuracy_m": 5.0, "gps_time_offset_ms": 100,
                        "sync_uncertainty_ms": 50,
                    },
                ))
    finally:
        engine.dispose()

    def decision(client, observation, action, **fields):
        return client.post(f"/api/v1/observations/{observation}/review", headers=AUTH, json={
            "request_id": str(uuid4()), "action": action, **fields,
        })

    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/defects").status_code == 401
        assert decision(client, first, "link").json()["code"] == "observation_not_confirmed"
        for observation in (first, second, synthetic):
            decision(client, observation, "confirm").raise_for_status()
        create_request = {"request_id": str(uuid4()), "action": "link"}
        review_url = f"/api/v1/observations/{first}/review"
        event = client.post(review_url, headers=AUTH, json=create_request).raise_for_status().json()
        assert client.post(review_url, headers=AUTH, json=create_request).json() == event
        defect_id = event["defect_id"]
        assert defect_id and event["previous_defect_id"] is None
        assert decision(client, synthetic, "link", defect_id=defect_id).json()["code"] == "defect_incompatible"
        assert decision(client, second, "link", defect_id=defect_id).raise_for_status().json()["defect_id"] == defect_id
        assert client.get("/api/v1/defects?bbox=36,54,38,56&class=D40", headers=AUTH).json()["items"][0]["id"] == defect_id
        assert client.get("/api/v1/defects?bbox=38,54,40,56", headers=AUTH).json()["items"] == []
        assert client.get("/api/v1/defects?bbox=NaN,54,40,56", headers=AUTH).status_code == 422
        defect_url = f"/api/v1/defects/{defect_id}"
        detail = client.get(defect_url, headers=AUTH).raise_for_status().json()
        assert detail["observation_count"] == 2
        assert len({item["trip_id"] for item in detail["observations"]}) == 2
        summary = client.get("/api/v1/dashboard", headers=AUTH).json()
        assert summary["observations_count"] == 2 and summary["unique_defects_count"] == 1

        reclassified = decision(client, second, "reclassify", class_code="D20").raise_for_status().json()
        assert reclassified["previous_defect_id"] == defect_id and reclassified["defect_id"] is None
        assert client.get(defect_url, headers=AUTH).json()["observation_count"] == 1
        unlinked = decision(client, first, "unlink").raise_for_status().json()
        assert unlinked["previous_defect_id"] == defect_id and unlinked["defect_id"] is None
        assert client.get(defect_url, headers=AUTH).status_code == 404
        assert client.get("/api/v1/dashboard", headers=AUTH).json()["unique_defects_count"] == 0
        history = client.get(f"/api/v1/observations/{first}", headers=AUTH).json()["reviews"]
        assert [action["action"] for action in history] == ["unlink", "link", "confirm"]
        assert client.post(review_url, headers=AUTH, json=create_request).json() == event


def test_real_detector_publishes_observations_and_images(settings, tmp_path):
    model, photo = (os.environ.get(key) for key in ("ROADVISION_TEST_MODEL", "ROADVISION_TEST_ROAD_IMAGE"))
    if not model or not photo:
        pytest.skip("Provide the local ONNX and a reference road image for the real model integration test.")
    from worker.analysis import detect_next, lease_job
    from worker.detection import RoadDetector

    template = generate_fixture(tmp_path / "template", no_anchor=True)
    clip = tmp_path / "demo.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-loop", "1", "-framerate", "10",
         "-i", photo, "-t", "1.4", "-vf", "scale=640:-2", "-an", "-pix_fmt", "yuv420p",
         "-c:v", "libx264", str(clip)],
        check=True, timeout=25,
    )
    archive = tmp_path / template.name
    with ZipFile(template) as source, ZipFile(archive, "w") as output:
        metadata = json.loads(source.read("metadata.json"))
        metadata["recording"].update(probe_video(clip))
        output.write(clip, "video.mp4")
        output.writestr("gps.csv", source.read("gps.csv"))
        output.writestr("metadata.json", json.dumps(metadata))
    data = archive.read_bytes()
    with TestClient(create_app(settings)) as client:
        upload = start_upload(client, descriptor(archive, data))
        for index in upload["missing_chunk_indices"]:
            assert put_chunk(client, upload, index, data).status_code == 200
        assert client.post(f"/api/v1/uploads/{upload['upload_id']}/complete", headers=AUTH).status_code == 200
        engine = database_engine(settings.database_url)
        try:
            assert prepare_next(settings, engine)[1] == "ready_for_detection"
            leased = lease_job(engine, uuid4())
            assert leased is not None and lease_job(engine, uuid4()) is None
            with engine.begin() as connection:
                connection.execute(update(processing_jobs).where(processing_jobs.c.id == leased["id"]).values(
                    lease_until=func.now() - timedelta(seconds=1),
                ))
            detector = RoadDetector(Path(model))
            assert detect_next(settings, engine, detector)[1] == "completed"
            assert detect_next(settings, engine, detector) is None
        finally:
            engine.dispose()

        trip_url = f"/api/v1/trips/{upload['trip_id']}"
        assert client.get(trip_url, headers=AUTH).json()["status"] == "COMPLETED"
        assert client.get(trip_url + "/track", headers=AUTH).json()["coordinates"]
        results = client.get(trip_url + "/observations", headers=AUTH).json()
        matching = [detection for detection in results if detection["class_code"] == "D40"]
        assert matching and max(detection["hits"] for detection in matching) >= 2
        assert all(detection["gps_method"] == "missing" for detection in results)
        observation = matching[0]
        assert observation["model_sha256"] == detector.model_sha256
        assert client.get(observation["original_image_url"]).status_code == 401
        original = client.get(observation["original_image_url"], headers=AUTH)
        annotated = client.get(observation["annotated_image_url"], headers=AUTH)
        assert original.status_code == annotated.status_code == 200
        assert original.headers["content-type"] == annotated.headers["content-type"] == "image/jpeg"
        assert original.content != annotated.content
        observation_url = f"/api/v1/observations/{observation['id']}"
        client.post(observation_url + "/review", headers=AUTH, json={
            "request_id": str(uuid4()), "action": "confirm", "comment": "Тест до повторного прогона",
        }).raise_for_status()
        defect_id = client.post(observation_url + "/review", headers=AUTH, json={
            "request_id": str(uuid4()), "action": "link",
        }).raise_for_status().json()["defect_id"]

        run_id = str(uuid4())
        reprocess_url = trip_url + "/reprocess"
        payload = {"request_id": run_id, "model_sha256": detector.model_sha256}
        queued = client.post(reprocess_url, headers=AUTH, json=payload)
        assert queued.status_code == 202 and queued.json()["status"] == "QUEUED"
        assert client.post(reprocess_url, headers=AUTH, json=payload).json() == queued.json()
        assert client.post(reprocess_url, headers=AUTH, json={"request_id": str(uuid4())}).status_code == 409
        assert len(client.get(trip_url + "/observations", headers=AUTH).json()) == len(results)
        engine = database_engine(settings.database_url)
        try:
            assert prepare_next(settings, engine)[1] == "ready_for_detection"
            assert lease_job(engine, uuid4(), "a" * 64) is None
            assert detect_next(settings, engine, detector)[1] == "completed"
        finally:
            engine.dispose()

        run = client.get(trip_url + "/runs", headers=AUTH).raise_for_status().json()[0]
        assert run["id"] == run_id and run["status"] == "COMPLETED" and run["model_sha256"] == detector.model_sha256
        assert client.get(trip_url, headers=AUTH).json()["active_run_id"] == run_id
        current = client.get(trip_url + "/observations", headers=AUTH).json()
        assert current and all(item["active"] and item["run_id"] == run_id for item in current)
        history = client.get(trip_url + "/observations?include_history=true", headers=AUTH).json()
        assert len(history) == len(current) + len(results)
        previous = client.get(observation_url, headers=AUTH).json()
        assert not previous["active"] and previous["review_status"] == "confirmed" and previous["defect_id"] == defect_id
        assert previous["reviews"][-1]["comment"] == "Тест до повторного прогона"
        assert client.get(previous["original_image_url"], headers=AUTH).content == original.content
        assert (settings.storage_dir / "archives" / f"{upload['trip_id']}.zip").read_bytes() == data
        summary = client.get("/api/v1/dashboard?source=test", headers=AUTH).json()
        assert summary["observations_count"] == len(current) and summary["unique_defects_count"] == 1
        assert all(item["id"] != observation["id"]
                   for item in client.get("/api/v1/review-queue?source=test", headers=AUTH).json()["items"])
        csv = client.get(trip_url + "/export?format=csv", headers=AUTH).raise_for_status()
        assert "best_pts_us" in csv.text and observation["id"] not in csv.text
        geojson = client.get(trip_url + "/export?format=geojson", headers=AUTH).raise_for_status().json()
        assert len(geojson["features"]) == len(current) and all(feature["geometry"] is None for feature in geojson["features"])

        assert client.delete(trip_url, headers=AUTH).raise_for_status().json()["status"] == "DELETED"
        assert client.get(observation_url, headers=AUTH).status_code == 404
        assert client.get(f"/api/v1/defects/{defect_id}", headers=AUTH).status_code == 404
        assert not (settings.storage_dir / "archives" / f"{upload['trip_id']}.zip").exists()
        assert not (settings.storage_dir / "trips" / upload["trip_id"]).exists()
        assert all(not (settings.storage_dir / "observations" / item["id"]).exists() for item in history)
