"""Утилиты для измерения задержки и пропускной способности HTTP-эндпойнтов."""

import asyncio
import math
import os
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

RequestCallable = Callable[[], Awaitable[httpx.Response]]


def env_float(name: str, default: float) -> float:
    """Читает числовой порог из окружения либо возвращает значение по умолчанию."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def percentile(values: list[float], percent: float) -> float:
    """Вычисляет перцентиль (0..100) линейной интерполяцией."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100.0
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


@dataclass(slots=True)
class LoadResult:
    """Результат серии запросов: задержки, статусы и общее время."""

    latencies: list[float] = field(default_factory=list)
    statuses: list[int] = field(default_factory=list)
    elapsed: float = 0.0

    @property
    def count(self) -> int:
        """Общее число выполненных запросов."""
        return len(self.statuses)

    @property
    def errors(self) -> int:
        """Число запросов, завершившихся исключением (статус 0)."""
        return sum(1 for status in self.statuses if status == 0)

    @property
    def status_counts(self) -> dict[int, int]:
        """Распределение HTTP-статусов ответов."""
        return dict(Counter(self.statuses))

    @property
    def rps(self) -> float:
        """Пропускная способность в запросах в секунду."""
        return self.count / self.elapsed if self.elapsed > 0 else 0.0

    @property
    def mean_ms(self) -> float:
        """Средняя задержка в миллисекундах."""
        if not self.latencies:
            return 0.0
        return sum(self.latencies) / len(self.latencies) * 1000

    @property
    def p50_ms(self) -> float:
        """Медианная задержка в миллисекундах."""
        return percentile(self.latencies, 50) * 1000

    @property
    def p95_ms(self) -> float:
        """95-й перцентиль задержки в миллисекундах."""
        return percentile(self.latencies, 95) * 1000

    @property
    def p99_ms(self) -> float:
        """99-й перцентиль задержки в миллисекундах."""
        return percentile(self.latencies, 99) * 1000

    @property
    def max_ms(self) -> float:
        """Максимальная задержка в миллисекундах."""
        return max(self.latencies, default=0.0) * 1000


async def run_load(
    request: RequestCallable,
    *,
    requests: int,
    concurrency: int,
) -> LoadResult:
    """Выполняет ``requests`` запросов с ограничением одновременности.

    Args:
        request: Фабрика запроса (обычно лямбда с вызовом ``client.get``).
        requests: Общее число запросов.
        concurrency: Максимальное число одновременных запросов.

    Raises:
        ValueError: Если ``requests`` или ``concurrency`` не положительны.
    """
    if requests <= 0:
        raise ValueError("requests должно быть больше нуля")
    if concurrency <= 0:
        raise ValueError("concurrency должно быть больше нуля")

    semaphore = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    statuses: list[int] = []

    async def _one() -> None:
        async with semaphore:
            started = time.perf_counter()
            try:
                response = await request()
                statuses.append(response.status_code)
            except Exception:
                # Сетевой/прикладной сбой фиксируем как статус 0, чтобы тест
                # мог отчитаться о нём, а не упасть на первом исключении.
                statuses.append(0)
            finally:
                latencies.append(time.perf_counter() - started)

    started = time.perf_counter()
    await asyncio.gather(*(_one() for _ in range(requests)))
    elapsed = time.perf_counter() - started
    return LoadResult(latencies=latencies, statuses=statuses, elapsed=elapsed)


async def warmup(request: RequestCallable, *, attempts: int = 3) -> None:
    """Выполняет прогревочные запросы, чтобы исключить их из замеров."""
    for _ in range(max(0, attempts)):
        try:
            await request()
        except Exception:
            return


def format_result(label: str, result: LoadResult) -> str:
    """Формирует читаемую строку с метриками для вывода в ``pytest -s``."""
    return (
        f"{label}: "
        f"n={result.count} "
        f"rps={result.rps:.1f} "
        f"mean={result.mean_ms:.1f}ms "
        f"p50={result.p50_ms:.1f}ms "
        f"p95={result.p95_ms:.1f}ms "
        f"p99={result.p99_ms:.1f}ms "
        f"max={result.max_ms:.1f}ms "
        f"statuses={result.status_counts} "
        f"errors={result.errors}"
    )
