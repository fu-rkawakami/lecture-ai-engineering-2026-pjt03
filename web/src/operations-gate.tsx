"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Reader } from "./reader";
import { TrialPanel } from "./trial";
import { Operations } from "./operations";
import { login, finish, logout } from "./owner";
import { ownerPreview, request, setPreview } from "./api";
import { currentRun, onRunConflict, parseManualRun, setCurrentRun } from "./manual-run";
import { clearPending } from "./pending-answer";
import type { components } from "./generated/api";
import { Button } from "./ui/button";

type Session = components["schemas"]["Session"];
type Role = Session["role"];

// "open" shows the articles or the desk. Every other state replaces them with a notice.
const runNotices = {
  checking: ["手動運転の状態を確認しています", "前の運転の内容は閉じました。"],
  switched: ["手動運転が切り替わりました", "前の運転の内容は閉じました。送信した操作は、切替後の運転には反映されません。"],
  paused: ["停止中", "手動運転は停止中です。停止している間は、記事と原稿を読み込めません。"],
  none: ["手動運転は開始されていません", "運転を開始すると、ここから記事と原稿を確認できます。"],
  unknown: ["手動運転の状態を確認できません", "もう一度確認するか、ログインし直してください。"],
} as const;
type RunState = "open" | keyof typeof runNotices;

async function loadSession() {
  const session = await request<Session>("/session", AbortSignal.timeout(15000));
  return { session, run: parseManualRun(session) };
}

export function OperationsGate() {
  const [role, setRole] = useState<Role>();
  const [privateFeatures, setPrivateFeatures] = useState(false);
  const [canSwitch, setCanSwitch] = useState(false);
  const [sharedDaily, setSharedDaily] = useState(false);
  const [manualDay, setManualDay] = useState<string>();
  const [pilot, setPilot] = useState(false);
  const [manage, setManage] = useState(false);
  const [working, setWorking] = useState(false);
  const [runState, setRunState] = useState<RunState>("open");
  // Keep the page of the same run behind the pause notice, including unsaved edits.
  const [kept, setKept] = useState(false);
  const [checkNote, setCheckNote] = useState("");
  const checks = useRef(0);
  const found = useRef<string>(undefined);
  // An earlier run was closed and its successor has not been opened yet.
  const left = useRef(false);
  const page = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState("招待されたアカウントでログインしてください。");
  function enter(session: Session, run: ReturnType<typeof parseManualRun>) {
    found.current = run?.id;
    setSharedDaily(session.shared_daily === true);
    setManualDay(session.manual_day);
    setPrivateFeatures(session.role === "operator" && session.private_features === true);
  }
  // Requests name a run only once its page opens, so a late one cannot read it early.
  function open() {
    left.current = false;
    setCurrentRun(found.current);
    setKept(true);
    setRunState("open");
  }
  async function checkRun(switched: boolean) {
    const turn = ++checks.current;
    const close = () => {
      left.current = true;
      flushSync(() => {
        setKept(false);
        setRunState("checking");
      });
      setCurrentRun();
      clearPending();
      history.replaceState(null, "", "/");
    };
    if (switched) close();
    setCheckNote("確認しています…");
    try {
      const { session, run } = await loadSession();
      if (turn !== checks.current) return;
      // This screen cannot move to normal delivery without a new login.
      if (run === undefined) throw Error();
      const prior = currentRun();
      if (prior && prior !== run?.id) close();
      enter(session, run);
      if (!run || run.paused) setRunState(run ? "paused" : "none");
      else if (left.current) setRunState("switched");
      else open();
      setCheckNote("");
    } catch {
      if (turn !== checks.current) return;
      if (switched) setRunState("unknown");
      setCheckNote("状態を確認できませんでした。");
    }
  }
  // A closed page may still have a request on the way. Its conflict needs no new check.
  useEffect(() => {
    if (runState !== "open") return;
    onRunConflict(switched => void checkRun(switched));
    return () => onRunConflict();
  }, [runState]);
  // A modal dialog blocks the whole window even while its page is hidden.
  useLayoutEffect(() => {
    if (runState !== "paused") return;
    for (const dialog of page.current?.querySelectorAll<HTMLDialogElement>("dialog[open]") ?? []) {
      dialog.dispatchEvent(new Event("cancel", { cancelable: true }));
      dialog.close();
    }
  }, [runState]);
  function end(explicit = false) {
    checks.current++;
    setKept(false);
    setRunState("open");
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
        const { session, run } = await loadSession();
        const { role, private_features, manual_day, shared_daily } = session;
        if (!["operator", "reader", "trial"].includes(role) || Date.now() >= until) throw Error();
        setPreview(false);
        enter(session, run);
        if (run === null || run?.paused) setRunState(run ? "paused" : "none");
        else open();
        if (role === "operator" && run !== null) {
          const live = private_features === true;
          if (shared_daily && (!manual_day || !live)) throw Error();
          const stop = manual_day ? 0 : live ? await ownerPreview().catch(() => 0) : await ownerPreview();
          const available = stop > Date.now();
          if (available) until = Math.min(until, stop);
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
  if (role === "trial") {
    return (
      <>
        <div className="shell flex flex-wrap items-center gap-2 pt-2 text-sm">{actions}</div>
        <TrialPanel />
      </>
    );
  }
  const content = manage
    ? <Operations run={currentRun()} sharedDaily={sharedDaily} privateFeatures={privateFeatures} pilot={pilot} actions={actions} />
    : <Reader sharedDaily={sharedDaily} manualDay={manualDay} key={pilot ? "archive" : "daily"} actions={actions} pilot={pilot} operator={role === "operator"} />;
  return (
    <>
      {(runState === "open" || (runState === "paused" && kept)) && (
        <div ref={page} style={{ display: runState === "open" ? "contents" : "none" }}>{content}</div>
      )}
      {runState !== "open" && (
        <main className="shell max-w-xl mt-[18vh]">
          <div role="status">
            <h1 className="border-y-2 py-3 text-2xl font-bold">{runNotices[runState][0]}</h1>
            <p className="my-7">{runNotices[runState][1]}{runState !== "checking" && checkNote}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {runState === "switched"
              ? <Button onClick={open}>切替後の運転を開く</Button>
              : <Button disabled={runState === "checking"} onClick={() => void checkRun(false)}>状態を確認</Button>}
            <Button className="ml-auto" variant="ghost" onClick={() => end(true)}>ログアウト</Button>
          </div>
        </main>
      )}
    </>
  );
}
