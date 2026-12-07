"""HTTP-тесты эндпойнтов погоды (``src/apps/weather/routes.py``)."""

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import update
from src.apps.settings.managers import SettingsManager
from src.apps.settings.repositories import SettingsRepository
from src.apps.weather.managers import AbstractWeatherManager, get_weather_provider
from src.apps.weather.schemas import DailyForecast, ForecastSchema
from src.core.config import settings as app_settings
from src.core.database import DBDependency
from src.core.settings_schema import SettingsKey
from src.main import app
from src.models import WeatherForecast

FORECAST_URL = "/api/v1/weather/forecast"
REFRESH_URL = "/api/v1/admin/weather/refresh"

NO_STORE = "no-store, no-cache, must-revalidate"


class FakeWeatherProvider(AbstractWeatherManager):
    """Провайдер-заглушка без сетевых запросов."""

    name = "wttr.in"

    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None
        self.forecast = ForecastSchema(
            location="Москва",
            description="Ясно",
            kind="SUNNY",
            temperature=12.5,
            feels_like=11.0,
            humidity=60,
            cloud_cover=10,
            wind_speed=3.0,
            wind_direction="NORTH",
            precipitation=0.0,
            pressure=750.0,
            visibility=10.0,
            ultraviolet="LOW",
            daily_forecasts=[
                DailyForecast(
                    date="2026-12-03",
                    highest_temperature=15.0,
                    lowest_temperature=8.0,
                    temperature=12.5,
                )
            ],
        )

    async def get_weather(
        self,
        location: str,
        use_cache: bool = False,  # noqa: ARG002
    ) -> ForecastSchema:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.forecast.model_copy(update={"location": location})


@pytest.fixture
def fake_provider() -> FakeWeatherProvider:
    """Заглушка провайдера погоды для подмены зависимости FastAPI."""
    return FakeWeatherProvider()


@pytest_asyncio.fixture
async def weather_client(client, fake_provider):
    """Тестовый клиент с подменённым провайдером погоды."""
    app.dependency_overrides[get_weather_provider] = lambda: fake_provider
    yield client
    app.dependency_overrides.pop(get_weather_provider, None)


async def _set_weather(
    async_session_maker,
    *,
    enabled: bool = True,
    api: str = "wttr.in",
    location: str = "Москва",
    interval: int = 60,
) -> None:
    """Сохраняет настройки погоды в тестовую БД."""
    db = DBDependency(async_session_maker)
    manager = SettingsManager(db=db, repo=SettingsRepository())
    await manager.set_many(
        {
            SettingsKey.WEATHER_ENABLED.value: enabled,
            SettingsKey.WEATHER_API.value: api,
            SettingsKey.WEATHER_LOCATION.value: location,
            SettingsKey.WEATHER_REFRESH_INTERVAL.value: interval,
        }
    )


async def _expire_cache(async_session_maker) -> None:
    """Делает сохранённый прогноз устаревшим."""
    async with async_session_maker() as session:
        await session.execute(
            update(WeatherForecast).values(
                expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()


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


@pytest.mark.asyncio
async def test_forecast_disabled_returns_404(
    weather_client, fake_provider, async_session_maker
):
    """Отключённая погода не отдаётся публичному API и не трогает провайдера."""
    await _set_weather(async_session_maker, enabled=False)

    response = weather_client.get(FORECAST_URL)

    assert response.status_code == 404
    assert fake_provider.calls == 0


@pytest.mark.asyncio
async def test_forecast_enabled_returns_forecast(
    weather_client, fake_provider, async_session_maker
):
    """Включённая погода отдаёт прогноз провайдера с указанием источника."""
    await _set_weather(async_session_maker, enabled=True)

    response = weather_client.get(FORECAST_URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["forecast"]["location"] == "Москва"
    assert body["forecast"]["temperature"] == 12.5
    assert body["forecast"]["daily_forecasts"][0]["date"] == "2026-12-03"
    assert body["is_stale"] is False
    assert body["source"] == "wttr.in"
    assert fake_provider.calls == 1


@pytest.mark.asyncio
async def test_forecast_disables_http_cache(weather_client, async_session_maker):
    """Ответ прогноза запрещает HTTP-кеширование (актуальность на киоске)."""
    await _set_weather(async_session_maker, enabled=True)

    response = weather_client.get(FORECAST_URL)

    assert response.headers["cache-control"] == NO_STORE
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"


@pytest.mark.asyncio
async def test_forecast_second_call_is_served_from_cache(
    weather_client, fake_provider, async_session_maker
):
    """Повторный запрос в пределах TTL не обращается к провайдеру."""
    await _set_weather(async_session_maker, enabled=True)

    first = weather_client.get(FORECAST_URL)
    second = weather_client.get(FORECAST_URL)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["fetched_at"] == second.json()["fetched_at"]
    assert fake_provider.calls == 1


@pytest.mark.asyncio
async def test_forecast_serves_stale_cache_without_network(
    weather_client, fake_provider, async_session_maker
):
    """Публичный роут отдаёт устаревший кеш, не дожидаясь провайдера."""
    await _set_weather(async_session_maker, enabled=True)
    weather_client.get(FORECAST_URL)
    assert fake_provider.calls == 1

    await _expire_cache(async_session_maker)
    fake_provider.error = RuntimeError("offline")

    response = weather_client.get(FORECAST_URL)

    assert response.status_code == 200, response.text
    assert response.json()["is_stale"] is True
    # use_cache=True: устаревший кеш отдаётся сразу, без обращения к провайдеру.
    assert fake_provider.calls == 1


@pytest.mark.asyncio
async def test_forecast_without_cache_and_provider_error_returns_503(
    weather_client, fake_provider, async_session_maker
):
    """Без кеша сбой провайдера превращается в 503."""
    await _set_weather(async_session_maker, enabled=True)
    fake_provider.error = RuntimeError("offline")

    response = weather_client.get(FORECAST_URL)

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_refresh_requires_auth(weather_client):
    """Принудительное обновление погоды требует токен админа."""
    response = weather_client.post(REFRESH_URL)

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_refresh_returns_fresh_forecast(
    weather_client, fake_provider, async_session_maker
):
    """Админское обновление обращается к провайдеру и отдаёт свежий прогноз."""
    await _set_weather(async_session_maker, enabled=True)
    headers = _login_default_admin(weather_client)

    response = weather_client.post(REFRESH_URL, headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_stale"] is False
    assert body["source"] == "wttr.in"
    assert response.headers["cache-control"] == NO_STORE
    assert fake_provider.calls == 1


@pytest.mark.asyncio
async def test_refresh_returns_503_when_only_stale_cache(
    weather_client, fake_provider, async_session_maker
):
    """Если вместо свежего прогноза отдан устаревший кеш — роут отвечает 503."""
    await _set_weather(async_session_maker, enabled=True)
    headers = _login_default_admin(weather_client)
    weather_client.get(FORECAST_URL)
    assert fake_provider.calls == 1

    await _expire_cache(async_session_maker)
    fake_provider.error = RuntimeError("offline")

    response = weather_client.post(REFRESH_URL, headers=headers)

    assert response.status_code == 503
    assert fake_provider.calls == 2
