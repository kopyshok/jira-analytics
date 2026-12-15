"""Внутренний шлюз LiteLLM с API, совместимым с OpenAI."""
import httpx
from sqlalchemy.orm import Session

from app.models.app_setting import AppSetting

from app.services.llm.base import ConfigurationError
from app.services.llm.deepseek import DeepSeekProvider


def load_litellm_settings(db: Session) -> dict[str, str]:
    """Читаем адрес и ключ одним запросом на случай одновременной смены шлюза."""
    keys = ("llm_litellm_base_url", "llm_litellm_api_key", "llm_litellm_model")
    rows = db.query(AppSetting.key, AppSetting.value).filter(AppSetting.key.in_(keys))
    return {key: value or "" for key, value in rows}


class LiteLLMProvider(DeepSeekProvider):
    name = "litellm"

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        url = base_url.strip().rstrip("/")
        try:
            parts = httpx.URL(url)
            valid = (
                parts.scheme == "https" and parts.is_absolute_url and not parts.userinfo
                and not parts.query and not parts.fragment and parts.path in ("/", "/v1")
                and not any(c.isspace() for c in url)
            )
        except httpx.InvalidURL:
            valid = False
        if not valid:
            raise ConfigurationError("Укажите HTTPS-адрес LiteLLM без пути или с /v1.")
        if not api_key.strip():
            raise ConfigurationError("Укажите ключ LiteLLM.")
        if not api_key.strip().isascii() or not api_key.strip().isprintable():
            raise ConfigurationError("Проверьте символы в ключе LiteLLM.")
        super().__init__(api_key.strip(), model.strip(), str(parts.copy_with(path="/v1")))

    async def list_models(self) -> list[str]:
        """Доступные этому ключу модели без расхода токенов."""
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=self._headers())
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise ConfigurationError(f"LiteLLM ответил HTTP {exc.response.status_code}. Проверьте доступ.") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ConfigurationError("Не удалось получить список моделей LiteLLM.") from exc
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ConfigurationError("LiteLLM вернул неверный формат списка моделей.")
        return sorted({row["id"] for row in rows if isinstance(row, dict)
                       and isinstance(row.get("id"), str) and row["id"].strip()})

    async def healthcheck(self) -> bool:
        self.last_error = None
        try:
            if self.model not in await self.list_models():
                self.last_error = "Выбранной модели нет в списке доступных LiteLLM."
        except ConfigurationError as exc:
            self.last_error = str(exc)
        return self.last_error is None
