import type { CSSProperties } from "react";

/** Праздничная палитра лампочек. */
const BULB_COLORS = [
  "#ef4444",
  "#facc15",
  "#22c55e",
  "#38bdf8",
  "#a855f7",
  "#f472b6",
];

/**
 * Координаты лампочек вдоль провисающего провода
 * (соответствуют кривой `M 12 10 Q 130 140 248 12` в системе 260×170).
 */
const BULBS: Array<[number, number]> = [
  [36, 38],
  [59, 57],
  [83, 70],
  [106, 78],
  [130, 80],
  [154, 78],
  [177, 70],
  [201, 57],
  [224, 40],
];

/**
 * Декоративная гирлянда для угла экрана: провисающий провод с мерцающими
 * лампочками. Позиционируется и анимируется стилями (`.garland`).
 */
export default function Garland() {
  return (
    <div className="garland" aria-hidden="true">
      <svg viewBox="0 0 260 170" className="garland__svg" fill="none">
        <path d="M 12 10 Q 130 140 248 12" className="garland__wire" />
        {BULBS.map(([x, y], index) => {
          const color = BULB_COLORS[index % BULB_COLORS.length];
          const style = {
            animationDelay: `${index * 0.28}s`,
          } as CSSProperties;

          return (
            <g key={index} className="garland__bulb" style={style}>
              <circle
                cx={x}
                cy={y}
                r={6}
                className="garland__bulb-glow"
                style={{ fill: color }}
              />
              <circle
                cx={x}
                cy={y}
                r={3.2}
                className="garland__bulb-core"
                style={{ fill: color }}
              />
            </g>
          );
        })}
      </svg>
    </div>
  );
}
