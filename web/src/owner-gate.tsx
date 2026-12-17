"use client";
import { useEffect, useState } from "react";
import { Reader } from "./reader";
import { finish, login, logout } from "./owner";

export function OwnerGate() {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState("本人専用　／　架空記事での配信テスト");
  function failed() { setStatus("ログインできませんでした。もう一度お試しください。"); }
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (!params.has("code") && !params.has("error")) return;
    setStatus("認証を確認しています…");
    finish().then((until) => {
      const expire = () => { setOpen(false); void logout(false); };
      setTimeout(expire, Math.max(0, until - Date.now()));
      document.addEventListener("visibilitychange", () => { if (Date.now() >= until) expire(); });
      window.addEventListener("pageshow", (e) => { if (e.persisted) expire(); });
      setOpen(true);
    }).catch(failed);
  }, []);
  if (open) return <><div style={{textAlign:"right",padding:"6px 5%"}}>
    <button onClick={() => { setOpen(false); void logout(); }}>ログアウト</button></div><Reader /></>;
  return <main style={{maxWidth:560,margin:"20vh auto",padding:"0 24px"}}>
    <h1 style={{fontSize:44,letterSpacing:"-0.04em",fontWeight:650}}>AIE Journal</h1>
    <p role="status" style={{margin:"20px 0 32px"}}>{status}</p>
    <button style={{background:"#dceeff",color:"#152439",padding:"12px 24px",borderRadius:6}}
      onClick={() => login().catch(failed)}>ログイン →</button>
  </main>;
}
