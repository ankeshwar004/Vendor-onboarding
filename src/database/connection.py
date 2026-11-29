from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.settings import Settings


def create_pool(settings: Settings) -> ConnectionPool:
    """Return a closed pool. The caller owns opening and closing it."""
    timeout = settings.database_timeout_seconds
    return ConnectionPool(
        conninfo=settings.database_url.get_secret_value(),
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
        timeout=timeout,
        kwargs={"row_factory": dict_row, "connect_timeout": max(1, int(timeout))},
        open=False,
    )
