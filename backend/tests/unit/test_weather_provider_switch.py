"""Тесты выбора и смены провайдера погоды в рантайме."""

from typing import cast

import pytest
from src.apps.settings.managers import SettingsManager, invalidate_settings_cache
from src.apps.settings.repositories import SettingsRepository
from src.apps.weather.managers import (
    OpenMeteoWeatherManager,
    WttrWeatherManager,
    get_weather_provider,
)
from src.apps.weather.schemas import ForecastSchema
from src.core.config import settings as app_settings
from src.core.database import DBDependency
from src.core.settings_schema import SettingsKey
from src.enums.weather_api import WeatherAPIEnum

FORECAST_URL = "/api/v1/weather/forecast"


class _StubSettingsManager:
    """Минимальная заглушка SettingsManager для проверки фолбэка."""

    def __init__(self, api: str | None) -> None:
        self.api = api

    async def get(self, key: SettingsKey) -> str | None:  # noqa: ARG002
        return self.api


def _settings_manager(async_session_maker) -> SettingsManager:
    """Менеджер настроек, привязанный к тестовой БД."""
    invalidate_settings_cache()
    db = DBDependency(async_session_maker)
    return SettingsManager(db=db, repo=SettingsRepository())


def _login_default_admin(client) -> dict[str, str]:
    """Входит под дефолтным админом и возвращает заголовок авторизации."""
    response = client.post(
        "/api/v1/admin/login",
        json={
            "login": app_settings.default_admin_login,
            "password": app_settings.default_admin_password,
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _update_weather_api(client, headers, api: str):
    """Меняет провайдера погоды через настройки админки."""
    return client.put(
        "/api/v1/admin/settings",
        headers=headers,
        json={
            "local_image_dir": None,
            "schedule_mode": "single",
            "welcome_message": None,
            "autostart": False,
            "weather_enabled": True,
            "weather_api": api,
            "weather_location": "Москва",
        },
    )


@pytest.mark.asyncio
async def test_provider_defaults_to_wttr(async_session_maker):
    """Без явной настройки провайдером выбирается wttr.in."""
    provider = await get_weather_provider(_settings_manager(async_session_maker))

    assert isinstance(provider, WttrWeatherManager)
    assert provider.name == WeatherAPIEnum.WTTR.value


@pytest.mark.asyncio
async def test_provider_switch_returns_openmeteo(async_session_maker):
    """После смены настройки фабрика отдаёт OpenMeteo."""
    manager = _settings_manager(async_session_maker)
    await manager.set(SettingsKey.WEATHER_API, WeatherAPIEnum.OPENMETEO.value)

    provider = await get_weather_provider(manager)

    assert isinstance(provider, OpenMeteoWeatherManager)
    assert provider.name == WeatherAPIEnum.OPENMETEO.value


@pytest.mark.asyncio
async def test_provider_factory_returns_new_instance(async_session_maker):
    """Каждый вызов фабрики создаёт новый экземпляр провайдера."""
    manager = _settings_manager(async_session_maker)

    first = await get_weather_provider(manager)
    second = await get_weather_provider(manager)

    assert first is not second


@pytest.mark.asyncio
async def test_unknown_provider_falls_back_to_wttr():
    """Неизвестный weather.api не ломает выбор — используется wttr.in."""
    provider = await get_weather_provider(
        cast(SettingsManager, _StubSettingsManager("unknown-provider"))
    )

    assert isinstance(provider, WttrWeatherManager)


@pytest.fixture
def recording_providers(monkeypatch):
    """Подменяет сетевые методы обоих провайдеров счётчиками вызовов."""
    calls = {WeatherAPIEnum.WTTR.value: 0, WeatherAPIEnum.OPENMETEO.value: 0}
    forecasts = {
        WeatherAPIEnum.WTTR.value: ForecastSchema(
            location="Москва",
            description="wttr",
            kind="SUNNY",
            temperature=1.0,
        ),
        WeatherAPIEnum.OPENMETEO.value: ForecastSchema(
            location="Москва",
            description="openmeteo",
            kind="CLOUDY",
            temperature=2.0,
        ),
    }

    async def fake_wttr(self, location, use_cache=False):  # noqa: ARG001
        calls[WeatherAPIEnum.WTTR.value] += 1
        return forecasts[WeatherAPIEnum.WTTR.value]

    async def fake_openmeteo(self, location, use_cache=False):  # noqa: ARG001
        calls[WeatherAPIEnum.OPENMETEO.value] += 1
        return forecasts[WeatherAPIEnum.OPENMETEO.value]

    monkeypatch.setattr(WttrWeatherManager, "get_weather", fake_wttr)
    monkeypatch.setattr(OpenMeteoWeatherManager, "get_weather", fake_openmeteo)
    return calls


@pytest.mark.asyncio
async def test_runtime_provider_switch_via_admin_settings(
    client, async_session_maker, recording_providers
):
    """Смена weather.api в рантайме переключает источник прогноза в API."""
    manager = _settings_manager(async_session_maker)
    await manager.set_many(
        {
            SettingsKey.WEATHER_ENABLED.value: True,
            SettingsKey.WEATHER_API.value: WeatherAPIEnum.WTTR.value,
            SettingsKey.WEATHER_LOCATION.value: "Москва",
            SettingsKey.WEATHER_REFRESH_INTERVAL.value: 60,
        }
    )
    headers = _login_default_admin(client)

    first = client.get(FORECAST_URL)
    assert first.status_code == 200, first.text
    assert first.json()["source"] == WeatherAPIEnum.WTTR.value
    assert first.json()["forecast"]["kind"] == "SUNNY"
    assert recording_providers[WeatherAPIEnum.WTTR.value] == 1
    assert recording_providers[WeatherAPIEnum.OPENMETEO.value] == 0

    # Переключаем провайдера через админку — без перезапуска процесса.
    switched = _update_weather_api(client, headers, WeatherAPIEnum.OPENMETEO.value)
    assert switched.status_code == 200, switched.text
    assert switched.json()["weather_api"] == WeatherAPIEnum.OPENMETEO.value

    second = client.get(FORECAST_URL)
    assert second.status_code == 200, second.text
    assert second.json()["source"] == WeatherAPIEnum.OPENMETEO.value
    assert second.json()["forecast"]["kind"] == "CLOUDY"
    assert recording_providers[WeatherAPIEnum.OPENMETEO.value] == 1

    _update_weather_api(client, headers, WeatherAPIEnum.WTTR.value)
    third = client.get(FORECAST_URL)
    assert third.status_code == 200, third.text
    assert third.json()["source"] == WeatherAPIEnum.WTTR.value
    assert recording_providers[WeatherAPIEnum.WTTR.value] == 1
