import type { StoryBody } from "./api";

const headings = [
  ["detail", "詳しい内容"],
  ["example", "活用のイメージ"],
  ["significance", "注目する理由と注意点"],
] as const;

export function StorySections({ body }: { body?: Partial<StoryBody> }) {
  if (!body?.detail || !body.example || !body.significance) return null;
  return (
    <div className="story-body">
      {headings.map(([key, heading]) => (
        <section key={key}>
          <h2>{heading}{key === "example" && <span>架空の例</span>}</h2>
          <p>{body[key]}</p>
        </section>
      ))}
    </div>
  );
}
