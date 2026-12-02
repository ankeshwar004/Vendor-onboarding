from src.database.connection import connect_database
from src.database.repository import VendorRepository
from src.settings import Settings


def main() -> None:
    settings = Settings()
    with connect_database(settings) as conn:
        VendorRepository(conn).initialize_schema()


if __name__ == "__main__":
    main()
