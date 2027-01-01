import unittest

from benchmark.providers.base import (
    Provider,
    ProviderFailure,
    ProviderMalformedResponseError,
    ProviderRequest,
    ProviderResponse,
)
from benchmark.providers.fake import FakeProvider
from benchmark.providers.gemini import GeminiProvider
from benchmark.providers.registry import (
    DuplicateProviderError,
    ProviderRegistry,
    UnknownProviderError,
)


class ProviderInterfaceTests(unittest.TestCase):
    def test_fake_provider_complies_with_interface(self):
        self.assertTrue(issubclass(FakeProvider, Provider))
        provider = FakeProvider()
        self.assertEqual(provider.name, "fake")
        self.assertEqual(provider.model, "fake-model")

    def test_fake_provider_success(self):
        provider = FakeProvider()
        request = ProviderRequest(
            1, 1, 1, 1, "01", "title", "body", "patch", None,
            None, None, None, "fake-model", {}, {}
        )
        response = provider.execute(request)
        self.assertIsInstance(response, ProviderResponse)
        self.assertEqual(response.raw_response, '{"findings":[]}')
        self.assertEqual(response.model, "fake-model")

    def test_deterministic_predefined_response(self):
        provider = FakeProvider(
            predefined_responses={
                "success": {
                    "raw_response": '{"findings":[{"id":"fixed"}]}',
                    "provider_request_id": "request-1",
                    "model": "fake-model",
                    "response_format": "json",
                    "http_status": 200,
                    "duration_ms": 25,
                    "metadata": {"scenario": "fixed"},
                }
            }
        )
        request = ProviderRequest(
            1, 1, 1, 1, "01", "title", "body", "patch", None,
            None, None, None, "fake-model", {}, {}
        )
        response = provider.execute(request)
        self.assertEqual(response.raw_response, '{"findings":[{"id":"fixed"}]}')
        self.assertEqual(response.provider_request_id, "request-1")
        self.assertEqual(response.duration_ms, 25)

    def test_registry_duplicate_and_unknown(self):
        registry = ProviderRegistry()
        registry.register(FakeProvider())
        with self.assertRaises(DuplicateProviderError):
            registry.register(FakeProvider())
        with self.assertRaises(UnknownProviderError):
            registry.get("missing")
        self.assertEqual(registry.list(), ["fake"])

    def test_gemini_provider_registration(self):
        registry = ProviderRegistry()
        provider = GeminiProvider(
            api_key="test-key",
            client_factory=lambda key: object(),
        )
        registry.register(provider)
        self.assertIs(registry.get("gemini"), provider)
        self.assertEqual(registry.list(), ["gemini"])

    def test_all_fake_failure_categories(self):
        outcomes = {
            "temporary": ("TEMPORARY_FAILURE", 503),
            "rate_limit": ("429", 429),
            "quota_exhausted": ("INSUFFICIENT_QUOTA", 402),
            "authorization": ("UNAUTHORIZED", 401),
            "invalid_request": ("INVALID_REQUEST", 400),
            "timeout": ("TIMEOUT", 408),
        }
        request = ProviderRequest(
            1, 1, 1, 1, "01", "title", "body", "patch", None,
            None, None, None, "fake-model", {}, {}
        )
        for outcome, (code, status) in outcomes.items():
            provider = FakeProvider(outcome=outcome)
            with self.assertRaises(ProviderFailure) as caught:
                provider.execute(request)
            self.assertEqual(caught.exception.error_code, code)
            self.assertEqual(caught.exception.http_status, status)

    def test_malformed_provider_response(self):
        provider = FakeProvider(outcome="malformed")
        request = ProviderRequest(
            1, 1, 1, 1, "01", "title", "body", "patch", None,
            None, None, None, "fake-model", {}, {}
        )
        with self.assertRaises(ProviderMalformedResponseError):
            provider.execute(request)


if __name__ == "__main__":
    unittest.main()
