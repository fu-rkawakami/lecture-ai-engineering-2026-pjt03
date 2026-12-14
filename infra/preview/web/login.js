(() => {
  "use strict";
  const {login, client, api} = document.documentElement.dataset;
  const callback = location.origin + "/";
  const key = "pjt03.signin";
  const gate = document.querySelector("#gate");
  const open = document.querySelector("#login");
  const status = document.querySelector("#status");
  const viewer = document.querySelector("#viewer");
  const frame = document.querySelector("iframe");
  const retry = "認証を確認できませんでした。もう一度ログインしてください。";
  const expired = "閲覧時間が終了しました。続けるにはログインしてください。";
  const encode = bytes => btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  const random = () => encode(crypto.getRandomValues(new Uint8Array(32)));
  let access = "", deadline = 0, timer, request;

  function close(message) {
    request?.abort();
    clearTimeout(timer);
    access = "";
    deadline = 0;
    frame.removeAttribute("srcdoc");
    viewer.hidden = true;
    gate.hidden = false;
    open.disabled = false;
    status.textContent = message;
  }

  open.addEventListener("click", async () => {
    open.disabled = true;
    try {
      const state = random(), verifier = random();
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
      sessionStorage.setItem(key, JSON.stringify({state, verifier, started:Date.now()}));
      const params = new URLSearchParams({
        response_type:"code", client_id:client, scope:"openid", redirect_uri:callback,
        code_challenge_method:"S256", code_challenge:encode(new Uint8Array(digest)), state
      });
      location.assign(login + "/oauth2/authorize?" + params);
    } catch {
      close("ブラウザの設定を確認し、同じタブでもう一度お試しください。");
    }
  });

  async function show(name) {
    if (!access || Date.now() >= deadline) return close(expired);
    request?.abort();
    const current = request = new AbortController();
    try {
      const result = await fetch(api + "/preview/" + name, {
        headers:{Authorization:"Bearer " + access}, credentials:"omit", redirect:"error",
        cache:"no-store", signal:AbortSignal.any([current.signal, AbortSignal.timeout(15000)])
      });
      if (!result.ok) throw new Error();
      const html = await result.text();
      if (current.signal.aborted) return;
      if (!access || Date.now() >= deadline) return close(expired);
      frame.srcdoc = html;
      gate.hidden = true;
      viewer.hidden = false;
    } catch {
      if (!current.signal.aborted) close("デモを開けませんでした。時間をおいて再度ログインしてください。");
    }
  }

  async function finish() {
    const params = new URLSearchParams(location.search);
    history.replaceState(null, "", callback);
    if (!params.has("code") && !params.has("error")) {
      open.disabled = false;
      return;
    }
    status.textContent = "ログインを確認しています…";
    try {
      const pending = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      const {state, verifier, started} = JSON.parse(pending);
      const age = Date.now() - started;
      if (params.has("error") || !params.get("code") || params.getAll("code").length !== 1 ||
          params.getAll("state").length !== 1 || !state || state !== params.get("state") ||
          !verifier || !Number.isFinite(age) || age < 0 || age >= 600000) throw new Error();
      const sent = Date.now();
      const result = await fetch(login + "/oauth2/token", {
        method:"POST", credentials:"omit", cache:"no-store", redirect:"error",
        signal:AbortSignal.timeout(15000),
        body:new URLSearchParams({grant_type:"authorization_code", client_id:client,
          redirect_uri:callback, code:params.get("code"), code_verifier:verifier})
      });
      if (!result.ok) throw new Error();
      // Keep only the access token, and only for the lifetime of this document.
      const {access_token, expires_in, token_type} = await result.json();
      if (typeof access_token !== "string" || !access_token || token_type !== "Bearer" ||
          !Number.isInteger(expires_in) || expires_in <= 0) throw new Error();
      access = access_token;
      deadline = sent + Math.min(expires_in, 900) * 1000;
      timer = setTimeout(() => close(expired), deadline - Date.now());
      await show("index");
    } catch {
      close(retry);
    }
  }

  window.addEventListener("message", event => {
    if (!access || viewer.hidden || event.source !== frame.contentWindow ||
        event.origin !== "null" || !["index","sources"].includes(event.data)) return;
    show(event.data);
  });
  document.querySelector("#logout").addEventListener("click", () => {
    close("ログアウトしました。");
    location.replace(login + "/logout?" + new URLSearchParams({client_id:client, logout_uri:callback}));
  });
  window.addEventListener("pagehide", () => close("もう一度ログインしてください。"));
  document.addEventListener("visibilitychange", () => {
    if (access && Date.now() >= deadline) close(expired);
  });
  finish();
})();
