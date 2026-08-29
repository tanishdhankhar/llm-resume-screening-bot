"""Per-provider LLM callers.

Each call_* function returns raw response text or raises LLMProviderError.
Provider SDKs (anthropic, openai) are imported lazily so a deployment that
only ever uses Ollama doesn't need them installed, and their exceptions are
translated into LLMProviderError.retryable so the caller's retry loop can
stop immediately on a bad API key or invalid model instead of burning
through every retry on an error that will never succeed.
"""
import os

import httpx

PROVIDERS = {"ollama", "anthropic", "openai"}

DEFAULT_MODELS = {
    "ollama": "llama3.2",
    "anthropic": "claude-opus-5",
    "openai": "gpt-4o-mini",
}


class LLMProviderError(Exception):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


async def call_ollama(prompt: str, base_url: str, model: str) -> str:
    timeout = float(os.getenv("OLLAMA_TIMEOUT", "300"))
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False, "format": "json", "temperature": 0},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise LLMProviderError(
                f"Ollama returned HTTP {e.response.status_code}: {e}",
                retryable=e.response.status_code >= 500,
            ) from e
        except httpx.HTTPError as e:
            raise LLMProviderError(f"Ollama request failed: {e}", retryable=True) from e
        return response.json().get("response", "")


_anthropic_client = None


def _get_anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        import anthropic
        _anthropic_client = anthropic.AsyncAnthropic()  # reads ANTHROPIC_API_KEY from env
    return _anthropic_client


async def call_anthropic(prompt: str, model: str) -> str:
    import anthropic

    client = _get_anthropic_client()
    try:
        response = await client.messages.create(
            model=model,
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError as e:
        raise LLMProviderError(f"Anthropic authentication failed — check ANTHROPIC_API_KEY: {e}", retryable=False) from e
    except anthropic.NotFoundError as e:
        raise LLMProviderError(f"Anthropic model '{model}' not found: {e}", retryable=False) from e
    except anthropic.BadRequestError as e:
        raise LLMProviderError(f"Anthropic rejected the request: {e}", retryable=False) from e
    except anthropic.RateLimitError as e:
        raise LLMProviderError(f"Anthropic rate limited: {e}", retryable=True) from e
    except anthropic.APIStatusError as e:
        raise LLMProviderError(f"Anthropic API error ({e.status_code}): {e}", retryable=e.status_code >= 500) from e
    except anthropic.APIConnectionError as e:
        raise LLMProviderError(f"Anthropic connection error: {e}", retryable=True) from e

    if response.stop_reason == "refusal":
        raise LLMProviderError("Anthropic refused the request (safety)", retryable=False)

    return "".join(block.text for block in response.content if block.type == "text")


_openai_client = None


def _get_openai_client():
    global _openai_client
    if _openai_client is None:
        import openai
        _openai_client = openai.AsyncOpenAI()  # reads OPENAI_API_KEY from env
    return _openai_client


async def call_openai(prompt: str, model: str) -> str:
    import openai

    client = _get_openai_client()
    try:
        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0,
        )
    except openai.AuthenticationError as e:
        raise LLMProviderError(f"OpenAI authentication failed — check OPENAI_API_KEY: {e}", retryable=False) from e
    except openai.NotFoundError as e:
        raise LLMProviderError(f"OpenAI model '{model}' not found: {e}", retryable=False) from e
    except openai.BadRequestError as e:
        raise LLMProviderError(f"OpenAI rejected the request: {e}", retryable=False) from e
    except openai.RateLimitError as e:
        raise LLMProviderError(f"OpenAI rate limited: {e}", retryable=True) from e
    except openai.APIStatusError as e:
        raise LLMProviderError(f"OpenAI API error ({e.status_code}): {e}", retryable=e.status_code >= 500) from e
    except openai.APIConnectionError as e:
        raise LLMProviderError(f"OpenAI connection error: {e}", retryable=True) from e

    return response.choices[0].message.content or ""


async def call_llm(provider: str, prompt: str, *, base_url: str = None, model: str = None) -> str:
    if provider == "ollama":
        return await call_ollama(prompt, base_url, model)
    elif provider == "anthropic":
        return await call_anthropic(prompt, model)
    elif provider == "openai":
        return await call_openai(prompt, model)
    raise LLMProviderError(
        f"Unknown llm.provider '{provider}' — expected one of: {', '.join(sorted(PROVIDERS))}",
        retryable=False,
    )
