import os

from alembic import context

from backend.config import database_engine
from backend.tables import metadata


def include_name(name: str | None, type_: str, _parent_names: dict) -> bool:
    return type_ != "table" or name != "spatial_ref_sys"


def run_migrations() -> None:
    url = os.environ["ROADVISION_DATABASE_URL"]
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = database_engine(url)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata, include_name=include_name)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
