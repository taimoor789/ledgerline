"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import demo from "@/data/demo.json";
import type { Edge } from "@/lib/api";
import { day, money } from "@/lib/format";
import { type Link, moments, overview } from "@/lib/graph";
import { Icon } from "./Art";

const PLAY_MS = 14_000;
const TRAVEL = 0.05; // how much of the period a dot takes to cross

const dayAt = (share: number) => {
  const end = Date.parse(demo.until);
  const length = demo.days * 86_400_000;
  return day(new Date(Math.min(end - length + share * length, end - 1)).toISOString());
};

// Plays once when the map opens. People who asked for less motion get the finished picture.
function usePlayback() {
  const [at, setAt] = useState(1);
  const [playing, setPlaying] = useState(false);
  useEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const frame = requestAnimationFrame(() => {
      setAt(0);
      setPlaying(true);
    });
    return () => cancelAnimationFrame(frame);
  }, []);
  useEffect(() => {
    if (!playing) return;
    let last: number | null = null;
    let frame = requestAnimationFrame(function tick(t) {
      const passed = last === null ? 0 : t - last;
      last = t;
      setAt((a) => Math.min(1, a + passed / PLAY_MS));
      frame = requestAnimationFrame(tick);
    });
    return () => cancelAnimationFrame(frame);
  }, [playing]);
  const running = playing && at < 1;
  return {
    at,
    playing: running,
    toggle: () => {
      if (!running && at >= 1) setAt(0);
      setPlaying(!running);
    },
    seek: (to: number) => {
      setPlaying(false);
      setAt(to);
    },
  };
}

const W = 168;
const H = 40;
const GAP_X = 84;
const GAP_Y = 24;

export function MoneyMap({
  start,
  edges,
  ranking,
  name,
}: {
  start: number;
  edges: Edge[];
  ranking: number[];
  name: (id: number) => string;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  const { nodes, links, events } = useMemo(() => {
    const drawn = overview(start, edges, ranking);
    return { ...drawn, events: moments(edges, drawn.links, drawn.drawnAs, demo.until, demo.days) };
  }, [start, edges, ranking]);
  const { at: now, playing, toggle: togglePlay, seek } = usePlayback();
  const soFar = new Map<string, number>();
  for (const e of events) if (e.at <= now) soFar.set(e.link, (soFar.get(e.link) ?? 0) + 1);
  const count = [...soFar.values()].reduce((sum, n) => sum + n, 0);
  const moving = now < 1 ? events.filter((e) => e.at <= now && now - e.at < TRAVEL) : [];
  const columns = [...new Set(nodes.map((n) => n.column))].sort((a, b) => a - b);
  const size = (c: number) => nodes.filter((n) => n.column === c).length;
  const height = Math.max(...columns.map(size)) * (H + GAP_Y) - GAP_Y + 12;
  const width = columns.length * (W + GAP_X) - GAP_X + 8;
  const at = new Map(
    nodes.map((n) => {
      const top = (height - (size(n.column) * (H + GAP_Y) - GAP_Y)) / 2;
      return [n.id, { x: 4 + columns.indexOf(n.column) * (W + GAP_X), y: top + n.row * (H + GAP_Y) }];
    }),
  );
  const called = (id: number) => {
    const n = nodes.find((x) => x.id === id)!;
    return n.id < 0 ? `${n.stands.length} other accounts` : name(n.id);
  };
  const ends = (l: Link) => {
    const a = at.get(l.from)!;
    const b = at.get(l.to)!;
    return { x1: a.x + W, y1: a.y + H / 2, x2: b.x, y2: b.y + H / 2 };
  };
  const line = (l: Link) => {
    const { x1, y1, x2, y2 } = ends(l);
    const middle = (x1 + x2) / 2;
    return `M${x1} ${y1}C${middle} ${y1} ${middle} ${y2} ${x2} ${y2}`;
  };
  // Where a payment is on that curve.
  const spot = (key: string, t: number) => {
    const { x1, y1, x2, y2 } = ends(links.find((l) => `${l.from}>${l.to}` === key)!);
    const bend = 3 * t * t - 2 * t * t * t;
    return { cx: x1 + (x2 - x1) * (1.5 * t - 1.5 * t * t + t * t * t), cy: y1 + (y2 - y1) * bend };
  };
  const box = useRef<HTMLDivElement>(null);
  const startX = at.get(start)!.x;
  useEffect(() => {
    // Open on the flagged account, with who paid it to the left.
    const el = box.current;
    if (el) el.scrollLeft = ((startX + W / 2) / width) * el.scrollWidth - el.clientWidth / 2;
  }, [startX, width]);
  const mine = links.filter((l) => l.from === picked || l.to === picked);
  return (
    <>
      <p className="soft small">
        Money moves left to right, and each dot is one payment. Shaded accounts look most connected. Select one to
        see its payments.
      </p>
      <div className="player">
        <button type="button" className="btn" onClick={togglePlay}>
          <Icon name={playing ? "pause" : "play"} />
          {playing ? "Pause" : now >= 1 ? "Play again" : "Play"}
        </button>
        <input
          type="range"
          min="0"
          max="1000"
          value={Math.round(now * 1000)}
          aria-label="Time"
          aria-valuetext={dayAt(now)}
          onChange={(e) => seek(Number(e.target.value) / 1000)}
        />
        <span className="when">
          <strong>{dayAt(now)}</strong>
          <span className="soft small">
            {count} payment{count === 1 ? "" : "s"}
          </span>
        </span>
      </div>
      <div className="map" ref={box} tabIndex={0} role="region" aria-label="Map of payments, scrolls sideways">
        <svg viewBox={`0 0 ${width} ${height}`} style={{ minWidth: width * 0.75, maxWidth: width * 1.15 }}>
          {links.map((l) => {
            const paid = soFar.get(`${l.from}>${l.to}`) ?? 0;
            return (
              <path
                key={`${l.from}>${l.to}`}
                className={paid === 0 ? "off" : picked === null ? "" : l.from === picked || l.to === picked ? "on" : "off"}
                strokeWidth={paid ? Math.min(1.5 + Math.log2(paid), 7).toFixed(1) : 1}
                d={line(l)}
              />
            );
          })}
          {moving.map((e, i) => (
            <circle key={`${e.link}${e.at}${i}`} r="6" {...spot(e.link, (now - e.at) / TRAVEL)} />
          ))}
          {nodes.map((n) => {
            const { x, y } = at.get(n.id)!;
            const kind = n.id === start ? "key" : ranking.includes(n.id) ? "linked" : "";
            const toggle = () => setPicked(picked === n.id ? null : n.id);
            return (
              <g
                key={n.id}
                className={`node ${kind} ${picked === n.id ? "sel" : ""}`}
                role="button"
                tabIndex={0}
                aria-pressed={picked === n.id}
                aria-label={`${called(n.id)}, show payments`}
                onClick={toggle}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    toggle();
                  }
                }}
              >
                <rect x={x} y={y} width={W} height={H} rx="8" />
                <text x={x + W / 2} y={y + 25} textAnchor="middle">
                  {called(n.id)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
      <div aria-live="polite">
        {picked !== null && (
          <ul className="rank">
            {mine.map((l) => (
              <li key={`${l.from}>${l.to}`}>
                <span>
                  {called(l.from)} paid {called(l.to)}
                </span>
                <span className="num">
                  {Object.entries(l.totals)
                    .map(([currency, minor]) => money(minor, currency))
                    .join(", ")}{" "}
                  <span className="soft">
                    in {l.payments} payment{l.payments > 1 ? "s" : ""}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </>
  );
}
