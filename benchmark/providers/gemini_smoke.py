"""Optional live Gemini smoke test. Run only after configuring .env."""

import os
from pathlib import Path

from .base import ProviderRequest
from .gemini import GeminiProvider


def _sanitize(message, api_key):
    if api_key:
        message = message.replace(api_key, "[REDACTED]")
    return message


def main():
    from dotenv import load_dotenv
    dotenv_path = Path(__file__).resolve().parents[2] / ".env"
    load_dotenv(dotenv_path=dotenv_path)
    model = os.environ.get("GEMINI_MODEL") or "gemini-2.0-flash"
    api_key = os.environ.get("GEMINI_API_KEY")
    print(f"Selected Gemini model: {model}")
    if not api_key:
        print("Smoke test unavailable: GEMINI_API_KEY is not configured.")
        return 2
    provider = GeminiProvider(model=model, api_key=api_key)
    request = ProviderRequest(
        execution_id=0,
        experiment_id=0,
        case_snapshot_id=0,
        provider_config_id=0,
        case_id="smoke",
        title="Smoke test",
        body="Return a JSON object with an empty findings array.",
        patch="",
        evidence=None,
        source_commit=None,
        base_commit=None,
        head_commit=None,
        model=model,
        settings={},
        metadata={},
    )
    try:
        response = provider.execute(request)
    except Exception as error:
        code = getattr(error, "error_code", "UNKNOWN")
        status = getattr(error, "http_status", None)
        message = _sanitize(str(error), api_key)
        print(
            "Smoke test failed:"
            f" code={code} status={status} message={message}"
        )
        return 1
    print(
        "Smoke test succeeded:"
        f" model={response.model} format={response.response_format}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
