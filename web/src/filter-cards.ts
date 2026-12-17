import type { Card, Filter } from "./api";

const normalize = (s: string) => s.normalize("NFKC").toLowerCase();

/** Apply the journal filters to cards outside the paginated news API. */
export function filterCards(cards: Card[], filters: Filter): Card[] {
  const query = normalize(filters.q?.trim() ?? "");
  const lecture = filters.lecture_no;
  return cards.filter(card =>
    (lecture === undefined || lecture === card.primary || card.related.includes(lecture)) &&
    (!filters.since || card.date >= filters.since) &&
    (!filters.through || card.date <= filters.through) &&
    (!query || normalize(card.title).includes(query) || normalize(card.summary).includes(query))
  );
}
