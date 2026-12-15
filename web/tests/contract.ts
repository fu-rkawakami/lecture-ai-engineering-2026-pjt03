// Compile only. Exercising the generated types requires no browser or real credentials.
import type { operations } from "../src/generated/api";

type Detail = operations["getNews"]["responses"][200]["content"]["application/json"];
type Submission = operations["answerQuestion"]["requestBody"]["content"]["application/json"];
type Result = operations["answerQuestion"]["responses"][200]["content"]["application/json"];
type Step = operations["getTrial"]["responses"][200]["content"]["application/json"];
type EventInput = operations["recordEvent"]["requestBody"]["content"]["application/json"];

declare const entry: Detail;
declare const step: Step;
declare const result: Result;

if (entry.kind === "exercise") {
  const input: Submission = {
    entry_id: entry.article.entry_id,
    entry_version: entry.article.entry_version,
    question_version: entry.question.question_version,
    operation_id: entry.operation.operation_id,
    choice: 0,
    reason: 2,
  };
  // @ts-expect-error Indices follow the presentation order and start at zero.
  input.choice = 3;
  // @ts-expect-error The explanation must wait until grading.
  entry.commentary;
  // @ts-expect-error Only the response to an answer contains a solution.
  entry.question.solution;
  entry.question.challenge.choices[result.solution.choice];
} else if (entry.kind === "read_only") {
  // @ts-expect-error A monitor never receives an operation ID.
  entry.operation;
} else if (entry.kind === "pending") {
  // @ts-expect-error A revised question is not a question-free article.
  entry.commentary;
  // @ts-expect-error The question is not approved for publication.
  entry.question;
} else {
  entry.commentary.explanation;
}

if (entry.record_events) {
  const event: EventInput = {
    entry_id: entry.article.entry_id,
    event_token: entry.event_token,
    kind: "detail",
  };
  // @ts-expect-error Attribution is bound to the detail, not reported by the browser.
  event.via = "fake";
} else {
  // @ts-expect-error The monitor and review sessions cannot record views.
  entry.event_token;
}

if (step.kind === "delayed") {
  // @ts-expect-error No result during the seven-day assessment.
  step.solution;
}
