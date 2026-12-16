"""LLM-провайдер интерфейс + factory.

Поддержка: Gemini (Google AI Studio), OpenRouter (десятки free-моделей),
DeepSeek (прямой API, платный — V3.2 + R1), OmniRoute и LiteLLM (внутренние шлюзы).
"""
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.services.llm.types import ProjectSummary


class ConfigurationError(Exception):
    """Провайдер не сконфигурирован (нет ключа)."""


@runtime_checkable
class LLMProvider(Protocol):
    name: str
    model: str

    async def summarize_project(self, prompt: str, *, expect_json: bool = True) -> tuple[ProjectSummary, dict]:
        """Возвращает (parsed, meta) где meta содержит input_tokens / output_tokens / model."""
        ...

    async def structured_json(self, prompt: str, schema: dict) -> tuple[dict, dict]:
        ...

    async def cluster_candidates(self, prompt: str) -> tuple[dict, dict]:
        """Cluster-фаза тематического отчёта. Возвращает (data_dict, meta)."""
        ...

    async def synthesize_executive_summary(self, prompt: str) -> tuple[dict, dict]:
        """Executive dashboard reduce-phase. Возвращает (data_dict, meta)."""
        ...

    async def healthcheck(self) -> bool:
        """Проверка соединения и ключа."""
        ...


def _get_app_setting(db: Session, key: str) -> str | None:
    """Минимальный helper — без зависимости от endpoints/settings.py."""
    from app.models.app_setting import AppSetting
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    return row.value if row else None


def is_ai_enabled(db: Session) -> bool:
    """Глобальный «рубильник» ИИ. По умолчанию выключен (нет ключа → False)."""
    return (_get_app_setting(db, "ai_enabled") or "").strip().lower() == "true"


def get_llm_provider(db: Session) -> LLMProvider:
    """Factory по AppSetting.llm_provider (default 'gemini')."""
    provider_name = (_get_app_setting(db, "llm_provider") or "gemini").lower()
    if provider_name == "gemini":
        from app.services.llm.gemini import GeminiProvider
        api_key = _get_app_setting(db, "llm_gemini_api_key")
        if not api_key:
            raise ConfigurationError("Gemini API key not configured")
        model = _get_app_setting(db, "llm_gemini_model")
        if model:
            return GeminiProvider(api_key=api_key, model=model)
        return GeminiProvider(api_key=api_key)
    if provider_name == "openrouter":
        from app.services.llm.openrouter import OpenRouterProvider
        api_key = _get_app_setting(db, "llm_openrouter_api_key")
        if not api_key:
            raise ConfigurationError("OpenRouter API key not configured")
        model = _get_app_setting(db, "llm_openrouter_model")
        fallback_csv = _get_app_setting(db, "llm_openrouter_fallback_models")
        # None → ключ не задан в БД, использовать встроенный дефолт провайдера.
        # "" → юзер явно сохранил пустоту, fallback отключён.
        # "a,b" → парсим список.
        fallback_models: list[str] | None
        if fallback_csv is None:
            fallback_models = None
        else:
            fallback_models = [m.strip() for m in fallback_csv.split(",") if m.strip()]
        kwargs: dict = {"api_key": api_key, "fallback_models": fallback_models}
        if model:
            kwargs["model"] = model
        return OpenRouterProvider(**kwargs)
    if provider_name == "deepseek":
        from app.services.llm.deepseek import DeepSeekProvider
        api_key = _get_app_setting(db, "llm_deepseek_api_key")
        if not api_key:
            raise ConfigurationError("DeepSeek API key not configured")
        model = _get_app_setting(db, "llm_deepseek_model")
        if model:
            return DeepSeekProvider(api_key=api_key, model=model)
        return DeepSeekProvider(api_key=api_key)
    if provider_name == "litellm":
        from app.services.llm.litellm import LiteLLMProvider, load_litellm_settings

        settings = load_litellm_settings(db)
        model = settings.get("llm_litellm_model", "").strip()
        if not model:
            raise ConfigurationError("Выберите модель LiteLLM.")
        return LiteLLMProvider(
            base_url=settings.get("llm_litellm_base_url", ""),
            api_key=settings.get("llm_litellm_api_key", ""),
            model=model,
        )
    if provider_name == "omniroute":
        from app.services.llm.omniroute import DEFAULT_BASE_URL, OmniRouteProvider
        kwargs = {
            "api_key": _get_app_setting(db, "llm_omniroute_api_key") or "",
            "base_url": _get_app_setting(db, "llm_omniroute_base_url") or DEFAULT_BASE_URL,
        }
        model = _get_app_setting(db, "llm_omniroute_model")
        if model:
            kwargs["model"] = model
        return OmniRouteProvider(**kwargs)
    raise ConfigurationError(f"LLM provider '{provider_name}' not supported")
