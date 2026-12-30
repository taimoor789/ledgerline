import { engraving } from "@/lib/engraving";

const ICONS = {
  home: "M4 11 12 4l8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z",
  send: "M4 12h15M13 6l6 6-6 6",
  next: "m9 5 7 7-7 7",
  plus: "M12 5v14M5 12h14",
  flag: "M6 21V4h11l-2 4 2 4H6",
  check: "M5 4h14v16H5zM8.5 12l2.5 2.5 4.5-5",
  play: "M7 4.5v15l12-7.5z",
  pause: "M8 5v14M16 5v14",
  chat: "M4 5h16v11H11l-4 4v-4H4z",
};
export type IconName = keyof typeof ICONS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

export function Engraving({ seed, lines = 26, strength = 0.3 }: { seed: string; lines?: number; strength?: number }) {
  return (
    <svg
      className="g"
      viewBox="0 0 400 220"
      preserveAspectRatio="xMidYMid slice"
      fill="none"
      stroke="#fff"
      strokeWidth=".7"
      strokeOpacity={strength}
      aria-hidden="true"
    >
      {engraving(seed, lines).map((d, i) => (
        <path key={i} pathLength="1" d={d} />
      ))}
    </svg>
  );
}

export function Mark() {
  return (
    <svg viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
      <path d="M3 8c5-6 9 6 14 0s6-2 8 0M3 14c5-6 9 6 14 0s6-2 8 0M3 20c5-6 9 6 14 0s6-2 8 0" />
    </svg>
  );
}
