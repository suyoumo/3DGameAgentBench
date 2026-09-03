from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings


DATABASE_URL = f"sqlite+aiosqlite:///{settings.data_dir / 'annotator.db'}"
engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with async_session() as session:
        yield session


async def init_db() -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

        def create_missing_schema(sync_connection) -> None:
            inspector = inspect(sync_connection)
            if "annotation_packs" in inspector.get_table_names():
                columns = {column["name"] for column in inspector.get_columns("annotation_packs")}
                if "content_sha256" not in columns:
                    sync_connection.execute(
                        text("ALTER TABLE annotation_packs ADD COLUMN content_sha256 VARCHAR(64)")
                    )
            for table in Base.metadata.sorted_tables:
                for index in table.indexes:
                    index.create(sync_connection, checkfirst=True)

        await connection.run_sync(create_missing_schema)
