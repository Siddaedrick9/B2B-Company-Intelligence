from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import json, os, asyncio
import pathlib

# 1. FIX: Vercel only allows file writing inside the server's /tmp directory
RESULTS_PATH = pathlib.Path("/tmp/results.json")

# Import the logic safely from your pipe1.py file
from pipe1 import enrich_company   

def load_db() -> list[dict]:
    """Return the persisted result list – safe for read-only Vercel instances."""
    if not RESULTS_PATH.is_file() or RESULTS_PATH.stat().st_size == 0:
        RESULTS_PATH.write_text("[]", encoding="utf-8")
        return []
    try:
        return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        RESULTS_PATH.write_text("[]", encoding="utf-8")
        return []

def save_db(db: list[dict]) -> None:
    RESULTS_PATH.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")

app = FastAPI(title="Company Intelligence API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 2. FIX: Unified API routes setup.
@app.get("/api/status")
async def root():
    return {"message": "Hello from B2B Company Intelligence API Service"}

class EnrichRequest(BaseModel):
    url: str
    website_name: str = ""

@app.post("/enrich")
async def enrich(req: EnrichRequest):
    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, enrich_company, req.url)

        if req.website_name:
            result["website_name"] = req.website_name

        db = load_db()
        existing = next((i for i, r in enumerate(db) if r.get("_url") == req.url), None)
        result["_url"] = req.url
        if existing is not None:
            db[existing] = result
        else:
            db.append(result)
        save_db(db)

        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/results")
def get_results():
    db = load_db()
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in db]

# 3. FIX: Safely mount the static folder to its own subdirectory route 
# instead of drowning out the base root path.
app.mount("/static", StaticFiles(directory="static"), name="static")

# 4. FIX: Use FastAPI's native file streaming framework to present index.html safely
from fastapi.responses import FileResponse
@app.get("/")
async def serve_frontend():
    index_file = os.path.join("static", "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"error": "index.html not found in static directory"}

    

