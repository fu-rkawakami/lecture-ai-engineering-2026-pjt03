import type { StoryBody } from "./api";
import { storySections } from "./story-sections-model";

export { storySections };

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
