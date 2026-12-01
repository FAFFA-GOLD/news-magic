"""Default Gemini model and summarization thinking config."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from ai_news.config import DEFAULT_GEMINI_MODEL, Settings
from ai_news.gemini_models import (
    GeminiRuntime,
    pick_best_generate_content_model,
    prepare_gemini,
)
from ai_news.llm import _gemini_generation_config


def _catalog() -> list[dict]:
    def model(name: str) -> dict:
        return {
            "name": f"models/{name}",
            "supportedGenerationMethods": ["generateContent"],
        }

    return [
        model("gemini-3.8-flash"),
        model("gemini-3.1-flash-lite"),
        model("gemini-2.5-flash"),
    ]


class TestDefaultGeminiModel(unittest.TestCase):
    def _prepare(self, gemini_model: str) -> GeminiRuntime:
        keys = ("GEMINI_API_KEY", "GEMINI_MODEL")
        old = {key: os.environ.get(key) for key in keys}
        os.environ["GEMINI_API_KEY"] = "test-key"
        os.environ["GEMINI_MODEL"] = gemini_model
        try:
            with patch(
                "ai_news.gemini_models.fetch_model_catalog", return_value=_catalog()
            ):
                return prepare_gemini(Settings.from_env())
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_blank_env_uses_flash_lite_not_newest_flash(self) -> None:
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-3.1-flash-lite")
        self.assertEqual(
            pick_best_generate_content_model(_catalog()),
            "gemini-3.8-flash",
        )
        runtime = self._prepare("")
        self.assertEqual(runtime.resolved_model, "gemini-3.1-flash-lite")
        self.assertFalse(runtime.model_from_env)

    def test_explicit_model_overrides_default(self) -> None:
        runtime = self._prepare("gemini-2.5-flash")
        self.assertEqual(runtime.resolved_model, "gemini-2.5-flash")
        self.assertTrue(runtime.model_from_env)


class TestSummarizationThinking(unittest.TestCase):
    def _config(self, model: str) -> dict:
        return _gemini_generation_config(Settings.from_env(dry_run=True), model)

    def test_flash_lite_uses_minimal_and_not_thinking_budget(self) -> None:
        cfg = self._config("gemini-3.1-flash-lite")
        self.assertEqual(cfg["thinkingConfig"], {"thinkingLevel": "minimal"})
        self.assertNotIn("thinkingBudget", cfg["thinkingConfig"])
        self.assertEqual(cfg["responseMimeType"], "application/json")
        self.assertEqual(
            cfg["responseSchema"]["required"],
            ["summary_ja", "importance", "category", "tags"],
        )

    def test_later_flash_without_minimal_uses_low(self) -> None:
        cfg = self._config("gemini-3.8-flash")
        self.assertEqual(cfg["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertNotIn("thinkingBudget", cfg["thinkingConfig"])

    def test_other_flash_lite_also_uses_minimal(self) -> None:
        cfg = self._config("gemini-3.5-flash-lite")
        self.assertEqual(cfg["thinkingConfig"], {"thinkingLevel": "minimal"})

    def test_gemini_25_flash_omits_thinking_config(self) -> None:
        cfg = self._config("gemini-2.5-flash")
        self.assertNotIn("thinkingConfig", cfg)

    def test_legacy_thinking_model_keeps_small_budget(self) -> None:
        cfg = self._config("gemini-2.0-flash-thinking-exp")
        self.assertEqual(cfg["thinkingConfig"], {"thinkingBudget": 512})


if __name__ == "__main__":
    unittest.main()
