"""Keep entry-point logging configuration from affecting other tests."""

import logging

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--postgres", action="store_true", help="Run live PostgreSQL integration tests"
    )


@pytest.fixture(autouse=True)
def restore_logging():
    loggers = [logging.getLogger(name) for name in ("", "httpx", "httpcore", "sqlglot")]
    states = [(logger, logger.level, logger.handlers[:]) for logger in loggers]
    yield
    for logger, level, handlers in states:
        logger.setLevel(level)
        logger.handlers[:] = handlers
