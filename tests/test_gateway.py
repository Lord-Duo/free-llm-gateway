import json
import unittest
from unittest import mock

from free_llm_gateway import (
    Provider,
    ProviderError,
    call_provider,
    chat_completion,
    load_providers,
)


class FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class LoadProvidersTest(unittest.TestCase):
    def test_builtin_enabled_by_env_key(self):
        providers = load_providers({"GROQ_API_KEY": "gsk-test"})
        self.assertEqual([p.name for p in providers], ["groq"])
        self.assertEqual(providers[0].model, "llama-3.3-70b-versatile")

    def test_model_override(self):
        providers = load_providers(
            {"GROQ_API_KEY": "k", "GROQ_API_KEY_MODEL": "llama-3.1-8b-instant"}
        )
        self.assertEqual(providers[0].model, "llama-3.1-8b-instant")

    def test_custom_providers_come_first(self):
        env = {
            "MEGASEEK_API_KEY": "k",
            "FREE_LLM_PROVIDERS": json.dumps(
                [{"name": "mine", "base_url": "https://example.com/v1"}]
            ),
        }
        self.assertEqual([p.name for p in load_providers(env)], ["mine", "megaseek"])

    def test_no_keys_no_providers(self):
        self.assertEqual(load_providers({}), [])


class ChatCompletionTest(unittest.TestCase):
    def setUp(self):
        self.a = Provider("a", "https://a.example/v1", api_key="ka", model="ma")
        self.b = Provider("b", "https://b.example/v1", api_key="kb", model="mb")
        self.payload = {"model": "whatever", "messages": [{"role": "user", "content": "hi"}]}

    def test_falls_back_on_rate_limit(self):
        def fake_call(provider, payload, timeout=60.0):
            if provider.name == "a":
                raise ProviderError("a", 429, "rate limited")
            return {"choices": [{"message": {"content": "hello"}}]}

        with mock.patch("free_llm_gateway.call_provider", side_effect=fake_call):
            result, name = chat_completion([self.a, self.b], self.payload)
        self.assertEqual(name, "b")
        self.assertEqual(result["choices"][0]["message"]["content"], "hello")

    def test_bad_request_does_not_fall_back(self):
        def fake_call(provider, payload, timeout=60.0):
            raise ProviderError(provider.name, 400, "bad request")

        with mock.patch("free_llm_gateway.call_provider", side_effect=fake_call):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([self.a, self.b], self.payload)
        self.assertEqual(ctx.exception.provider, "a")

    def test_all_providers_down_raises_last_error(self):
        def fake_call(provider, payload, timeout=60.0):
            raise ProviderError(provider.name, 503, "down")

        with mock.patch("free_llm_gateway.call_provider", side_effect=fake_call):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([self.a, self.b], self.payload)
        self.assertEqual(ctx.exception.provider, "b")


class CallProviderTest(unittest.TestCase):
    def test_model_override_and_auth_header(self):
        captured = {}

        def fake_urlopen(request, timeout=60.0):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse({"choices": []})

        provider = Provider("x", "https://x.example/v1/", api_key="secret", model="mx")
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            call_provider(provider, {"model": "other", "messages": [], "stream": True})
        self.assertEqual(captured["url"], "https://x.example/v1/chat/completions")
        self.assertEqual(captured["body"]["model"], "mx")
        self.assertNotIn("stream", captured["body"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer secret")


if __name__ == "__main__":
    unittest.main()


class StreamTest(unittest.TestCase):
    def test_stream_falls_back_before_first_byte(self):
        from free_llm_gateway import chat_completion_stream

        a = Provider("a", "https://a.example/v1")
        b = Provider("b", "https://b.example/v1")

        def fake_open(provider, payload, timeout=60.0):
            if provider.name == "a":
                raise ProviderError("a", 429, "rate limited")
            return object()

        with mock.patch("free_llm_gateway.open_provider_stream", side_effect=fake_open):
            _resp, name = chat_completion_stream([a, b], {"messages": []})
        self.assertEqual(name, "b")
