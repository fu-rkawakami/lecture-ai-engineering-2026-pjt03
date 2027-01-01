import type { components } from "./generated/api";

type Session = components["schemas"]["Session"];
export type ManualRun = { id: string; paused: boolean };

// Every request made for a manual run names the run the screen is showing.
const HEADER = "X-Manual-Run";
let current: string | undefined;
let listener: ((switched: boolean) => void) | undefined;

export const currentRun = () => current;
export function setCurrentRun(id?: string) {
  current = id;
}
export function runHeaders(): Record<string, string> {
  return current ? { [HEADER]: current } : {};
}

// The generated type leaves these fields optional, so check them together here.
// undefined: normal delivery or a server without run IDs. null: no manual run.
export function parseManualRun(session: Session): ManualRun | null | undefined {
  const { role, run_id: id, paused, shared_daily, manual_day, manual_now, private_features } = session;
  if (id === undefined) {
    if (paused !== undefined) throw Error();
    return undefined;
  }
  if (role !== "operator") throw Error();
  if (id === null) {
    if (Object.keys(session).length !== 2) throw Error();
    return null;
  }
  if (typeof id !== "string" || !/^[a-f0-9]{32}$/.test(id) || typeof paused !== "boolean" ||
      shared_daily !== true || private_features !== true ||
      typeof manual_day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(manual_day) ||
      typeof manual_now !== "string" || !Number.isFinite(Date.parse(manual_now))) throw Error();
  return { id, paused };
}

export function onRunConflict(next?: (switched: boolean) => void) {
  listener = next;
}

// A conflict may mean that the run was switched or paused. Ignore late replies
// to requests that named a run this screen has already left.
export function reportConflict(sent: Record<string, string>, status: number, code?: unknown) {
  if (status !== 409 || sent[HEADER] !== current) return;
  const switched = code === "RUN_CHANGED";
  if (switched || current) listener?.(switched);
}
