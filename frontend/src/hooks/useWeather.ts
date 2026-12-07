import { useQuery } from "@tanstack/react-query";
import { fetchWeatherForecast } from "../services/weather";
import { useKioskConfig } from "./useKioskConfig";

/** Ключи запроса погоды. */
export const weatherKeys = {
  forecast: (location: string) => ["weather", "forecast", location] as const,
};

/**
 * Прогноз погоды для экрана «Погода».
 */
export function useWeatherForecast() {
  const { data: config } = useKioskConfig();

  return useQuery({
    queryKey: weatherKeys.forecast(config.weatherLocation),
    queryFn: ({ signal }) => fetchWeatherForecast(signal),
    staleTime: 0,
    gcTime: 5 * 60 * 1000,
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
    refetchInterval: 60_000,
    refetchIntervalInBackground: true,
    retry: 1,
  });
}
