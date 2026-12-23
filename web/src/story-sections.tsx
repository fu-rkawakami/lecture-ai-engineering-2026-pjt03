import type { StoryBody } from "./api";

const headings = [
  ["detail", "詳しい内容"],
  ["example", "活用のイメージ"],
  ["significance", "注目する理由と注意点"],
] as const;

export function storySections(body?: Partial<StoryBody>) {
  if (!body?.detail || !body.example || !body.significance) return [];
  return headings.map(([key, heading]) => ({ key, heading, text: body[key] }));
}

export function StorySections({ body }: { body?: Partial<StoryBody> }) {
  const sections = storySections(body);
  if (!sections.length) return null;
  return (
    <div className="story-body">
      {sections.map(({ key, heading, text }) => (
        <section key={key}>
          <h2>{heading}{key === "example" && <span>架空の例</span>}</h2>
          <p>{text}</p>
        </section>
      ))}
    </div>
  );
}
