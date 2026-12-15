"use client";

import { useEffect, useState } from "react";
import { Reader } from "./reader";
import { TrialPanel } from "./trial";
import { Operations } from "./operations";
import { login, finish, logout } from "./owner";
import { clearPreview, ownerPreview, request } from "./api";
import { Button } from "./ui/button";

type Role = "operator" | "reader" | "trial";

export function OperationsGate() {
  const [role, setRole] = useState<Role>();
  const [pilot, setPilot] = useState(false);
  const [manage, setManage] = useState(false);
  const [working, setWorking] = useState(false);
  const [status, setStatus] = useState("招待されたアカウントでログインしてください。");
  function end() {
    clearPreview();
    setPilot(false);
    setRole(undefined);
    setManage(false);
    setWorking(true);
    setStatus("ログアウトしています…");
    void logout();
  }
  function failed() {
    setWorking(false);
    setStatus("ログインできませんでした。もう一度お試しください。");
  }

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (!params.has("code") && !params.has("error")) return;
    setStatus("利用権限を確認しています…");
    setWorking(true);
    finish()
      .then(async (until) => {
        const { role } = await request<{ role: Role }>("/session", AbortSignal.timeout(15000));
        if (!["operator", "reader", "trial"].includes(role) || Date.now() >= until) throw Error();
        clearPreview();
        if (role === "operator") {
          const stop = await ownerPreview();
          if (stop) until = Math.min(until, stop);
          setPilot(Boolean(stop));
        }
        if (Date.now() >= until) throw Error();
        setTimeout(end, until - Date.now());
        document.addEventListener("visibilitychange", () => {
          if (Date.now() >= until) end();
        });
        window.addEventListener("pageshow", (e) => {
          if (e.persisted) end();
        });
        setRole(role);
        setWorking(false);
      })
      .catch(failed);
  }, []);

  if (!role)
    return (
      <main className="shell max-w-xl mt-[18vh]">
        <h1 className="border-y-2 py-3 text-5xl font-serif font-bold tracking-tight" lang="en">
          AIE Journal
        </h1>
        <p className="my-7" role="status">
          {status}
        </p>
        <Button
          disabled={working}
          onClick={() => {
            setWorking(true);
            void login().catch(failed);
          }}
        >
          ログイン →
        </Button>
      </main>
    );

  const actions = (
    <>
      {role === "operator" && (
        <Button
          variant="ghost"
          onClick={() => {
            if (manage) history.replaceState(null, "", "/");
            setManage(!manage);
            window.scrollTo(0, 0);
          }}
        >
          {manage ? "← 記事一覧へ" : "運営画面へ"}
        </Button>
      )}
      <Button className="ml-auto" variant="ghost" onClick={end}>
        ログアウト
      </Button>
    </>
  );
  if (role === "trial" || (role === "operator" && manage)) {
    return (
      <>
        <div className="shell flex items-center gap-3 pt-2 text-sm">{actions}</div>
        {role === "trial" ? <TrialPanel /> : <Operations />}
      </>
    );
  }
  return <Reader actions={actions} pilot={pilot} />;
}
