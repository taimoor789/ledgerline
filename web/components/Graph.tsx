"use client";

import { useEffect, useRef, useState } from "react";

import type { Edge } from "@/lib/api";
import { money } from "@/lib/format";
import { type Link, layout } from "@/lib/graph";

const W = 118;
const H = 28;
const GAP_X = 64;
const GAP_Y = 14;

export function Graph({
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
  const { nodes, links } = layout(start, edges);
  const columns = [...new Set(nodes.map((n) => n.column))].sort((a, b) => a - b);
  const tallest = Math.max(...columns.map((c) => nodes.filter((n) => n.column === c).length));
  const width = columns.length * (W + GAP_X) - GAP_X + 8;
  const height = tallest * (H + GAP_Y) - GAP_Y + 48;
  const at = new Map(
    nodes.map((n) => {
      const inColumn = nodes.filter((m) => m.column === n.column).length;
      const top = (height - (inColumn * (H + GAP_Y) - GAP_Y)) / 2;
      return [n.id, { x: 4 + columns.indexOf(n.column) * (W + GAP_X), y: top + n.row * (H + GAP_Y) }];
    }),
  );
  const path = (l: Link) => {
    const a = at.get(l.from)!;
    const b = at.get(l.to)!;
    const y1 = a.y + H / 2;
    const y2 = b.y + H / 2;
    if (b.x > a.x) {
      const x1 = a.x + W;
      const bend = (b.x - x1) / 2;
      return `M${x1},${y1} C${x1 + bend},${y1} ${b.x - bend},${y2} ${b.x - 2},${y2}`;
    }
    // Backwards, or within a column: loop underneath.
    const x1 = a.x + W / 2;
    const x2 = b.x + W / 2 + (a.x === b.x ? 20 : 0);
    const low = Math.max(a.y, b.y) + H + 18;
    return `M${x1},${a.y + H} C${x1},${low} ${x2},${low} ${x2},${b.y + H + 2}`;
  };
  const box = useRef<HTMLDivElement>(null);
  const startX = at.get(start)!.x;
  useEffect(() => {
    // Open on the chosen account, with room to see who paid it.
    if (box.current) box.current.scrollLeft = startX - box.current.clientWidth / 3;
  }, [startX]);
  const mine = links.filter((l) => l.from === picked || l.to === picked);
  const total = (l: Link) =>
    Object.entries(l.totals)
      .map(([currency, minor]) => money(minor, currency))
      .join(" and ");
  return (
    <>
      <p className="muted small">
        Money moves left to right. The dark box is the account you picked, and red ones are in the
        ranking. Select a box to see its payments.
      </p>
      <div className="graph" ref={box} tabIndex={0} role="region" aria-label="Money flow, scrolls sideways">
        <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
          <defs>
            <marker id="tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto" markerUnits="userSpaceOnUse">
              <path d="M0,0 L8,4 L0,8 z" fill="#5f7566" />
            </marker>
          </defs>
          {links.map((l) => {
            const on = l.from === picked || l.to === picked;
            return (
              <path
                key={`${l.from}>${l.to}`}
                className={`edge ${picked === null ? "" : on ? "on" : "off"}`}
                d={path(l)}
                markerEnd="url(#tip)"
              />
            );
          })}
          {nodes.map((n) => {
            const p = at.get(n.id)!;
            const rank = ranking.indexOf(n.id) + 1;
            const kind = n.id === start ? "start" : rank ? "top" : "";
            const toggle = () => setPicked(picked === n.id ? null : n.id);
            return (
              <g
                key={n.id}
                className={`node ${kind} ${picked === n.id ? "picked" : ""}`}
                transform={`translate(${p.x},${p.y})`}
                role="button"
                tabIndex={0}
                aria-pressed={picked === n.id}
                aria-label={`Account ${name(n.id)}${rank ? `, ranked ${rank}` : ""}`}
                onClick={toggle}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    toggle();
                  }
                }}
              >
                <rect width={W} height={H} rx="3" />
                <text x={W / 2} y={H / 2 + 4} textAnchor="middle">
                  {name(n.id)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
      <div aria-live="polite">
        {picked !== null && (
          <ul className="findings small">
            {mine.map((l) => (
              <li key={`${l.from}>${l.to}`}>
                <span className="mono">{name(l.from)}</span> paid{" "}
                <span className="mono">{name(l.to)}</span> {total(l)}
                {l.payments > 1 ? ` in ${l.payments} payments` : ""}
              </li>
            ))}
          </ul>
        )}
      </div>
    </>
  );
}
