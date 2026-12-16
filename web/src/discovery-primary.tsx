"use client";

import { Button } from "./ui/button";
import styles from "./discovery.module.css";

export type Register = (data: object, confirmation: string) => Promise<void>;

const https = { type: "url", pattern: "https://.+", maxLength: 1024 };

export function PrimaryRegistration({ day, selected, register }: {
  day: string;
  selected: { id: string; title: string }[];
  register: Register;
}) {
  const earliest = new Date(day);
  earliest.setUTCDate(earliest.getUTCDate() - 4);
  return (
    <form
      className={styles.registration}
      aria-label="公式発表の登録"
      autoComplete="off"
      key={selected.map((item) => item.id).join(":")}
      onSubmit={(event) => {
        event.preventDefault();
        if (selected.length < 1 || selected.length > 5) return;
        const form = new FormData(event.currentTarget);
        const read = (key: string) => String(form.get(key) ?? "").trim();
        void register({
          day,
          ids: selected.map((item) => item.id),
          official: read("official"),
          feed: read("feed"),
          issuer: read("issuer"),
          product: read("product"),
          release: read("release"),
          change: read("change"),
          date: read("date"),
          basis: read("basis"),
          interval: Number(read("interval")),
          confirmed: form.has("confirmed"),
        }, "選択した" + selected.length + "件を、同じ公式発表に紐付けて登録しますか？ 登録時に外部への通信は行いません。");
      }}
    >
      <h3>公式発表を登録</h3>
      <p className={styles.muted}>絞り込みで非表示の候補も含め、以下の{selected.length}件を同じ発表として扱います。</p>
      <ul>{selected.map((item) => <li key={item.id}><bdi>{item.title}</bdi></li>)}</ul>
      <label>公式発表のURL
        <input name="official" {...https} required placeholder="https://" />
      </label>
      <label>公式RSSのURL（任意）
        <input name="feed" {...https} placeholder="空欄の場合は公式発表のページを照合" />
      </label>
      <div className={styles.pair}>
        <label>発表元<input name="issuer" required maxLength={120} /></label>
        <label>製品名<input name="product" required maxLength={120} /></label>
        <label>発表した版<input name="release" required maxLength={120} /></label>
        <label>発表日
          <input type="date" name="date" required min={earliest.toISOString().slice(0, 10)} max={day} />
        </label>
      </div>
      <label>変更内容<input name="change" required maxLength={120} /></label>
      <label>利用許可の根拠URL<input name="basis" {...https} required placeholder="https://" /></label>
      <label>最短取得間隔（秒）<input type="number" name="interval" min={1} max={86400} step={1} required /></label>
      <label className={styles.confirm}>
        <input type="checkbox" name="confirmed" required />
        選択した候補が同じ発表元・製品・版の公式発表に対応し、除外対象と重ならないことを確認しました。
        資料の取得、メタデータと照合用ハッシュの保存、外部AIへの入力が許可されていることを確認しました。
      </label>
      <p className={styles.muted}>
        利用期限は配信日 {day} の午前6時45分（日本時間）です。登録時には取得もAIへの送信も行いません。
      </p>
      <Button type="submit">公式発表を登録する</Button>
    </form>
  );
}
