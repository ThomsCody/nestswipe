import logging
import re
import traceback

from ddtrace.trace import TraceFilter

SHARE_URL = re.compile(
    r"(/api/v1/public/listings/|/s/|%2fapi%2fv1%2fpublic%2flistings%2f|%2fs%2f)"
    r"[^/?#\s\"'<>%&]+",
    re.IGNORECASE,
)
SHARE_MANAGEMENT_PATH = re.compile(r"^/api/v1/favorites/\d+/share$")
PRIVACY_HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-robots-tag": "noindex, nofollow, noarchive",
}


def redact_share_urls(value: str) -> str:
    return SHARE_URL.sub(r"\1[redacted]", value)


class ShareTokenLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_share_urls(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_share_urls(
                "".join(traceback.format_exception(*record.exc_info))
            )
            record.exc_info = None
        for key, value in vars(record).items():
            if isinstance(value, str):
                setattr(record, key, redact_share_urls(value))
        return True


class ShareTokenTraceFilter(TraceFilter):
    def process_trace(self, trace):
        for span in trace:
            span.resource = redact_share_urls(span.resource)
            for key, value in span.get_tags().items():
                span.set_tag(key, redact_share_urls(value))
        return trace


class SharePrivacyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        protected = path.startswith(("/api/v1/public/listings/", "/s/")) or (
            SHARE_MANAGEMENT_PATH.fullmatch(path) is not None
        )
        if scope["type"] != "http" or not protected:
            await self.app(scope, receive, send)
            return

        async def send_private(message):
            if message["type"] == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.decode("latin-1").lower() not in PRIVACY_HEADERS
                ]
                headers.extend(
                    (name.encode("ascii"), value.encode("ascii"))
                    for name, value in PRIVACY_HEADERS.items()
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_private)
