import { OperationsGate } from "../operations-gate";
import { OwnerGate } from "../owner-gate";
import { Reader } from "../reader";

export default function Page() {
  if (process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1") return <OperationsGate />;
  return process.env.NEXT_PUBLIC_PJT03_OWNER === "1" ? <OwnerGate /> : <Reader />;
}
