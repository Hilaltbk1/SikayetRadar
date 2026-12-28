import os
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlmodel import SQLModel
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent / ".env")


DATABASE_URL = os.getenv("DATABASE_URL")

engine = create_async_engine(DATABASE_URL, echo=True)

async_session = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, future=True
)


async def init_db():
    try:
        from models import User, Post  # tablolarin kayitli olmasi icin

        async with engine.begin() as conn:
            def _create(sync_conn):
                User.metadata.create_all(sync_conn, checkfirst=True)
                SQLModel.metadata.create_all(sync_conn, checkfirst=True)

            await conn.run_sync(_create)
        print("Veritabani baglantisi basariyla kuruldu.")
    except Exception as e:
        print(f"Veritabani baglanti hatasi: {e}")
        raise


async def close_db():
    await engine.dispose()
    print("Veritabani baglantisi kapatildi.")
