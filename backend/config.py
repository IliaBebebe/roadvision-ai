import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    device_token: str = field(repr=False)
    storage_dir: Path
    chunk_size_bytes: int = 4 * 1024**2
    max_archive_bytes: int = 2 * 1024**3
    upload_token: str | None = field(default=None, repr=False)
    upload_only: bool = False

    def __post_init__(self) -> None:
        if not self.device_token.strip():
            raise ValueError("ROADVISION_DEVICE_TOKEN must be set.")
        if self.upload_token is not None and (
            self.upload_token == self.device_token or any(not 33 <= ord(char) <= 126 for char in self.upload_token)
            or not self.upload_token
        ):
            raise ValueError("ROADVISION_UPLOAD_TOKEN must be a separate token without spaces.")
        if not 1 <= self.chunk_size_bytes <= min(self.max_archive_bytes, 8 * 1024**2):
            raise ValueError("Invalid upload limits.")
        if self.max_archive_bytes > self.chunk_size_bytes * 2048:
            raise ValueError("Maximum archive size exceeds 2048 chunks.")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ["ROADVISION_DATABASE_URL"],
            device_token=os.environ["ROADVISION_DEVICE_TOKEN"],
            storage_dir=Path(os.environ.get("ROADVISION_STORAGE_DIR", "storage")),
            chunk_size_bytes=int(os.environ.get("ROADVISION_CHUNK_SIZE_BYTES", 4 * 1024**2)),
            max_archive_bytes=int(os.environ.get("ROADVISION_MAX_ARCHIVE_BYTES", 2 * 1024**3)),
            upload_token=os.environ.get("ROADVISION_UPLOAD_TOKEN") or None,
            upload_only=os.environ.get("ROADVISION_UPLOAD_ONLY") == "1",
        )


def database_engine(database_url: str) -> Engine:
    return create_engine(
        database_url, pool_pre_ping=True, hide_parameters=True,
        connect_args={"options": "-c timezone=UTC"},
    )
