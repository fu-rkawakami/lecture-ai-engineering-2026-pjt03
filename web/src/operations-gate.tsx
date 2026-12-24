"use client";

import { useEffect, useState } from "react";
import { Reader } from "./reader";
import { TrialPanel } from "./trial";
import { Operations } from "./operations";
import { login, finish, logout } from "./owner";
import { ownerPreview, request, setPreview } from "./api";
import { Button } from "./ui/button";

type Role = "operator" | "reader" | "trial";

export function OperationsGate() {
  const [role, setRole] = useState<Role>();
  const [privateFeatures, setPrivateFeatures] = useState(false);
  const [canSwitch, setCanSwitch] = useState(false);
  const [sharedDaily, setSharedDaily] = useState(false);
  const [manualDay, setManualDay] = useState<string>();
  const [pilot, setPilot] = useState(false);
  const [manage, setManage] = useState(false);
  const [working, setWorking] = useState(false);
  const [status, setStatus] = useState("招待されたアカウントでログインしてください。");
  function end(explicit = false) {
    setPreview(false);
    setPrivateFeatures(false);
    setManualDay(undefined);
    setSharedDaily(false);
    setCanSwitch(false);
    setPilot(false);
    setRole(undefined);
    setManage(false);
    setWorking(true);
    setStatus("ログアウトしています…");
    void logout(explicit);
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
        const { role, private_features, manual_day, shared_daily } = await request<{
          role: Role; private_features?: boolean; manual_day?: string; shared_daily?: boolean;
        }>(
          "/session", AbortSignal.timeout(15000),
        );
        if (!["operator", "reader", "trial"].includes(role) || Date.now() >= until) throw Error();
        setPreview(false);
        if (role === "operator") {
          const live = private_features === true;
          if (shared_daily && (!manual_day || !live)) throw Error();
          setSharedDaily(shared_daily === true);
          setManualDay(manual_day);
          const stop = manual_day ? 0 : live ? await ownerPreview().catch(() => 0) : await ownerPreview();
          const available = stop > Date.now();
          if (available) until = Math.min(until, stop);
          setPrivateFeatures(live);
          setCanSwitch(live && available);
          setPreview(!live && available);
          setPilot(!live && available);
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
      {!manage && canSwitch && (
        <Button
          variant="ghost"
          onClick={() => {
            history.replaceState(null, "", "/");
            setPreview(!pilot);
            setPilot(!pilot);
            window.scrollTo(0, 0);
          }}
        >
          {pilot ? "日次記事へ" : "過去の原稿へ"}
        </Button>
      )}
      <Button className="ml-auto" variant="ghost" onClick={() => end(true)}>
        ログアウト
      </Button>
    </>
  );
  if (role === "operator" && manage) {
    return <Operations sharedDaily={sharedDaily} privateFeatures={privateFeatures} pilot={pilot} actions={actions} />;
  }
  if (role === "trial") {
    return (
      <>
        <div className="shell flex flex-wrap items-center gap-2 pt-2 text-sm">{actions}</div>
        <TrialPanel />
      </>
    );
  }
  return <Reader sharedDaily={sharedDaily} manualDay={manualDay} key={pilot ? "archive" : "daily"} actions={actions} pilot={pilot} operator={role === "operator"} />;
}
