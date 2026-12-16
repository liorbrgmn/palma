import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

logging.basicConfig(level=logging.INFO)

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from typing import Optional
from pydantic import BaseModel

from web.database import (
    init_db, get_saved_numbers, add_saved_number,
    delete_saved_number, log_run, count_today,
)
from web.bot_runner import run_bot
import config

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/numbers")
async def list_numbers():
    return await get_saved_numbers(config.OWNER_ID)


class SaveNumberRequest(BaseModel):
    name: str
    car_number: str


@app.post("/api/numbers", status_code=201)
async def save_number(body: SaveNumberRequest):
    new_id = await add_saved_number(config.OWNER_ID, body.name, body.car_number.strip())
    return {"id": new_id, "name": body.name, "car_number": body.car_number.strip()}


@app.delete("/api/numbers/{number_id}")
async def remove_number(number_id: int):
    deleted = await delete_saved_number(config.OWNER_ID, number_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Not found")
    return {"ok": True}


class RunRequest(BaseModel):
    car_number: str
    name: Optional[str] = None


@app.post("/api/run")
async def run(body: RunRequest):
    car_number = body.car_number.strip()
    if not car_number.isdigit() or not (6 <= len(car_number) <= 8):
        raise HTTPException(status_code=400, detail="מספר הרכב חייב להכיל 6-8 ספרות")
    try:
        response = await run_bot(car_number)
    except (TimeoutError, asyncio.TimeoutError) as e:
        raise HTTPException(status_code=504, detail=f"הבוט לא ענה בזמן: {e}")
    except ValueError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    await log_run(config.OWNER_ID, car_number, body.name, response)
    return {"response": response}


@app.get("/api/stats/today")
async def stats_today():
    return {"count": await count_today(config.OWNER_ID)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("web.app:app", host="0.0.0.0", port=8000, reload=False)
