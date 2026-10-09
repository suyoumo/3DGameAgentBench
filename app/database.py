from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

DATABASE_URL = f"sqlite+aiosqlite:///{settings.data_dir / 'arena.db'}"

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with async_session() as session:
        yield session


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        # Additive migration for existing local databases; old clients may still insert tasks.
        columns = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("eval_tasks")})
        if "record_video" not in columns:
            await conn.execute(text("ALTER TABLE eval_tasks ADD COLUMN record_video BOOLEAN NOT NULL DEFAULT 1"))
        if "progress_harness" not in columns:
            await conn.execute(text("ALTER TABLE eval_tasks ADD COLUMN progress_harness VARCHAR(100)"))
        if "rubric_specification_json" not in columns:
            await conn.execute(text("ALTER TABLE eval_tasks ADD COLUMN rubric_specification_json JSON"))

        def _create_missing_indexes(sync_conn):
            # create_all does not add indexes to tables created by earlier versions.
            for table in Base.metadata.sorted_tables:
                for index in table.indexes:
                    index.create(sync_conn, checkfirst=True)

        await conn.run_sync(_create_missing_indexes)
