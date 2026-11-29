import logging

import pytest
from app.services.share_privacy import ShareTokenLogFilter, ShareTokenTraceFilter
from ddtrace.trace import Span


def test_share_tokens_are_redacted_from_formatted_access_and_error_logs():
    token = "a" * 43
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "GET", f"/api/v1/public/listings/{token}/photos/12", "1.1", 200),
        None,
    )
    assert ShareTokenLogFilter().filter(record)
    assert token not in record.getMessage()
    assert "/api/v1/public/listings/[redacted]/photos/12" in record.getMessage()


def test_share_tokens_are_redacted_from_apm_urls_errors_and_resources():
    token = "b" * 43
    span = Span("test.share", resource=f"GET /s/{token}")
    span.set_tag("http.url", f"https://example.com/api/v1/public/listings/{token}")
    span.set_tag("error.stack", f"Failed to GET https://example.com/s/{token}")
    assert ShareTokenTraceFilter().process_trace([span]) == [span]
    assert token not in span.resource
    assert all(token not in value for value in span.get_tags().values())


@pytest.mark.parametrize("prefix", ["%2Fs%2F", "%2fs%2f"])
def test_sign_in_return_urls_redact_share_tokens_in_logs_and_traces(prefix):
    token = "c" * 43
    url = f"/api/v1/auth/google/login?state={prefix}{token}&other=value"
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, url, (), None)
    assert ShareTokenLogFilter().filter(record)
    assert token not in record.getMessage()
    assert "&other=value" in record.getMessage()
    span = Span("test.share.login", resource=url)
    span.set_tag("http.url", "https://example.com" + url)
    ShareTokenTraceFilter().process_trace([span])
    assert token not in span.resource
    assert all(token not in value for value in span.get_tags().values())


async def test_public_errors_have_privacy_headers(client):
    response = await client.get("/api/v1/public/listings/missing")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in response.headers["x-robots-tag"]


async def test_private_share_management_errors_cannot_be_cached(client):
    response = await client.get("/api/v1/favorites/999/share")
    assert response.status_code in (401, 403)
    assert response.headers["cache-control"] == "no-store"
