"""Тесты для extraction.py: обрезка текста статьи, MVP/Strict режимы."""

from __future__ import annotations

from pomogi.analysis.extraction import extract_from_article
from pomogi.config import Settings
from pomogi.llm.router import LLMRouter
from tests.conftest import NOW, FakeProvider, extraction_json, run


async def nosleep(_: float) -> None:
    return None


def test_extract_truncates_long_article():
    """Текст статьи длиннее max_article_chars обрезается."""
    long_text = "x" * 3000
    settings = Settings(max_article_chars=1500)
    prov = FakeProvider("gemini", [extraction_json()])
    router = LLMRouter([prov], now=lambda: NOW, sleep=nosleep)
    # We need to mock Settings.from_env to return our settings
    import pomogi.analysis.extraction as ext_module
    original_from_env = Settings.from_env
    try:
        Settings.from_env = classmethod(lambda cls, env=None: settings)
        result = run(extract_from_article(router, title="Test", text=long_text))
        assert result.title == "Earthquake in Turkey"
        # Check that the text sent to LLM was truncated
        user_prompt = prov.calls[0].user
        assert "Текст статьи:" in user_prompt
        # The text in the prompt should be truncated to 1500 chars
        article_part = user_prompt.split("Текст статьи:\n")[1].split("\n\n")[0]
        assert len(article_part) <= 1500 + 100  # some overhead for wrap_untrusted
    finally:
        Settings.from_env = original_from_env


def test_extract_does_not_truncate_short_article():
    """Текст статьи короче max_article_chars не обрезается."""
    short_text = "Short article text"
    settings = Settings(max_article_chars=1500)
    prov = FakeProvider("gemini", [extraction_json()])
    router = LLMRouter([prov], now=lambda: NOW, sleep=nosleep)
    import pomogi.analysis.extraction as ext_module
    original_from_env = Settings.from_env
    try:
        Settings.from_env = classmethod(lambda cls, env=None: settings)
        result = run(extract_from_article(router, title="Test", text=short_text))
        assert result.title == "Earthquake in Turkey"
        user_prompt = prov.calls[0].user
        assert "Short article text" in user_prompt
    finally:
        Settings.from_env = original_from_env


def test_extract_mvp_mode_uses_mvp_prompt():
    """Режим MVP использует правильный системный промпт."""
    text = "Article text"
    settings = Settings(news_filter_mode="mvp")
    prov = FakeProvider("gemini", [extraction_json()])
    router = LLMRouter([prov], now=lambda: NOW, sleep=nosleep)
    original_from_env = Settings.from_env
    try:
        Settings.from_env = classmethod(lambda cls, env=None: settings)
        run(extract_from_article(router, title="Test", text=text))
        system_prompt = prov.calls[0].system
        assert "MVP используй более широкий отбор" in system_prompt
    finally:
        Settings.from_env = original_from_env