"""One place that picks the generation adapter from `model.runtime`."""

from __future__ import annotations

from agent_service.core.config import Settings


def make_model(settings: Settings, **kw):
    if settings.model.runtime == "kapitsa_macos":
        from agent_service.llm.kapitsa_model import KapitsaJsonModel

        return KapitsaJsonModel(settings, **kw)
    from agent_service.llm.ollama_model import OllamaJsonModel

    return OllamaJsonModel(settings, **kw)
