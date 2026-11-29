import hashlib
import hmac
import logging
from uuid import UUID

from pydantic import SecretStr


def mask_last_four(value: str) -> str:
    return "****" + (value[-4:] if len(value) > 4 else "")


def account_fingerprint(normalized_account: str, secret: SecretStr) -> str:
    return hmac.new(
        secret.get_secret_value().encode(), normalized_account.encode(), hashlib.sha256
    ).hexdigest()


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def log_run_event(logger: logging.Logger, event: str, run_id: UUID) -> None:
    """Log only a static event label and the run identifier."""
    logger.info("event=%s run_id=%s", event, run_id)
