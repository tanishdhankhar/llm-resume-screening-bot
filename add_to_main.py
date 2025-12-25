# Add after "from dotenv import load_dotenv"
from app.database.connection import init_db
from app.database_routes import router as db_router

# Add after "app = FastAPI(...)"
app.include_router(db_router)

# Add startup event
@app.on_event("startup")
async def startup_event():
    init_db()
    print("✅ Database ready!")

