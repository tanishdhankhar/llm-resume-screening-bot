import os
import sys
import tempfile
from pathlib import Path

# Make the "app" package importable regardless of where pytest is invoked from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# app/database/connection.py reads DATABASE_URL at import time — set this before
# any test module imports app.main, so tests never touch the real dev DB.
os.environ.setdefault(
    "DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/pytest_resume_screening.db"
)
