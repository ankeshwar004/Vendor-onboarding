from src.database.connection import connect_database
from src.database.repository import VendorRepository
from src.settings import Settings


def main() -> None:
    settings = Settings()
    with connect_database(settings) as conn:
        VendorRepository(conn).apply_migrations()


if __name__ == "__main__":
    main()
