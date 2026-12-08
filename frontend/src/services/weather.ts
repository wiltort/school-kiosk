import { getKioskConfig } from "../config/kioskConfig";

/** Дневной прогноз. */
export interface DailyForecast {
  date: string | null;
  highest_temperature: number | null;
  lowest_temperature: number | null;
  temperature: number | null;
}

/** Текущий прогноз и дневной ряд. */
export interface Forecast {
  location: string | null;
  description: string | null;
  kind: string | null;
  temperature: number | null;
  feels_like: number | null;
  humidity: number | null;
  cloud_cover: number | null;
  wind_speed: number | null;
  wind_direction: string | null;
  precipitation: number | null;
  pressure: number | null;
  visibility: number | null;
  ultraviolet: string | null;
  daily_forecasts: DailyForecast[];
}

/** Ответ API прогноза погоды. */
export interface WeatherResponse {
  forecast: Forecast;
  fetched_at: string;
  expires_at: string;
  is_stale: boolean;
  source: string;
}

/** Таймаут запроса прогноза, мс. */
const REQUEST_TIMEOUT_MS = 15_000;

/** Ошибка запроса прогноза с HTTP-статусом (если он был получен). */
export class WeatherRequestError extends Error {
  /** HTTP-статус ответа бэкенда. */
  readonly status?: number;

  constructor(message: string, status?: number) {
    super(message);
    this.name = "WeatherRequestError";
    this.status = status;
  }
}

/**
 * Загружает прогноз погоды с публичного эндпоинта.
 * @param signal Сигнал отмены (например, от React Query при размонтировании).
 * @throws WeatherRequestError при ошибке сети, таймауте или HTTP-ошибке.
 */
export async function fetchWeatherForecast(
  signal?: AbortSignal
): Promise<WeatherResponse> {
  const { apiBaseUrl } = getKioskConfig();
  const url = `${apiBaseUrl}/weather/forecast?t=${Date.now()}`;

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => {
    controller.abort();
  }, REQUEST_TIMEOUT_MS);
  const onAbort = () => controller.abort();
  signal?.addEventListener("abort", onAbort);

  try {
    const response = await fetch(url, {
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) {
      let detail = "";
      try {
        const body = (await response.json()) as { detail?: string };
        detail = body.detail ?? "";
      } catch {
        /* ignore: тело ответа может быть не JSON */
      }
      throw new WeatherRequestError(
        detail || `Ошибка загрузки прогноза погоды: HTTP ${response.status}`,
        response.status
      );
    }
    return (await response.json()) as WeatherResponse;
  } catch (error) {
    if (error instanceof WeatherRequestError) {
      throw error;
    }
    if (controller.signal.aborted) {
      throw new WeatherRequestError(
        signal?.aborted
          ? "Запрос прогноза отменён"
          : "Превышено время ожидания ответа сервера"
      );
    }
    throw new WeatherRequestError("Не удалось связаться с сервером погоды");
  } finally {
    window.clearTimeout(timeoutId);
    signal?.removeEventListener("abort", onAbort);
  }
}
