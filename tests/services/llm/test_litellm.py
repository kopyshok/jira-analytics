"""Проверки LiteLLM без доступа к внутреннему шлюзу."""
import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models.app_setting import AppSetting
from app.services.llm.base import ConfigurationError, get_llm_provider
from app.services.llm.litellm import LiteLLMProvider


URL = "https://gateway.example.org"
PATH = "/api/v1/settings/litellm"


@pytest.mark.parametrize("url", ["", "http://host", URL + "/v1/models", URL + "?key=x", "https://user@host"])
def test_invalid_url(url):
    with pytest.raises(ConfigurationError):
        LiteLLMProvider(url, "test", "chat")


@pytest.mark.parametrize("key", ["", "  ", "строка", "a\nb"])
def test_invalid_key(key):
    with pytest.raises(ConfigurationError):
        LiteLLMProvider(URL, key, "chat")


@pytest.fixture
def client(testclient_db_session):
    with patch.dict(app.dependency_overrides, {get_db: lambda: testclient_db_session}):
        yield TestClient(app)


def test_settings(client, testclient_db_session):
    db = testclient_db_session
    db.add_all([AppSetting(key="llm_provider", value="omniroute"),
                AppSetting(key="llm_omniroute_model", value="auto")])
    db.commit()
    body = {"base_url": URL, "api_key": "test", "model": "chat"}
    assert client.post(PATH + "/models", json=body).status_code == 503
    db.add(AppSetting(key="ai_enabled", value="true"))
    db.commit()
    with patch.object(httpx.AsyncClient, "get") as get:
        get.return_value = httpx.Response(200, request=httpx.Request("GET", URL),
                                          json={"data": [{"id": "z"}, {"id": "chat"}, {"id": "z"}]})
        assert client.post(PATH + "/models", json=body).json() == ["chat", "z"]
        assert get.call_args.args[0] == URL + "/v1/models"
        assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer test"
        assert client.put(PATH, json={**body, "model": " "}).status_code == 400
        assert get_llm_provider(db).name == "omniroute"
        saved = client.put(PATH, json=body).json()
        assert saved == {"base_url": URL + "/v1", "model": "chat", "has_key": True}
        assert client.get(PATH).json() == saved
        assert client.get("/api/v1/settings/generic/llm_litellm_api_key").status_code == 403
        assert get_llm_provider(db).name == "litellm"
        assert client.post("/api/v1/llm/test").json()["ok"]
        get.reset_mock()
        assert client.post(PATH + "/models", json={"base_url": "https://other.example"}).status_code == 400
        get.assert_not_called()
        assert client.put(PATH, json={"base_url": URL + "/v1", "model": "z"}).is_success
        assert get_llm_provider(db).api_key == "test"
        assert db.query(AppSetting).filter_by(key="llm_omniroute_model").one().value == "auto"


@pytest.mark.asyncio
async def test_chat():
    provider = LiteLLMProvider(URL + "/v1/", "test", "chat")

    async def respond(request):
        assert str(request.url) == URL + "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test"
        assert json.loads(request.content)["model"] == "chat"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=respond):
        data, meta = await provider.cluster_candidates("prompt")
    assert data == {"ok": True}
    assert meta["model"] == "chat"


@pytest.mark.asyncio
@pytest.mark.parametrize("status, payload", [(401, {"error": "private"}), (200, {}), (200, {"data": []})])
async def test_failed_healthcheck(status, payload):
    provider = LiteLLMProvider(URL, "test", "chat")
    with patch.object(httpx.AsyncClient, "get") as get:
        get.return_value = httpx.Response(status, request=httpx.Request("GET", URL), json=payload)
        assert not await provider.healthcheck()
        assert provider.last_error and "private" not in provider.last_error
