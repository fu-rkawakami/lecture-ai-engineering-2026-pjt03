import type { Card, Filter } from "./api";

export type ProductCardInput = {
  id: string;
  listed: string;
  primary: Card["primary"];
  article: { title: string; summary: string };
};

const norm = (s: string) => s.normalize("NFKC").toLowerCase();

export function productCard(item: ProductCardInput): Card {
  return {
    entry_id: `product-${item.id}`,
    entry_version: item.id,
    title: item.article.title,
    summary: item.article.summary,
    date: item.listed,
    primary: item.primary,
    related: [],
  };
}

export function mergeCards(
  papers: Card[],
  products: ProductCardInput[],
  filters: Filter,
): Card[] {
  const q = filters.q ? norm(filters.q.trim()) : "";
  const matchedProducts = products.map(productCard).filter((card) => {
    if (filters.lecture_no !== undefined && card.primary !== filters.lecture_no) {
      return false;
    }
    if (filters.since && card.date < filters.since) return false;
    if (filters.through && card.date > filters.through) return false;
    if (q && !norm(card.title).includes(q) && !norm(card.summary).includes(q)) {
      return false;
    }
    return true;
  });

  const byDay = new Map<string, { products: Card[]; papers: Card[] }>();
  const bucket = (day: string) => {
    let entry = byDay.get(day);
    if (!entry) {
      entry = { products: [], papers: [] };
      byDay.set(day, entry);
    }
    return entry;
  };

  for (const card of matchedProducts) bucket(card.date).products.push(card);
  for (const card of papers) bucket(card.date).papers.push(card);

  const days = [...byDay.keys()].sort().reverse();
  const out: Card[] = [];

  for (const day of days) {
    const { products: prods, papers: paps } = byDay.get(day)!;
    const len = Math.max(prods.length, paps.length);
    for (let i = 0; i < len; i++) {
      if (i < prods.length) out.push(prods[i]);
      if (i < paps.length) out.push(paps[i]);
    }
  }

  return out;
}
