from hashlib import sha256

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.database.connection import connect_timeout_seconds
from src.settings import Settings


def create_postgres_checkpointer(settings: Settings) -> tuple[PostgresSaver, ConnectionPool]:
    """Create and initialize an encrypted synchronous PostgreSQL checkpointer."""
    configured = settings.checkpoint_encryption_key
    source = configured.get_secret_value() if configured else settings.app_hmac_secret.get_secret_value()
    key = sha256(source.encode("utf-8")).digest()
    serde = EncryptedSerializer.from_pycryptodome_aes(key=key)
    pool = ConnectionPool(
        conninfo=settings.database_url.get_secret_value(),
        min_size=1, max_size=settings.database_pool_max_size,
        timeout=settings.database_timeout_seconds,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "connect_timeout": connect_timeout_seconds(settings),
        },
        open=True,
    )
    saver = PostgresSaver(pool, serde=serde)
    saver.setup()
    return saver, pool
