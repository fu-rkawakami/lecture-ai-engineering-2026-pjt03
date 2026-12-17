"use client";

import { useEffect, useState } from "react";
import { Reader } from "./reader";
import { TrialPanel } from "./trial";
import { ProductDesk } from "./products";
import { Operations } from "./operations";
import { login, finish, logout } from "./owner";
import { ownerPreview, request, setPreview } from "./api";
import { Button } from "./ui/button";

type Role = "operator" | "reader" | "trial";

export function OperationsGate() {
  const [role, setRole] = useState<Role>();
  const [early, setEarly] = useState(false);
  const [canSwitch, setCanSwitch] = useState(false);
  const [pilot, setPilot] = useState(false);
  const [products, setProducts] = useState(false);
  const [manage, setManage] = useState(false);
  const [working, setWorking] = useState(false);
  const [status, setStatus] = useState("招待されたアカウントでログインしてください。");
  function end() {
    setPreview(false);
    setEarly(false);
    setCanSwitch(false);
    setPilot(false);
    setRole(undefined);
    setManage(false);
    setProducts(false);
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
        const { role, early } = await request<{ role: Role; early?: boolean }>(
          "/session", AbortSignal.timeout(15000),
        );
        if (!["operator", "reader", "trial"].includes(role) || Date.now() >= until) throw Error();
        setPreview(false);
        if (role === "operator") {
          const live = early === true;
          const stop = live ? await ownerPreview().catch(() => 0) : await ownerPreview();
          const available = stop > Date.now();
          if (available) until = Math.min(until, stop);
          setEarly(live);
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

  const signOut = <Button className="ml-auto" variant="ghost" onClick={end}>ログアウト</Button>;
  const actions = (
    <>
      {role === "operator" && (
        <Button
          variant="ghost"
          onClick={() => {
            if (manage) history.replaceState(null, "", "/");
            setProducts(false);
            setManage(!manage);
            window.scrollTo(0, 0);
          }}
        >
          {manage ? "← 記事一覧へ" : "運営画面へ"}
        </Button>
      )}
      {role === "operator" && manage && early && !pilot && (
        <Button variant="ghost" onClick={() => {
          history.replaceState(null, "", "/");
          setProducts(!products);
          window.scrollTo(0, 0);
        }}>
          {products ? "日次原稿へ" : "製品ニュース"}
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
      {signOut}
    </>
  );
  if (role === "trial" || (role === "operator" && manage)) {
    return (
      <>
        <div className="shell flex flex-wrap items-center gap-2 pt-2 text-sm">{actions}</div>
        {role === "trial" ? <TrialPanel /> : products ? <ProductDesk /> : <Operations early={early} pilot={pilot} />}
      </>
    );
  }
  return <Reader key={pilot ? "archive" : "daily"} actions={actions} pilot={pilot} early={early}
    sampleActions={role === "operator" && early && !pilot ? signOut : undefined} />;
}
