import { OwnerGate } from "../owner-gate";
import { Reader } from "../reader";

export default function Page() {
  return process.env.NEXT_PUBLIC_PJT03_OWNER === "1" ? <OwnerGate /> : <Reader />;
}
