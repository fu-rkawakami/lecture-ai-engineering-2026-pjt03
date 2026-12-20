function buildPageItems(page: number, pages: number): (number | "ellipsis")[] {
  if (pages <= 7) {
    return Array.from({ length: pages }, (_, i) => i + 1);
  }

  const anchors = Array.from(
    new Set([1, page - 1, page, page + 1, pages].filter((n) => n >= 1 && n <= pages))
  ).sort((a, b) => a - b);

  const items: (number | "ellipsis")[] = [];
  for (let i = 0; i < anchors.length; i++) {
    const n = anchors[i];
    const prev = anchors[i - 1];
    if (prev !== undefined) {
      if (n - prev === 2) {
        items.push(prev + 1);
      } else if (n - prev > 2) {
        items.push("ellipsis");
      }
    }
    items.push(n);
  }

  return items;
}

export function Pager({
  page,
  pages,
  onPage,
  label = "記事のページ送り",
}: {
  label?: string;
  page: number;
  pages: number;
  onPage: (n: number) => void;
}) {
  if (pages <= 1) {
    return null;
  }

  const current = Math.min(Math.max(1, page), pages);
  const items = buildPageItems(current, pages);

  return (
    <nav aria-label={label} className="pager">
      <button
        type="button"
        disabled={current <= 1}
        onClick={() => onPage(current - 1)}
      >
        前へ
      </button>
      {items.map((item, index) =>
        item === "ellipsis" ? (
          <span key={`ellipsis-${index}`} aria-hidden="true">
            …
          </span>
        ) : (
          <button
            key={item}
            type="button"
            aria-label={`${item}ページ目`}
            aria-current={item === current ? "page" : undefined}
            onClick={() => onPage(item)}
          >
            {item}
          </button>
        )
      )}
      <span className="page-position">
        {current} / {pages}
      </span>
      <button
        type="button"
        disabled={current >= pages}
        onClick={() => onPage(current + 1)}
      >
        次へ
      </button>
    </nav>
  );
}
