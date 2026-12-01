"""OpenAI-compatible model configuration and client construction.

No network: `_ReasoningChatOpenAI` can be captured or instantiated offline to
verify that `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` reach the
client cleanly.
"""

import pytest

import models

CLEARED = (
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "CAMPCAT_LLM_MODEL",
    "CAMPCAT_LLM_MEMORY_MODEL",
    "CAMPCAT_LLM_MAX_TOKENS",
    "CAMPCAT_LLM_MEMORY_MAX_TOKENS",
)


def _clear(monkeypatch):
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)


def _capture(monkeypatch):
    seen = {}

    def fake_openai(*, model, **kwargs):
        seen["model"] = model
        seen.update(kwargs)
        return "model"

    monkeypatch.setattr(models, "_ReasoningChatOpenAI", fake_openai)
    return seen


def test_defaults_build_openai_compatible_client(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    seen = _capture(monkeypatch)

    models.build_chat_model()

    assert seen["model"] == models.DEFAULT_MODEL
    assert seen["base_url"] == models.DEFAULT_BASE_URL
    assert seen["api_key"] == "sk-test"


def test_openai_env_vars_configure_base_url_and_model(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-custom")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("OPENAI_MODEL", "qwen4-max")
    seen = _capture(monkeypatch)

    models.build_chat_model()

    assert seen["model"] == "qwen4-max"
    assert seen["base_url"] == "https://example.invalid/v1"
    assert seen["api_key"] == "sk-custom"


def test_openai_prefix_is_stripped_if_given(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_MODEL", "openai:gpt-4.1")
    seen = _capture(monkeypatch)

    models.build_chat_model()

    assert seen["model"] == "gpt-4.1"


def test_a_missing_key_names_openai_api_key(monkeypatch):
    _clear(monkeypatch)

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        models.build_chat_model()


def test_client_is_built_with_reasoning_chat_openai(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_MODEL", "qwen4-max")

    model = models.build_chat_model()

    assert isinstance(model, models._ReasoningChatOpenAI)
    assert model.model_name == "qwen4-max"


def test_key_and_base_url_reach_the_real_client(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")

    model = models.build_chat_model()

    assert model.openai_api_base == "https://example.invalid/v1"
    assert model.openai_api_key.get_secret_value() == "sk-test"

