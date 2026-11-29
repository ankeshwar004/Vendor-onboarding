from src.database.connection import create_pool
from src.database.repository import VendorRepository
from src.settings import Settings


def main() -> None:
    settings = Settings()
    with create_pool(settings) as pool:
        pool.wait(timeout=settings.database_timeout_seconds)
        with pool.connection() as conn:
            VendorRepository(conn).initialize_schema()


if __name__ == "__main__":
    main()
