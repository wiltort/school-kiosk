import type { CSSProperties } from "react";

/** Ёлочные игрушки: координаты, радиус и цвет. */
const ORNAMENTS: Array<{ x: number; y: number; r: number; color: string }> = [
  { x: 42, y: 108, r: 3, color: "#ef4444" },
  { x: 60, y: 105, r: 3, color: "#facc15" },
  { x: 50, y: 90, r: 3, color: "#38bdf8" },
  { x: 34, y: 88, r: 3, color: "#f472b6" },
  { x: 66, y: 88, r: 3, color: "#a855f7" },
  { x: 44, y: 66, r: 2.6, color: "#facc15" },
  { x: 56, y: 64, r: 2.6, color: "#ef4444" },
  { x: 50, y: 50, r: 2.4, color: "#38bdf8" },
];

/**
 * Небольшая новогодняя ёлка рядом с логотипом главного экрана.
 * Звезда и игрушки мягко мерцают (анимации в `.home__tree`).
 */
export default function ChristmasTree() {
  return (
    <svg
      className="home__tree"
      viewBox="0 0 100 140"
      role="img"
      aria-label="Новогодняя ёлка"
      xmlns="http://www.w3.org/2000/svg"
    >
      {/* Ствол */}
      <rect x="45" y="124" width="10" height="14" rx="2" fill="#7c4a21" />
      {/* Ярусы кроны */}
      <polygon points="50,70 10,125 90,125" fill="#166534" />
      <polygon points="50,42 20,100 80,100" fill="#15803d" />
      <polygon points="50,18 30,72 70,72" fill="#22c55e" />
      {/* Звезда на макушке */}
      <polygon
        className="tree__star"
        points="50,3 52.65,9.36 59.51,9.91 54.28,14.39 55.88,21.09 50,17.5 44.12,21.09 45.72,14.39 40.49,9.91 47.35,9.36"
        fill="#facc15"
      />
      {/* Игрушки */}
      {ORNAMENTS.map((ornament, index) => {
        const style = {
          animationDelay: `${index * 0.25}s`,
        } as CSSProperties;

        return (
          <circle
            key={index}
            className="tree__ornament"
            cx={ornament.x}
            cy={ornament.y}
            r={ornament.r}
            fill={ornament.color}
            style={style}
          />
        );
      })}
    </svg>
  );
}
