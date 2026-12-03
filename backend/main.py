import csv
import hashlib
import io
import os
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from backend.archive import ArchiveError
from backend.config import Settings, database_engine
from backend.devices import KEY_PATTERN, enroll_device, identify_device
from backend.errors import ApiError
from backend.service import Service
from backend.tables import upload_sessions


VERSION = "0.1.0"
JobStatus = Literal["QUEUED", "PROCESSING", "COMPLETED", "FAILED"]
ClassCode = Literal["D00", "D10", "D20", "D40"]
ReviewAction = Literal["confirm", "reject", "reclassify", "link", "unlink"]
TripSource = Literal["field", "test", "all"]


class ErrorResponse(BaseModel):
    code: str
    message: str
    details: dict
    request_id: UUID


class Health(BaseModel):
    status: Literal["ok"]
    version: str


class Capabilities(BaseModel):
    schema_version: Literal["1.0"]
    max_archive_bytes: int
    chunk_size_bytes: int


class DeviceEnrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invitation: str = Field(pattern=KEY_PATTERN, repr=False)
    installation_key: str = Field(pattern=KEY_PATTERN, repr=False)


class DeviceReceipt(BaseModel):
    device_id: UUID


class UploadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trip_id: UUID
    filename: str = Field(max_length=64)
    total_size: int = Field(strict=True, gt=0)
    sha256: str = Field(pattern="^[a-fA-F0-9]{64}$")
    schema_version: Literal["1.0"]


class UploadState(BaseModel):
    upload_id: UUID
    trip_id: UUID
    chunk_size_bytes: int
    missing_chunk_indices: list[int]
    status: Literal["RECEIVING", "ACCEPTED"]


class UploadComplete(BaseModel):
    trip_id: UUID
    status: JobStatus


class TripSummary(BaseModel):
    trip_id: UUID
    recorded_at: AwareDatetime
    received_at: AwareDatetime
    device_model: str
    duration_ms: int
    gps_points_count: int
    synthetic: bool
    status: JobStatus
    stage: str
    progress: int
    error_code: str | None
    active_run_id: UUID | None


class TripDetails(TripSummary):
    archive_metadata: dict


class Track(BaseModel):
    type: Literal["MultiLineString"]
    coordinates: list[list[tuple[float, float]]]
    reason: Literal["no_gps", "insufficient_contiguous_points"] | None


class Observation(BaseModel):
    id: UUID
    trip_id: UUID
    defect_id: UUID | None
    synthetic: bool
    run_id: UUID | None
    active: bool
    class_code: ClassCode
    detected_class_code: ClassCode
    confidence: float
    bbox: tuple[int, int, int, int]
    first_pts_us: int
    last_pts_us: int
    best_pts_us: int
    hits: int
    model_sha256: str
    review_status: str
    lat: float | None
    lon: float | None
    gps_method: Literal["interpolated", "nearest", "missing"]
    gps_accuracy_m: float | None
    gps_time_offset_ms: float | None
    sync_uncertainty_ms: float | None
    original_image_url: str
    annotated_image_url: str


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{
        "request_id": "a6c83b70-59bb-450f-ad61-14922c67da0c", "action": "reclassify",
        "class_code": "D40", "comment": "На исходном кадре видна выбоина.",
    }]})

    request_id: UUID
    action: ReviewAction
    class_code: ClassCode | None = None
    defect_id: UUID | None = None
    comment: str | None = Field(default=None, max_length=1000, pattern=r"^[^\x00]*$")

    @model_validator(mode="after")
    def validate_reclassification(self):
        if (self.action == "reclassify") != (self.class_code is not None):
            raise ValueError("Укажите новый класс только для действия reclassify.")
        if self.defect_id is not None and self.action != "link":
            raise ValueError("Укажите дефект только для действия link.")
        return self


class ReviewEvent(BaseModel):
    request_id: UUID
    action: ReviewAction
    previous_class_code: ClassCode
    class_code: ClassCode
    previous_status: str
    status: Literal["confirmed", "rejected"]
    previous_defect_id: UUID | None
    defect_id: UUID | None
    comment: str | None
    created_at: AwareDatetime


class ObservationDetails(Observation):
    reviews: list[ReviewEvent]


class DefectSummary(BaseModel):
    id: UUID
    class_code: ClassCode
    synthetic: bool
    status: Literal["confirmed"]
    observation_count: int
    first_recorded_at: AwareDatetime
    last_recorded_at: AwareDatetime
    representative_observation_id: UUID
    lat: float | None
    lon: float | None


class DefectObservation(Observation):
    recorded_at: AwareDatetime


class DefectDetails(DefectSummary):
    observations: list[DefectObservation]


class DefectPage(BaseModel):
    items: list[DefectSummary]
    has_more: bool


class ReprocessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{
        "request_id": "7f6b2351-b03e-4f58-b047-c11645542a4b", "model_sha256": None,
    }]})

    request_id: UUID
    model_sha256: str | None = Field(default=None, pattern="^[a-fA-F0-9]{64}$")


class AnalysisRun(BaseModel):
    id: UUID
    trip_id: UUID
    requested_model_sha256: str | None
    model_sha256: str | None
    status: JobStatus
    error_code: str | None
    created_at: AwareDatetime


class TripDeletion(BaseModel):
    trip_id: UUID
    status: Literal["DELETED", "PENDING"]


class Dashboard(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "source": "test", "trips_count": 2,
        "trips_by_status": {"QUEUED": 0, "PROCESSING": 0, "COMPLETED": 2, "FAILED": 0},
        "trips_with_routes": 0, "route_distance_m": None, "observations_count": 114,
        "pending_review_count": 114, "observations_by_class": {"D00": 66, "D10": 14, "D20": 22, "D40": 12},
        "unique_defects_count": 0,
    }]})

    source: TripSource
    trips_count: int
    trips_by_status: dict[JobStatus, int]
    trips_with_routes: int
    route_distance_m: float | None
    observations_count: int
    pending_review_count: int
    observations_by_class: dict[ClassCode, int]
    unique_defects_count: int


class ReviewQueueItem(BaseModel):
    id: UUID
    trip_id: UUID
    best_pts_us: int
    recorded_at: AwareDatetime
    device_model: str
    synthetic: bool
    class_code: ClassCode
    review_status: Literal["needs_review", "auto_detected"]


class ReviewQueue(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "items": [{
            "id": "d085c179-03f5-4700-84fc-ad6c9f96984f", "trip_id": "550e8400-e29b-41d4-a716-446655440000",
            "best_pts_us": 800_000, "recorded_at": "2026-11-21T10:04:00Z", "device_model": "Тестовый импорт MP4",
            "synthetic": True, "class_code": "D40", "review_status": "needs_review",
        }],
        "has_more": False,
    }]})

    items: list[ReviewQueueItem]
    has_more: bool


def errors(*statuses: int) -> dict:
    return {status: {"model": ErrorResponse} for status in statuses}


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    try:
        west, south, east, north = map(float, value.split(","))
        if -180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= north <= 90:
            return west, south, east, north
    except ValueError:
        pass
    raise ApiError(422, "invalid_bbox", "Укажите границы карты в порядке запад, юг, восток, север.")


def error_response(error: ApiError) -> JSONResponse:
    body = ErrorResponse(
        code=error.code, message=error.message, details=error.details, request_id=uuid4(),
    )
    headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
    return JSONResponse(body.model_dump(mode="json"), status_code=error.status, headers=headers)


async def receive_chunk(request: Request, service: Service, upload_id: UUID, index: int, device_id: UUID | None) -> dict:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/octet-stream":
        raise ApiError(415, "invalid_content_type", "Чанк должен иметь тип application/octet-stream.")
    directory, expected_size = await run_in_threadpool(service.chunk_destination, upload_id, index, device_id)
    declared_size = request.headers.get("content-length")
    if declared_size is not None and declared_size != str(expected_size):
        raise ApiError(422, "invalid_chunk_size", "Размер чанка не совпадает с ожидаемым.")

    directory.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False)
    scratch = Path(temporary.name)
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary:
            async for block in request.stream():
                size += len(block)
                if size > expected_size:
                    raise ApiError(422, "invalid_chunk_size", "Чанк превышает ожидаемый размер.")
                digest.update(block)
                await run_in_threadpool(temporary.write, block)
            if size != expected_size:
                raise ApiError(422, "invalid_chunk_size", "Чанк короче ожидаемого размера.")
            await run_in_threadpool(temporary.flush)
            await run_in_threadpool(os.fsync, temporary.fileno())
        return await run_in_threadpool(service.save_chunk, upload_id, index, scratch, digest.hexdigest(), device_id)
    finally:
        scratch.unlink(missing_ok=True)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = database_engine(settings.database_url)
    service = Service(settings, engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(title="RoadVision AI API", version=VERSION, lifespan=lifespan)
    public = APIRouter(prefix="/api/v1")
    bearer = HTTPBearer(auto_error=False)

    def require_token(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> None:
        if credentials is None or not secrets.compare_digest(
            credentials.credentials.encode(), settings.device_token.encode()
        ):
            raise ApiError(401, "unauthorized", "Требуется токен RoadVision.")

    protected = APIRouter(
        prefix="/api/v1", dependencies=[Depends(require_token)], responses=errors(401, 503),
    )

    def require_upload_token(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> UUID | None:
        if credentials is not None:
            token = credentials.credentials
            if settings.upload_token and secrets.compare_digest(token.encode(), settings.upload_token.encode()):
                return None
            device = identify_device(engine, token)
            if device is not None:
                return device
        if settings.upload_only:
            raise ApiError(401, "unauthorized", "Требуется токен загрузки RoadVision.")
        require_token(credentials)
        return None

    intake = APIRouter(prefix="/api/v1", dependencies=[Depends(require_upload_token)], responses=errors(401, 503))
    UploadOwner = Annotated[UUID | None, Depends(require_upload_token)]

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, error: ApiError):
        return error_response(error)

    @app.exception_handler(ArchiveError)
    async def handle_archive_error(_request: Request, error: ArchiveError):
        return error_response(ApiError(422, "invalid_archive", str(error)))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, error: RequestValidationError):
        return error_response(ApiError(422, "validation_error", "Некорректные параметры запроса.", {
            "fields": [list(item["loc"]) for item in error.errors()],
        }))

    @app.exception_handler(HTTPException)
    async def handle_http_error(_request: Request, error: HTTPException):
        return error_response(ApiError(error.status_code, "http_error", "HTTP-запрос не выполнен."))

    @app.exception_handler(OperationalError)
    @app.exception_handler(ProgrammingError)
    async def handle_database_error(_request: Request, _error: Exception):
        return error_response(ApiError(503, "database_unavailable", "Не удалось обратиться к базе данных."))

    @app.exception_handler(OSError)
    async def handle_storage_error(_request: Request, _error: OSError):
        return error_response(ApiError(503, "storage_unavailable", "Не удалось прочитать или записать файл."))

    @public.get("/health", response_model=Health, responses=errors(503))
    def health():
        with engine.connect() as connection:
            connection.execute(select(upload_sessions.c.id).limit(1))
        return {"status": "ok", "version": VERSION}

    @public.get("/capabilities", response_model=Capabilities)
    def capabilities():
        return {
            "schema_version": "1.0", "max_archive_bytes": settings.max_archive_bytes,
            "chunk_size_bytes": settings.chunk_size_bytes,
        }

    @intake.get("/uploads/access", response_model=Health)
    def upload_access():
        return health()

    @public.post("/devices/enroll", response_model=DeviceReceipt, responses=errors(403, 409, 422, 503))
    def register_device(payload: DeviceEnrollment):
        return {"device_id": enroll_device(engine, payload.invitation, payload.installation_key)}

    @intake.post("/uploads", response_model=UploadState, responses=errors(409, 413, 422))
    def start_upload(payload: UploadCreate, device: UploadOwner):
        return service.start_upload(payload.trip_id, payload.filename, payload.total_size, payload.sha256, device)

    @intake.get("/uploads/{upload_id}", response_model=UploadState, responses=errors(404, 422))
    def upload_status(upload_id: UUID, device: UploadOwner):
        return service.upload_status(upload_id, device)

    @intake.put(
        "/uploads/{upload_id}/chunks/{index}", response_model=UploadState,
        responses=errors(404, 409, 415, 422),
        openapi_extra={"requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }},
    )
    async def put_chunk(upload_id: UUID, index: int, request: Request, device: UploadOwner):
        return await receive_chunk(request, service, upload_id, index, device)

    @intake.post("/uploads/{upload_id}/complete", response_model=UploadComplete, responses=errors(404, 409, 422))
    def complete_upload(upload_id: UUID, device: UploadOwner):
        return service.complete_upload(upload_id, device)

    @protected.get("/dashboard", response_model=Dashboard, responses=errors(422))
    def dashboard(source: TripSource = "field"):
        return service.dashboard(source)

    @protected.get("/review-queue", response_model=ReviewQueue, responses=errors(422))
    def review_queue(
        source: TripSource = "field",
        class_filter: Annotated[ClassCode | None, Query(alias="class")] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    ):
        return service.review_queue(source, class_filter, limit, offset)

    @protected.get("/defects", response_model=DefectPage, responses=errors(422))
    def list_defects(
        source: TripSource = "field",
        class_filter: Annotated[ClassCode | None, Query(alias="class")] = None,
        status: Literal["auto_detected", "confirmed", "rejected", "needs_review", "fixed_after_review"] | None = None,
        date_from: Annotated[AwareDatetime | None, Query(alias="date_from")] = None,
        date_to: Annotated[AwareDatetime | None, Query(alias="date_to")] = None,
        bbox: Annotated[str | None, Query(max_length=160)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    ):
        return service.list_defects(
            source, class_filter, status, date_from, date_to, parse_bbox(bbox) if bbox is not None else None, limit, offset,
        )

    @protected.get("/defects/{defect_id}", response_model=DefectDetails, responses=errors(404, 422))
    def get_defect(defect_id: UUID):
        return service.get_defect(defect_id)

    @protected.get("/trips", response_model=list[TripSummary], responses=errors(422))
    def list_trips(
        status: JobStatus | None = None,
        date_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        date_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
        source: TripSource = "all",
    ):
        return service.list_trips(status, date_from, date_to, limit, offset, source)

    @protected.get("/trips/{trip_id}", response_model=TripDetails, responses=errors(404, 422))
    def get_trip(trip_id: UUID):
        return service.get_trip(trip_id)

    @protected.delete("/trips/{trip_id}", response_model=TripDeletion, status_code=202, responses=errors(404, 409, 422))
    def delete_trip(trip_id: UUID):
        return service.delete_trip(trip_id)

    @protected.get("/trips/{trip_id}/track", response_model=Track, responses=errors(404, 422))
    def get_track(trip_id: UUID):
        return service.get_track(trip_id)

    @protected.get("/trips/{trip_id}/observations", response_model=list[Observation], responses=errors(404, 422))
    def get_observations(trip_id: UUID, include_history: bool = False):
        return service.get_observations(trip_id, include_history)

    @protected.post("/trips/{trip_id}/reprocess", response_model=AnalysisRun, status_code=202, responses=errors(404, 409, 422))
    def reprocess(trip_id: UUID, payload: ReprocessRequest):
        return service.reprocess(trip_id, payload.request_id, payload.model_sha256.lower() if payload.model_sha256 else None)

    @protected.get("/trips/{trip_id}/runs", response_model=list[AnalysisRun], responses=errors(404, 422))
    def list_analysis_runs(
        trip_id: UUID, limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    ):
        return service.list_analysis_runs(trip_id, limit, offset)

    @protected.get(
        "/trips/{trip_id}/export", response_class=Response,
        responses=errors(404, 422) | {200: {"content": {
            "text/csv": {"schema": {"type": "string"}},
            "application/geo+json": {"schema": {"type": "object"}},
        }}},
    )
    def export_trip(trip_id: UUID, format: Literal["csv", "geojson"]):
        observations = service.get_observations(trip_id)
        columns = ("id", "defect_id", "class_code", "review_status", "best_pts_us", "confidence",
                   "lat", "lon", "gps_method", "gps_accuracy_m", "model_sha256")
        headers = {"Content-Disposition": f'attachment; filename="trip_{trip_id}.{format}"', "Cache-Control": "no-store"}
        if format == "csv":
            output = io.StringIO(newline="")
            writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(observations)
            return Response(output.getvalue(), media_type="text/csv", headers=headers)
        features = []
        for observation in observations:
            lat, lon = observation["lat"], observation["lon"]
            features.append({
                "type": "Feature", "id": str(observation["id"]),
                "geometry": {"type": "Point", "coordinates": [lon, lat]} if lat is not None and lon is not None else None,
                "properties": {key: str(value) if isinstance(value, UUID) else value
                               for key, value in observation.items() if key in columns},
            })
        return JSONResponse({"type": "FeatureCollection", "features": features}, media_type="application/geo+json", headers=headers)

    @protected.get("/observations/{observation_id}", response_model=ObservationDetails, responses=errors(404, 422))
    def get_observation(observation_id: UUID):
        return service.get_observation(observation_id)

    @protected.post("/observations/{observation_id}/review", response_model=ReviewEvent, responses=errors(404, 409, 422))
    def review_observation(observation_id: UUID, payload: ReviewRequest):
        comment = (payload.comment or "").strip() or None
        return service.review_observation(
            observation_id, payload.request_id, payload.action, payload.class_code, comment, payload.defect_id,
        )

    @protected.get(
        "/observations/{observation_id}/images/{kind}", response_class=FileResponse,
        responses=errors(404, 422) | {200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}},
    )
    def get_observation_image(observation_id: UUID, kind: Literal["original", "annotated"]):
        asset = service.get_observation_image(observation_id, kind)
        return FileResponse(asset, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    app.include_router(public)
    app.include_router(intake)
    if not settings.upload_only:
        app.include_router(protected)
    return app
