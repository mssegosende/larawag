import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool

from app.config import settings

logger = logging.getLogger("larawag")

pool = ConnectionPool(
    settings.database_url.get_secret_value(),
    min_size=1,
    max_size=5,
    open=False,
    kwargs={"connect_timeout": 3},
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # wait=False: the API starts even if the DB is down; /health reports it.
    pool.open(wait=False)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Larawag", lifespan=lifespan)


@app.get("/health")
def health() -> JSONResponse:
    try:
        with pool.connection(timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        # Log only the exception type server-side; never return details.
        logger.warning("health check failed: database unreachable (%s)", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "error", "db": "down"})
    return JSONResponse(status_code=200, content={"status": "ok", "db": "ok"})
