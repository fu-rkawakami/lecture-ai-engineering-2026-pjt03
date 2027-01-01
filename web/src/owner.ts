import { runHeaders, setCurrentRun } from "./manual-run";
import { clearPending } from "./pending-answer";
// The access token never enters the URL, browser storage, or the local build.
let access = "";
export function ownerHeaders(): Record<string, string> {
  return { ...sessionHeaders(), ...runHeaders() };
}
// Only GET /session is read without naming a run.
export function sessionHeaders(): Record<string, string> {
  return process.env.NEXT_PUBLIC_PJT03_OWNER === "1" || process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1"
    ? { Authorization: "Bearer " + access }
    : { "X-PJT03-Reader": "local" };
}
type Settings = { login: string; client: string };
const key = "pjt03.owner";
const encode = (bytes: Uint8Array) =>
  btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
const random = () => encode(crypto.getRandomValues(new Uint8Array(32)));

async function config(): Promise<Settings> {
  const r = await fetch("/owner.json", { redirect: "error", cache: "no-store", credentials: "omit" });
  if (!r.ok) throw Error();
  return r.json();
}
export async function login() {
  const { login, client } = await config();
  const state = random(),
    verifier = random();
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const params = new URLSearchParams(location.search);
  const entry = params.get("entry");
  const via = params.get("via");
  const target =
    process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1" &&
    entry &&
    /^(?:product-)?[a-f0-9]{64}$/.test(entry) &&
    params.getAll("entry").length === 1
      ? { entry, via }
      : null;
  sessionStorage.setItem(key, JSON.stringify({ state, verifier, at: Date.now(), target }));
  location.assign(
    login +
      "/oauth2/authorize?" +
      new URLSearchParams({
        response_type: "code",
        scope: "openid",
        client_id: client,
        redirect_uri: location.origin + "/",
        code_challenge: encode(new Uint8Array(hash)),
        code_challenge_method: "S256",
        state,
      }),
  );
}
export async function finish() {
  const params = new URLSearchParams(location.search);
  const redirect_uri = location.origin + "/";
  history.replaceState(history.state, "", redirect_uri);
  const pending = sessionStorage.getItem(key);
  sessionStorage.removeItem(key);
  const { state, verifier, at, target } = JSON.parse(pending || "{}");
  const code = params.get("code");
  if (
    !code ||
    !state ||
    !verifier ||
    state !== params.get("state") ||
    params.has("error") ||
    params.getAll("code").length !== 1 ||
    params.getAll("state").length !== 1 ||
    !Number.isFinite(at) ||
    at > Date.now() ||
    Date.now() - at >= 600000
  )
    throw Error();
  const { login, client } = await config();
  const sent = Date.now();
  const response = await fetch(login + "/oauth2/token", {
    method: "POST",
    redirect: "error",
    cache: "no-store",
    credentials: "omit",
    signal: AbortSignal.timeout(15000),
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: client,
      redirect_uri,
      code,
      code_verifier: verifier,
    }),
  });
  if (!response.ok) throw Error();
  const token = await response.json();
  if (
    !token.access_token ||
    token.token_type !== "Bearer" ||
    !Number.isInteger(token.expires_in) ||
    token.expires_in <= 0
  )
    throw Error();
  access = token.access_token;
  if (target && /^(?:product-)?[a-f0-9]{64}$/.test(target.entry)) {
    const url = new URL(redirect_uri);
    url.searchParams.set("entry", target.entry);
    if (target.via && /^[a-zA-Z0-9_-]{1,128}$/.test(target.via)) url.searchParams.set("via", target.via);
    history.replaceState(null, "", url);
  }
  return sent + Math.min(token.expires_in, 900) * 1000;
}
export async function logout(explicit = true) {
  if (explicit) clearPending();
  access = "";
  setCurrentRun();
  try {
    const { login, client } = await config();
    location.replace(
      login + "/logout?" + new URLSearchParams({ client_id: client, logout_uri: location.origin + "/" }),
    );
  } catch {
    location.replace("/");
  }
}
