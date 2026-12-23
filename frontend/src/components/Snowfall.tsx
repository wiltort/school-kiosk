import { useMemo } from "react";
import type { CSSProperties } from "react";

/** Описание одной снежинки, рассчитанное один раз при монтировании. */
interface Flake {
  /** Позиция по горизонтали, %. */
  left: number;
  /** Размер снежинки, px. */
  size: number;
  /** Длительность падения, с. */
  duration: number;
  /** Задержка старта, с (отрицательная — снегопад уже идёт). */
  delay: number;
  /** Прозрачность. */
  opacity: number;
  /** Амплитуда покачивания по горизонтали, px. */
  sway: number;
}

/** Количество снежинок: достаточно для «живого» фона, но без нагрузки. */
const FLAKE_COUNT = 48;

/** Генерирует случайный, но фиксированный на сессию набор снежинок. */
function createFlakes(): Flake[] {
  const flakes: Flake[] = [];
  for (let i = 0; i < FLAKE_COUNT; i += 1) {
    flakes.push({
      left: Math.random() * 100,
      size: 4 + Math.random() * 9,
      duration: 8 + Math.random() * 10,
      delay: -Math.random() * 18,
      opacity: 0.3 + Math.random() * 0.55,
      sway: 10 + Math.random() * 34,
    });
  }
  return flakes;
}

/**
 * Декоративный слой падающего снега для новогоднего оформления.
 * Рисуется поверх интерфейса, но не перехватывает клики (`pointer-events: none`).
 */
export default function Snowfall() {
  const flakes = useMemo(createFlakes, []);

  return (
    <div className="snowfall" aria-hidden="true">
      {flakes.map((flake, index) => {
        const style = {
          left: `${flake.left}%`,
          width: `${flake.size}px`,
          height: `${flake.size}px`,
          opacity: flake.opacity,
          animationDuration: `${flake.duration}s`,
          animationDelay: `${flake.delay}s`,
          "--sway": `${flake.sway}px`,
        } as CSSProperties;

        return <span key={index} className="snowfall__flake" style={style} />;
      })}
    </div>
  );
}
