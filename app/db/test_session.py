from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base


def get_test_session_local(database_url: str = "sqlite+pysqlite:///./test.db"):
    engine = create_engine(database_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)
