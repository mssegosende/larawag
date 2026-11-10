"""The single Postgres connection pool shared by every outbound adapter."""

from psycopg_pool import ConnectionPool

from app.config import settings

# open=False: nothing connects at import time; the FastAPI lifespan opens it.
pool = ConnectionPool(
    settings.database_url.get_secret_value(),
    min_size=1,
    max_size=10,
    open=False,
    kwargs={"connect_timeout": 3},
)
