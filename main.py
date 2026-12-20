import hmac
import logging
import os

from fastapi import FastAPI, Header, HTTPException

from mailmate import MailMate, acquire_run_lock, release_run_lock

app = FastAPI(
    title="Schizer Automation Services",
    description="MailMate automation platform",
)
logger = logging.getLogger("mailmate")


@app.get("/")
def home():
    return {
        "service": "Schizer Automation Services",
        "product": "MailMate",
        "status": "online",
    }


@app.get("/health")
def health():
    return {"status": "online"}


@app.post("/api/hourly/process")
def hourly_process(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    """Authenticated GitHub Actions trigger for one serialized MailMate run."""
    expected_key = os.environ.get("MAILMATE_API_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Hourly processing is not configured")

    if not x_api_key or not hmac.compare_digest(x_api_key, expected_key):
        raise HTTPException(status_code=401, detail="Invalid API key")

    if not acquire_run_lock():
        raise HTTPException(status_code=409, detail="MailMate processing is already running")
    try:
        try:
            result = MailMate().hourly_run()
        except Exception as exc:
            # Do not return provider errors or configuration values to callers.
            # RuntimeError messages raised by MailMate are deliberately limited
            # to safe diagnostics (missing setting names, schema checks, or
            # generic validation messages). Provider exceptions remain type-only.
            if isinstance(exc, RuntimeError):
                logger.error("MailMate processing failed (RuntimeError): %s", exc)
            else:
                logger.error("MailMate processing failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="MailMate processing failed; check service logs") from exc
        return {"status": "completed", **result}
    finally:
        release_run_lock()
