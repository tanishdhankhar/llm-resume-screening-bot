from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database.models import Base
import os

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./resume_screening.db")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False}, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def init_db():
    Base.metadata.create_all(bind=engine)
    print("✅ Database initialized!")

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
