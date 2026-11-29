import logging

import pytest
from app.database import engine
from ddtrace.trace import Span
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


async def test_database_errors_hide_bound_share_tokens_in_exceptions_logs_and_spans(
    caplog,
):
    token = "private-share-token-" + "a" * 24
    with pytest.raises(SQLAlchemyError) as caught:
        async with engine.connect() as connection:
            await connection.execute(
                text(
                    "SELECT * FROM nonexistent_share_privacy_table WHERE token = :token"
                ),
                {"token": token},
            )

    error = caught.value
    with caplog.at_level(logging.ERROR):
        logging.getLogger("test.database_privacy").error(
            "Could not read shared listing",
            exc_info=(type(error), error, error.__traceback__),
        )
    span = Span("test.database_privacy")
    span.set_exc_info(type(error), error, error.__traceback__)

    assert "nonexistent_share_privacy_table" in str(error)
    assert "Could not read shared listing" in caplog.text
    assert "nonexistent_share_privacy_table" in span.get_tag("error.stack")
    assert token not in str(error)
    assert token not in caplog.text
    assert all(token not in value for value in span.get_tags().values())
