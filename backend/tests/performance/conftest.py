"""Фикстуры нагрузочных тестов эндпойнтов погоды.

Тесты измеряют задержку и пропускную способность HTTP-эндпойнтов
``/api/v1/weather/forecast`` и ``/api/v1/admin/weather/refresh`` без реальных
сетевых обращений: провайдер погоды подменяется заглушкой с настраиваемой
задержкой. Так результаты отражают накладные расходы самого бэкенда
(FastAPI + SQLite), а не скорость внешнего сервиса.

По умолчанию тесты пропускаются, чтобы не замедлять обычный прогон и не
флапать на слабом CI. Включение:

    $env:RUN_PERFORMANCE_TESTS="1"
    poetry run pytest tests/performance -m performance -s
"""

import asyncio
import os
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from src.apps.settings.managers import SettingsManager, invalidate_settings_cache
from src.apps.settings.repositories import SettingsRepository
from src.apps.weather import managers as weather_managers
from src.apps.weather.managers import AbstractWeatherManager, get_weather_provider
from src.apps.weather.schemas import DailyForecast, ForecastSchema
from src.core import migrations
from src.core.config import settings as app_settings
from src.core.database import DBDependency, get_db_dependency
from src.core.settings_schema import SettingsKey
from src.main import app
from src.models.base import Base


def pytest_collection_modifyitems(config, items):  # noqa: ARG001
    """Пропускает performance-тесты, пока не задан ``RUN_PERFORMANCE_TESTS=1``."""
    if os.environ.get("RUN_PERFORMANCE_TESTS") == "1":
        return
    skip = pytest.mark.skip(
        reason=(
            "Нагрузочные тесты пропущены. Запуск: RUN_PERFORMANCE_TESTS=1 "
            "poetry run pytest tests/performance -m performance -s"
        )
    )
    for item in items:
        if "performance" in item.keywords:
            item.add_marker(skip)


class FakeWeatherProvider(AbstractWeatherManager):
    """Провайдер-заглушка с настраиваемой задержкой и счётчиком вызовов."""

    name = "wttr.in"

    def __init__(self, latency: float = 0.0) -> None:
        self.latency = latency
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

    async def get_weather(self, location: str) -> ForecastSchema:
        """Возвращает прогноз, имитируя задержку внешнего API."""
        self.calls += 1
        if self.latency:
            await asyncio.sleep(self.latency)
        if self.error is not None:
            raise self.error
        return self.forecast.model_copy(update={"location": location})


@pytest_asyncio.fixture(autouse=True)
async def _reset_weather_module_state():
    """Сбрасывает глобальное состояние погоды между тестами.

    ``_refresh_locks`` и ``_GEOLOCATION_CACHE`` — модульные словари, а
    pytest-asyncio создаёт новый event loop на каждый тест. Без очистки
    ``asyncio.Lock`` из предыдущего цикла попадёт в следующий и упадёт с
    ошибкой «attached to a different loop».
    """
    invalidate_settings_cache()
    weather_managers._refresh_locks.clear()  # noqa: SLF001
    weather_managers._GEOLOCATION_CACHE.clear()  # noqa: SLF001
    yield
    weather_managers._refresh_locks.clear()  # noqa: SLF001
    weather_managers._GEOLOCATION_CACHE.clear()  # noqa: SLF001
    invalidate_settings_cache()


@pytest_asyncio.fixture
async def perf_engine(tmp_path) -> AsyncIterator[AsyncEngine]:
    """Файловая SQLite-БД для нагрузочных тестов.

    In-memory ``StaticPool`` из общего conftest не подходит для параллельных
    запросов: все сессии делят одно соединение. Файловая БД с WAL допускает
    конкурентные чтения и сериализует записи так же, как в проде.
    """
    db_path = tmp_path / "performance.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path.as_posix()}",
        connect_args={"timeout": 30},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await migrations._ensure_default_admin(engine)  # noqa: SLF001
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def perf_session_maker(
    perf_engine,
) -> async_sessionmaker[AsyncSession]:
    """Фабрика асинхронных сессий для нагрузочной БД."""
    return async_sessionmaker(
        perf_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def perf_db(perf_session_maker) -> DBDependency:
    """Зависимость БД, подменяющая продовую в приложении."""
    return DBDependency(perf_session_maker)


async def _configure_weather(db: DBDependency, *, enabled: bool) -> None:
    """Сохраняет настройки погоды в тестовую БД."""
    invalidate_settings_cache()
    manager = SettingsManager(db=db, repo=SettingsRepository())
    await manager.set_many(
        {
            SettingsKey.WEATHER_ENABLED.value: enabled,
            SettingsKey.WEATHER_LOCATION.value: "Москва",
            SettingsKey.WEATHER_API.value: "wttr.in",
            SettingsKey.WEATHER_REFRESH_INTERVAL.value: 60,
        }
    )


@pytest_asyncio.fixture
async def weather_enabled(perf_db) -> AsyncIterator[None]:
    """Включает погоду в настройках на время теста."""
    await _configure_weather(perf_db, enabled=True)
    yield
    invalidate_settings_cache()


@pytest_asyncio.fixture
async def weather_disabled(perf_db) -> AsyncIterator[None]:
    """Выключает погоду в настройках на время теста."""
    await _configure_weather(perf_db, enabled=False)
    yield
    invalidate_settings_cache()


@pytest.fixture
def fake_provider() -> FakeWeatherProvider:
    """Провайдер-заглушка без сетевых запросов."""
    return FakeWeatherProvider()


def _override_dependencies(overrides: dict) -> dict:
    """Применяет подмены зависимостей и возвращает предыдущие значения."""
    previous = {key: app.dependency_overrides.get(key) for key in overrides}
    app.dependency_overrides.update(overrides)
    return previous


def _restore_dependencies(previous: dict) -> None:
    """Восстанавливает подмены зависимостей приложения."""
    for key, value in previous.items():
        if value is None:
            app.dependency_overrides.pop(key, None)
        else:
            app.dependency_overrides[key] = value


@pytest_asyncio.fixture
async def perf_client(
    perf_db,
    fake_provider: FakeWeatherProvider,
) -> AsyncIterator[httpx.AsyncClient]:
    """Асинхронный HTTP-клиент к приложению с фейковым провайдером погоды."""
    previous = _override_dependencies(
        {
            get_db_dependency: lambda: perf_db,
            get_weather_provider: lambda: fake_provider,
        }
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://performance.test",
        ) as client:
            yield client
    finally:
        _restore_dependencies(previous)


@pytest_asyncio.fixture
async def perf_client_real_provider(
    perf_db,
) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент с реальным провайдером (для live-теста, нужна сеть)."""
    previous = _override_dependencies({get_db_dependency: lambda: perf_db})
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://performance.test",
        ) as client:
            yield client
    finally:
        _restore_dependencies(previous)


@pytest_asyncio.fixture
async def admin_headers(perf_client: httpx.AsyncClient) -> dict[str, str]:
    """Логинится дефолтным админом и возвращает заголовок авторизации."""
    response = await perf_client.post(
        "/api/v1/admin/login",
        json={
            "login": app_settings.default_admin_login,
            "password": app_settings.default_admin_password,
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}
