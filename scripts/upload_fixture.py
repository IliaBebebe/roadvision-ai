import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

import httpx2


def upload_fixture(path: Path, base_url: str, token: str) -> dict:
    trip_id = UUID(path.stem.removeprefix("trip_"))
    with path.open("rb") as source, httpx2.Client(
        base_url=base_url, headers={"Authorization": f"Bearer {token}"},
        timeout=60, trust_env=False,
    ) as client:
        descriptor = {
            "trip_id": str(trip_id), "filename": path.name, "total_size": path.stat().st_size,
            "sha256": hashlib.file_digest(source, "sha256").hexdigest(), "schema_version": "1.0",
        }
        response = client.post("/api/v1/uploads", json=descriptor)
        response.raise_for_status()
        state = response.json()
        chunk_size = state["chunk_size_bytes"]
        upload_url = f"/api/v1/uploads/{state['upload_id']}"
        for index in state["missing_chunk_indices"]:
            source.seek(index * chunk_size)
            response = client.put(
                f"{upload_url}/chunks/{index}",
                content=source.read(chunk_size), headers={"Content-Type": "application/octet-stream"},
            )
            response.raise_for_status()
        response = client.post(f"{upload_url}/complete")
        response.raise_for_status()
        return response.json()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Отправить тестовый ZIP в RoadVision AI.")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    try:
        result = upload_fixture(args.archive, args.url, os.environ["ROADVISION_DEVICE_TOKEN"])
    except httpx2.HTTPError as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False))
