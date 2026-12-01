from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

DATABASE_URL = f"sqlite+aiosqlite:///{settings.data_dir / 'arena.db'}"

# Concurrent evaluation workers poll and update this SQLite database at once;
# WAL mode, a 30 s busy timeout, and a larger pool avoid 500 "database is locked" errors.
engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    connect_args={"timeout": 30},
    pool_size=30,
    max_overflow=30,
    pool_timeout=120,
)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _configure_sqlite_connection(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)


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
