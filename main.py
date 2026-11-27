import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

import prognoze

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"

PLACE_RE = re.compile(r"^[a-z0-9-]{1,60}$")
ALLOWED_DURATIONS = {6, 12, 24, 48, 72}
MAX_PLACES = 8

app = FastAPI(title="Meteo Generator")


@app.get("/")
def home():
    if INDEX_FILE.exists():
        return FileResponse(INDEX_FILE)
    return {"status": "Serveris veikia"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/prognoze")
def api_prognoze(
    places: str = Query(..., description="Vietovių kodai, atskirti kableliais"),
    date: str = Query(..., description="Pradžios data UTC, YYYY-MM-DD"),
    hour: int = Query(..., ge=0, le=23, description="Pradžios valanda UTC"),
    hours: int = Query(24, description="Trukmė valandomis"),
    rain: bool = Query(True, description="Lietaus pataisa"),
):
    codes = []
    for code in places.split(","):
        code = code.strip().lower()
        if code and code not in codes:
            codes.append(code)

    if not codes:
        raise HTTPException(400, "Nepasirinkta nė viena vietovė.")
    if len(codes) > MAX_PLACES:
        raise HTTPException(400, f"Daugiausia {MAX_PLACES} vietovių.")
    if not all(PLACE_RE.match(code) for code in codes):
        raise HTTPException(400, "Neleistinas vietovės kodas.")
    if hours not in ALLOWED_DURATIONS:
        raise HTTPException(400, "Neleistina trukmė.")

    try:
        start_utc = datetime.strptime(date, "%Y-%m-%d").replace(
            hour=hour, tzinfo=timezone.utc
        )
    except ValueError:
        raise HTTPException(400, "Neteisinga data.")

    text, warnings = prognoze.generate_message(codes, start_utc, hours, rain)

    if not text:
        detail = " ".join(warnings) or "Nepavyko sugeneruoti prognozės."
        raise HTTPException(502, detail)

    return {"text": text, "warnings": warnings}
