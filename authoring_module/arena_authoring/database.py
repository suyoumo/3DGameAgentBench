from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from arena_authoring.config import settings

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

        def _create_missing_indexes(sync_conn):
            # create_all does not add indexes to tables created by earlier versions.
            for table in Base.metadata.sorted_tables:
                for index in table.indexes:
                    index.create(sync_conn, checkfirst=True)

        await conn.run_sync(_create_missing_indexes)
