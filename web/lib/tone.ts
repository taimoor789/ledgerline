const TONES = ["", "plum", "ochre", "moss", "rust", "indigo"];

export const nextTone = (tone: string) => TONES[(TONES.indexOf(tone) + 1) % TONES.length];

// Every customer on screen gets a color of their own: the one their name picks, or the next free one.
export function tones(names: string[]): string[] {
  const taken = new Set<string>();
  return names.map((name) => {
    let tone = TONES[[...name].reduce((sum, c) => sum + c.codePointAt(0)!, 0) % TONES.length];
    if (taken.size < TONES.length) while (taken.has(tone)) tone = nextTone(tone);
    taken.add(tone);
    return tone;
  });
}
