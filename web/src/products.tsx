"use client";

import type { StoryBody } from "./api";
import { Failure, type Index, type Result as Feedback } from "./api";
import { ArticleLayout, Learning } from "./article";
import { Quiz } from "./quiz";
import type { Saved } from "./meta";
import { productCard, type ProductCardInput } from "./product-feed";
import { admin } from "./operations";

type Notes = { rationale: string; answer: [Index, Index]; conditions: Feedback["solution"]["conditions"] };
type Lesson = { explanation: string; focus: string; discussion: string };
type Result = Notes & Lesson & { choice: boolean; reason: boolean };
type Item = {
  id: string; name: string; date: string; route: string; primary: ProductCardInput["primary"];
  sources: Record<string, string>;
  article: { title: string; summary: string } & Partial<Lesson & StoryBody>;
  q: { situation: string; choices: string[]; reasons: string[] } & Partial<Notes>;
};
export type Feature = Item & ProductCardInput & { body?: StoryBody };

export function ProductDetail({ item, version, back, saved, reload, next }: {
  next?: React.ReactNode;
  item: Feature; version: number; saved: Saved; back: () => void; reload: () => void;
}) {
  const card = productCard(item);
  const sources = Object.entries(item.sources).map(([issuer, url]) => ({ issuer, url }));
  async function submitAnswer(choice: Index, reason: Index, signal: AbortSignal) {
    try {
      const grade = await admin<Result>("products/answer", { id: item.id, version, choice, reason }, signal);
      return {
        correct: grade.choice && grade.reason,
        choice_correct: grade.choice,
        reason_correct: grade.reason,
        solution: {
          choice: grade.answer[0], reason: grade.answer[1],
          rationale: grade.rationale, conditions: grade.conditions,
        },
        commentary: {
          explanation: grade.explanation, focus: grade.focus, discussion: grade.discussion,
        },
      };
    } catch (e) {
      if (typeof e === "number") throw new Failure(e, "PRODUCT_UNAVAILABLE");
      throw e;
    }
  }
  return (
    <ArticleLayout canJump next={next} body={item.body} card={card} sources={sources} saved={saved} back={back} announcement={item.date} daily>
      <Learning card={card}>
        <Quiz key={item.id + version} challenge={item.q} submitAnswer={submitAnswer} reload={reload} />
      </Learning>
    </ArticleLayout>
  );
}
