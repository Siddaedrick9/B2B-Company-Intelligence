print("hello main")


# main.py
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
import json, os, asyncio
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import pathlib
RESULTS_PATH = pathlib.Path("results.json")

# --- Reuse all scraping logic (paste or import the Colab functions here) ---
# For brevity: assume scrape_company(), llm_enrich(), sanitize(),
# enrich_company() are imported from pipeline.py

from pipe1 import enrich_company   # <-- same logic as Colab

DB_FILE = "data/results.json"
os.makedirs("data", exist_ok=True)



def load_db() -> list[dict]:
    """Return the persisted result list – safe for first run."""
    if not RESULTS_PATH.is_file() or RESULTS_PATH.stat().st_size == 0:
        # Create an empty JSON array the first time we run
        RESULTS_PATH.write_text("[]", encoding="utf-8")
        return []
    try:
        return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # Corrupted file – reset to empty array (you could also rename it for debugging)
        print("⚠️  results.json is corrupted – resetting.")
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

@app.get("/")
async def root():
    return {"message": "Hello from B2B Company Intelligence API Service"}


# 2. Serve the index.html file at the root URL path
@app.get("/", response_class=HTMLResponse)
def read_root():
    index_path = os.path.join("static", "index.html")
    with open(index_path, "r", encoding="utf-8") as file:
        return file.read()

class EnrichRequest(BaseModel):
    url: str
    website_name: str = ""   # optional label from UI

@app.post("/enrich")
async def enrich(req: EnrichRequest):
    try:
        # Run blocking scrape in thread pool
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, enrich_company, req.url)

        # If user provided a display name, prefer it
        if req.website_name:
            result["website_name"] = req.website_name

        # Persist
        db = load_db()
        # Update if URL already exists
        existing = next((i for i, r in enumerate(db)
                         if r.get("_url") == req.url), None)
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
    # Strip internal _url field before sending to UI
    return [
        {k: v for k, v in r.items() if not k.startswith("_")}
        for r in db
    ]

# Serve frontend
app.mount("/", StaticFiles(directory="static", html=True), name="static")

