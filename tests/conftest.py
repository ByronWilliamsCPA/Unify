"""Shared pytest setup."""

import pytest

from foundry_unify.utils.logging import setup_logging


@pytest.fixture(autouse=True)
def _known_logging() -> None:
    """Give every test the same logging, whatever an earlier one configured."""
    setup_logging(level="DEBUG", json_logs=False, include_timestamp=False)
