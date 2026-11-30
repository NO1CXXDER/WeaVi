import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from .storage import check_storage, data_directory, initialize_storage


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.data_dir = data_directory()
    initialize_storage(app.state.data_dir)
    yield


app = FastAPI(title="LogicMap", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, str]:
    try:
        check_storage(app.state.data_dir)
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(status_code=503, detail="Storage unavailable") from error
    return {"status": "ready"}
