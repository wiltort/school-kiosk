from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status

from src.apps.admin.auth import get_current_admin_dependency
from src.apps.admin.schemas import AdminTokenSchema
from src.apps.weather.managers import WeatherManager
from src.apps.weather.schemas import WeatherResponse

weather_router = APIRouter(prefix="/weather", tags=["weather"])
admin_weather_router = APIRouter(prefix="/admin/weather", tags=["admin_weather"])


def _disable_http_cache(response: Response) -> None:
    """Запрещает HTTP-кеширование ответов с прогнозом."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


@weather_router.get("/forecast", response_model=WeatherResponse)
async def get_forecast(
    response: Response,
    manager: Annotated[WeatherManager, Depends()],
) -> WeatherResponse:
    """Публичный прогноз погоды (из кеша или от провайдера)."""
    _disable_http_cache(response)
    return await manager.get_forecast(require_enabled=True)


@admin_weather_router.post("/refresh", response_model=WeatherResponse)
async def refresh_forecast(
    response: Response,
    manager: Annotated[WeatherManager, Depends()],
    _: Annotated[AdminTokenSchema, Depends(get_current_admin_dependency)],
) -> WeatherResponse:
    """Принудительно обновляет прогноз погоды.

    Raises:
        HTTPException: 503, если провайдер недоступен и вместо свежего
            прогноза отдан устаревший кеш.
    """
    _disable_http_cache(response)
    forecast = await manager.get_forecast(force=True)
    if forecast.is_stale:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Провайдер погоды недоступен, показан устаревший прогноз",
        )
    return forecast
