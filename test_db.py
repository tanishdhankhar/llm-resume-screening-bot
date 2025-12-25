from app.database.connection import SessionLocal
from app.database.crud import CandidateCRUD

db = SessionLocal()

# Create test candidate
candidate = CandidateCRUD.get_or_create(db, email="test@example.com", name="Test User")
print(f"✅ Created candidate: {candidate.name} (ID: {candidate.id})")

# List all candidates
candidates = CandidateCRUD.get_all(db)
print(f"✅ Total candidates: {len(candidates)}")

db.close()
