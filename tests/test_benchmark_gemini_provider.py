import os
import unittest
from unittest.mock import patch

from benchmark.providers.base import (
    ProviderFailure,
    ProviderMalformedResponseError,
    ProviderRequest,
)
from benchmark.providers.gemini import GeminiProvider


class FakeResponse:
    text = '{"findings":[]}'
    response_id = "request-1"
    model_version = "gemini-test"
    usage_metadata = None


class FakeModels:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse()
        self.error = error
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class FakeClient:
    def __init__(self, models):
        self.models = models


def request(model="gemini-test"):
    return ProviderRequest(
        execution_id=1,
        experiment_id=1,
        case_snapshot_id=1,
        provider_config_id=1,
        case_id="01",
        title="Title",
        body="Description",
        patch="patch",
        evidence="evidence",
        source_commit="source",
        base_commit="base",
        head_commit="head",
        model=model,
        settings={"temperature": 0},
        metadata={},
    )


class GeminiProviderTests(unittest.TestCase):
    def test_successful_response_and_exact_raw_text(self):
        models = FakeModels()
        provider = GeminiProvider(
            model="gemini-test",
            api_key="test-key",
            client_factory=lambda key: FakeClient(models),
        )
        response = provider.execute(request())
        self.assertEqual(response.raw_response, '{"findings":[]}')
        self.assertEqual(response.provider_request_id, "request-1")
        self.assertEqual(response.model, "gemini-test")
        self.assertEqual(response.response_format, "json")
        self.assertEqual(response.http_status, 200)
        self.assertEqual(models.calls[0]["model"], "gemini-test")
        self.assertIn("Case ID: 01", models.calls[0]["contents"])
        self.assertIn("Title: Title", models.calls[0]["contents"])
        self.assertIn("Description", models.calls[0]["contents"])
        self.assertIn("patch", models.calls[0]["contents"])
        self.assertIn("evidence", models.calls[0]["contents"])
        self.assertIn("source", models.calls[0]["contents"])

    def test_model_configuration_from_environment(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": "env-model"}, clear=True):
            provider = GeminiProvider(
                api_key="test-key",
                client_factory=lambda key: FakeClient(FakeModels()),
            )
            self.assertEqual(provider.model, "env-model")

    def test_missing_api_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("benchmark.providers.gemini._load_dotenv"):
                provider = GeminiProvider(
                    api_key="",
                    client_factory=lambda key: FakeClient(FakeModels()),
                )
                with self.assertRaises(ProviderFailure) as caught:
                    provider.execute(request())
                self.assertEqual(
                    caught.exception.error_code, "MISSING_API_KEY"
                )

    def test_authentication_error(self):
        error = RuntimeError("authentication failed")
        error.status_code = 401
        error.code = "UNAUTHENTICATED"
        provider = GeminiProvider(
            model="gemini-test",
            api_key="test-key",
            client_factory=lambda key: FakeClient(
                FakeModels(error=error)
            ),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "AUTHORIZATION")
        self.assertEqual(caught.exception.http_status, 401)

    def test_rate_limit_error(self):
        error = RuntimeError("rate limited")
        error.status_code = 429
        error.code = "RESOURCE_EXHAUSTED"
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(FakeModels(error=error)),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "RESOURCE_EXHAUSTED")
        self.assertEqual(caught.exception.http_status, 429)

    def test_quota_exhaustion_error(self):
        error = RuntimeError("quota exhausted")
        error.status_code = 429
        error.code = "INSUFFICIENT_QUOTA"
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(FakeModels(error=error)),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "INSUFFICIENT_QUOTA")
        self.assertEqual(caught.exception.http_status, 429)

    def test_invalid_request_error(self):
        error = RuntimeError("invalid request")
        error.status_code = 400
        error.code = "INVALID_ARGUMENT"
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(FakeModels(error=error)),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "INVALID_REQUEST")
        self.assertEqual(caught.exception.http_status, 400)

    def test_timeout_error(self):
        error = TimeoutError("timed out")
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(FakeModels(error=error)),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "TIMEOUT")
        self.assertEqual(caught.exception.http_status, 408)

    def test_server_error(self):
        error = RuntimeError("server failed")
        error.status_code = 503
        error.code = "UNAVAILABLE"
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(FakeModels(error=error)),
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(caught.exception.error_code, "SERVER_ERROR")
        self.assertEqual(caught.exception.http_status, 503)

    def test_malformed_response(self):
        response = FakeResponse()
        response.text = None
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: FakeClient(
                FakeModels(response=response)
            ),
        )
        with self.assertRaises(ProviderMalformedResponseError):
            provider.execute(request())

    def test_client_factory_initialization_failure(self):
        def fail_factory(key):
            raise RuntimeError("secret-key")

        provider = GeminiProvider(
            api_key="test-key",
            client_factory=fail_factory,
        )
        with self.assertRaises(ProviderFailure) as caught:
            provider.execute(request())
        self.assertEqual(
            caught.exception.error_code,
            "CLIENT_INITIALIZATION_FAILED",
        )
        self.assertEqual(caught.exception.http_status, 503)
        self.assertNotIn("secret-key", caught.exception.error_message)

    def test_sdk_client_initialization_failure(self):
        import google.genai

        provider = GeminiProvider(api_key="test-key")
        with patch("google.genai.Client", side_effect=RuntimeError("secret-key")):
            with self.assertRaises(ProviderFailure) as caught:
                provider.execute(request())
        self.assertEqual(
            caught.exception.error_code,
            "CLIENT_INITIALIZATION_FAILED",
        )
        self.assertEqual(caught.exception.http_status, 503)
        self.assertNotIn("secret-key", caught.exception.error_message)


if __name__ == "__main__":
    unittest.main()
