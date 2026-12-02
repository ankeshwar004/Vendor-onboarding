import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.settings import Settings


def connect_timeout_seconds(settings: Settings) -> int:
    """Bound per-attempt TCP/TLS connect time below the pool wait timeout when possible."""
    return max(1, min(15, int(settings.database_timeout_seconds)))


def connect_database(settings: Settings) -> psycopg.Connection:
    """Open a single synchronous connection for one-shot CLI tasks."""
    return psycopg.connect(
        conninfo=settings.database_url.get_secret_value(),
        row_factory=dict_row,
        connect_timeout=max(1, int(settings.database_timeout_seconds)),
    )


def create_pool(settings: Settings) -> ConnectionPool:
    """Return a closed pool. The caller owns opening and closing it."""
    timeout = settings.database_timeout_seconds
    return ConnectionPool(
        conninfo=settings.database_url.get_secret_value(),
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
        timeout=timeout,
        kwargs={"row_factory": dict_row, "connect_timeout": connect_timeout_seconds(settings)},
        open=False,
    )
