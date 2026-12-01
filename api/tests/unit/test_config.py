import pytest

from warden.config import Settings


@pytest.mark.parametrize(
    ("url", "sqlalchemy", "dbos"),
    [
        (
            "postgres://u:p@h/db",
            "postgresql+psycopg://u:p@h/db",
            "postgresql://u:p@h/db",
        ),
        (
            "postgresql://u:p@h/db?sslmode=require",
            "postgresql+psycopg://u:p@h/db?sslmode=require",
            "postgresql://u:p@h/db?sslmode=require",
        ),
    ],
)
def test_database_url_variants(url: str, sqlalchemy: str, dbos: str) -> None:
    s = Settings(database_url=url, _env_file=None)  # pyright: ignore[reportCallIssue]
    assert s.sqlalchemy_url == sqlalchemy
    assert s.dbos_database_url == dbos


def test_hello_sleep_default_is_two_minutes() -> None:
    assert Settings(_env_file=None).hello_sleep_seconds == 120.0  # pyright: ignore[reportCallIssue]
