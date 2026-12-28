"use client";

import { useEffect, useRef, useState } from "react";

import type { Edge } from "@/lib/api";
import { money } from "@/lib/format";
import { type Link, overview } from "@/lib/graph";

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
  const { nodes, links } = overview(start, edges, ranking);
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
  const line = (l: Link) => {
    const a = at.get(l.from)!;
    const b = at.get(l.to)!;
    const x1 = a.x + W;
    const middle = (x1 + b.x) / 2;
    return `M${x1} ${a.y + H / 2}C${middle} ${a.y + H / 2} ${middle} ${b.y + H / 2} ${b.x} ${b.y + H / 2}`;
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
        Money moves left to right. Shaded accounts look most connected. Select one to see its payments.
      </p>
      <div className="map" ref={box} tabIndex={0} role="region" aria-label="Map of payments, scrolls sideways">
        <svg viewBox={`0 0 ${width} ${height}`} style={{ minWidth: width * 0.75, maxWidth: width * 1.15 }}>
          {links.map((l) => (
            <path
              key={`${l.from}>${l.to}`}
              className={picked === null ? "" : l.from === picked || l.to === picked ? "on" : "off"}
              strokeWidth={Math.min(1.5 + Math.log2(l.payments), 7).toFixed(1)}
              d={line(l)}
            />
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
