from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

from app import config

Base = declarative_base()


def _create_sqlite_engine(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    eng = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(eng, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.close()

    return eng


engine = _create_sqlite_engine(config.DB_PATH)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def configure_database(data_dir: Path):
    """Rebind storage directories and SQLite engine (used by isolated pytest suites)."""
    global engine, SessionLocal
    base, files_dir, releases_dir = config.ensure_data_dirs(data_dir)
    config.DATA_DIR = base
    config.FILES_DIR = files_dir
    config.RELEASES_DIR = releases_dir
    config.DB_PATH = base / "openplc.db"

    engine.dispose()
    engine = _create_sqlite_engine(config.DB_PATH)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    return engine


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
