import json
from pathlib import Path

from backend.config import Settings
from backend.main import create_app


def contract() -> dict:
    settings = Settings("postgresql+psycopg://localhost/roadvision", "example", Path("storage"))
    return create_app(settings).openapi()


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "contracts" / "openapi.yaml"
    # JSON is a subset of YAML 1.2 and needs no YAML dependency to regenerate or verify.
    target.write_text(json.dumps(contract(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
