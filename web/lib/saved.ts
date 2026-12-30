import type { Bank, Page } from "./api";

// The last bank and payments this browser saw. They show at once while newer ones load.
const KEY = "ledgerline-last-2"; // a new name whenever the shape changes
type Last = { token: string; bank?: Bank; pages: Record<string, Page> };

function read(token: string): Last {
  try {
    const last = JSON.parse(localStorage.getItem(KEY) ?? "null");
    if (last?.token === token) return last;
  } catch {
    // Nothing saved, or storage is blocked.
  }
  return { token, pages: {} };
}

function write(last: Last) {
  try {
    localStorage.setItem(KEY, JSON.stringify(last));
  } catch {
    // Only a head start, so the site works without it.
  }
}

export const lastBank = (token: string) => read(token).bank ?? null;
export const lastPage = (token: string, name: string): Page | undefined => read(token).pages[name];
export const keepBank = (token: string, bank: Bank) => write({ ...read(token), bank });
export function keepPage(token: string, name: string, page: Page) {
  const last = read(token);
  write({ ...last, pages: { ...last.pages, [name]: page } });
}
