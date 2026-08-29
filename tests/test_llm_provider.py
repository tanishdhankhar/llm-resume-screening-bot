import pytest

from app import main as main_module
from app.llm_client import LLMProviderError


class TestResolveLlmSettings:
    def test_defaults_to_config_json_values(self, monkeypatch):
        monkeypatch.delenv("LLM_PROVIDER", raising=False)
        monkeypatch.delenv("LLM_MODEL", raising=False)
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        provider, model, base_url = main_module.resolve_llm_settings()
        assert provider == "ollama"
        assert model == "llama3.2"
        assert base_url == "http://localhost:11434"

    def test_provider_override_without_model_uses_that_providers_default(self, monkeypatch):
        # Regression case: switching provider via env without also setting a
        # model must not silently reuse config.json's ollama model (llama3.2)
        # for a provider that doesn't have that model.
        monkeypatch.setenv("LLM_PROVIDER", "anthropic")
        monkeypatch.delenv("LLM_MODEL", raising=False)
        provider, model, _ = main_module.resolve_llm_settings()
        assert provider == "anthropic"
        assert model == "claude-opus-5"

    def test_explicit_model_env_var_wins(self, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "openai")
        monkeypatch.setenv("LLM_MODEL", "gpt-4o")
        provider, model, _ = main_module.resolve_llm_settings()
        assert provider == "openai"
        assert model == "gpt-4o"

    def test_base_url_env_override(self, monkeypatch):
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434")
        _, _, base_url = main_module.resolve_llm_settings()
        assert base_url == "http://ollama:11434"


class TestExtractJsonObject:
    def test_passes_through_clean_json(self):
        text = '{"a": 1}'
        assert main_module._extract_json_object(text) == '{"a": 1}'

    def test_strips_markdown_fences_and_surrounding_prose(self):
        text = 'Here is the result:\n```json\n{"a": 1, "b": [1, 2]}\n```\nLet me know if you need anything else.'
        assert main_module._extract_json_object(text) == '{"a": 1, "b": [1, 2]}'

    def test_returns_input_unchanged_when_no_braces_found(self):
        text = "not json at all"
        assert main_module._extract_json_object(text) == text


class TestCallLlmRobustRetryBehavior:
    async def test_non_retryable_error_stops_immediately(self, monkeypatch):
        calls = []

        async def fake_call_llm(provider, prompt, *, base_url=None, model=None):
            calls.append(1)
            raise LLMProviderError("bad api key", retryable=False)

        monkeypatch.setattr(main_module, "call_llm", fake_call_llm)
        monkeypatch.setattr(main_module.asyncio, "sleep", _no_sleep)

        result = await main_module.call_llm_robust("prompt", retries=5)
        assert result == {}
        assert len(calls) == 1  # did not burn through all 5 retries

    async def test_retryable_error_retries_up_to_the_limit(self, monkeypatch):
        calls = []

        async def fake_call_llm(provider, prompt, *, base_url=None, model=None):
            calls.append(1)
            raise LLMProviderError("rate limited", retryable=True)

        monkeypatch.setattr(main_module, "call_llm", fake_call_llm)
        monkeypatch.setattr(main_module.asyncio, "sleep", _no_sleep)

        result = await main_module.call_llm_robust("prompt", retries=3)
        assert result == {}
        assert len(calls) == 3

    async def test_succeeds_after_a_retryable_failure(self, monkeypatch):
        attempts = {"n": 0}

        async def fake_call_llm(provider, prompt, *, base_url=None, model=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise LLMProviderError("transient", retryable=True)
            return '{"skills_with_proficiency": []}'

        monkeypatch.setattr(main_module, "call_llm", fake_call_llm)
        monkeypatch.setattr(main_module.asyncio, "sleep", _no_sleep)

        result = await main_module.call_llm_robust("prompt", retries=5)
        assert result == {"skills_with_proficiency": []}
        assert attempts["n"] == 2


async def _no_sleep(*args, **kwargs):
    return None
