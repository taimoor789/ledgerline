// Lines like a banknote's, different for every seed.
export function engraving(seed: string, lines: number): string[] {
  let h = 7;
  for (const c of seed) h = (h * 31 + c.charCodeAt(0)) % 9973;
  const f1 = 1.2 + (h % 7) / 5;
  const f2 = 0.5 + (h % 5) / 6;
  return Array.from({ length: lines }, (_, i) => {
    const p = i / lines;
    const points = [];
    for (let x = -10; x <= 410; x += 7) {
      const t = (x / 400) * Math.PI * 2;
      const wave = 62 * Math.sin(t * f1 + p * 2.6 + h) * Math.cos(t * f2 + p * 1.4);
      points.push(`${x} ${(125 + wave + (p - 0.5) * 95).toFixed(1)}`);
    }
    return `M${points.join("L")}`;
  });
}
