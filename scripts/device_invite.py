import argparse
import os
from datetime import timedelta
from pathlib import Path

from backend.config import database_engine
from backend.devices import create_invite


def main() -> None:
    parser = argparse.ArgumentParser(description="Подготовить одноразовое приглашение для Android APK.")
    parser.add_argument("output", type=Path)
    parser.add_argument("--days", type=int, choices=range(1, 91), default=30)
    args = parser.parse_args()
    engine = database_engine(os.environ["ROADVISION_DATABASE_URL"])
    try:
        with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as stream:
            device_id, invite = create_invite(engine, timedelta(days=args.days))
            stream.write(invite + "\n")
        print(f"Создано приглашение {device_id}, срок активации {args.days} дн.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
