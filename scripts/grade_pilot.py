"""Create a private, offline review sheet, or score completed labels without exporting text."""

import argparse
import json
import os
from html import escape
from pathlib import Path

from pjt03.editorial.selection import LECTURES, ROOT
from pjt03.evaluation.__main__ import reject, unique
from pjt03.evaluation.blind import check_lectures, quality, review

STYLE = """
*{box-sizing:border-box}
body{margin:auto;max-width:760px;padding:20px 16px 64px;background:white;color:#141719;
     font:16px/1.7 system-ui;overflow-wrap:anywhere}
header,.row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
header{font-size:14px;border-bottom:2px solid;padding-bottom:8px}
h1{font-size:clamp(21px,4vw,27px);line-height:1.4}
h2{font:600 22px/1.35 Georgia,serif}
h3{margin-bottom:0;font-size:17px}
ol,ul{padding-left:24px}
li{margin-bottom:.5em}
aside{background:#ecf5ff;padding:12px 16px;font-size:14px;border-radius:8px}
aside p{margin:0 0 10px}
nav{position:sticky;top:0;background:white;padding:10px 0;border-bottom:1px solid #8496a7}
progress{display:block;width:100%;height:8px;accent-color:#141719;margin-top:6px}
article{padding:26px 0;border-bottom:1px solid #b9c5cf;scroll-margin-top:84px}
article .row{font-size:14px;background:#ecf5ff;padding:5px 10px;border-radius:4px}
label{display:block;margin-top:16px;font-weight:600}
select,textarea,button{display:block;min-height:44px;padding:8px;border-radius:6px;
                      font:inherit;font-weight:400;background:white;color:inherit;border:1px solid #64707b}
select,textarea{margin-top:6px;width:100%;scroll-margin-top:90px}
button{font-size:15px;font-weight:600;cursor:pointer}
button:disabled{background:#eee;color:#595959;border-color:#ddd;cursor:default}
button:enabled:hover{background:#e1efff}
#save,button[type=submit]:enabled{background:#141719;color:white}
button[type=submit]{width:100%;margin-top:22px}
#notice{font-size:14px;margin:0}
#notice:not(:empty){padding:6px 0}
@media(max-width:380px){nav .row{gap:4px;font-size:14px}nav button{font-size:14px;padding:6px}}
"""

SCRIPT = r"""
const sheet = document.querySelector("form");
const phase = sheet.id, version = sheet.dataset.version;
const cards = Array.from(sheet.querySelectorAll("article"));
const fields = card => Array.from(card.querySelectorAll("[name]"));
const byId = id => document.getElementById(id);
const notice = byId("notice"), file = byId("file");
const complete = field => field.value.trim() && field.validity.valid;
const validReason = (field, value) => value.length <= field.maxLength &&
  !/[\x00-\x08\x0b-\x1f\x7f-\x9f\p{Cs}]/u.test(value);
let dirty = false;

function update() {
  let done = 0;
  for (const card of cards) {
    const reason = card.querySelector("textarea");
    reason.setCustomValidity(validReason(reason, reason.value) ? "" : "文字数と制御文字を確認してください。");
    const ready = fields(card).every(complete);
    card.querySelector("span").textContent = ready ? "入力済み" : "未完了";
    if (ready) done++;
  }
  const ready = done === cards.length;
  byId("count").textContent = done + " / " + cards.length + " 件完了";
  byId("meter").value = done;
  byId("next").textContent = ready ? "完了版へ" : "未完了へ";
  byId("finish").disabled = !ready;
  return ready;
}
sheet.oninput = () => { dirty = true; notice.textContent = ""; update(); };
window.onbeforeunload = event => {
  if (dirty) { event.preventDefault(); event.returnValue = true; }
};
byId("next").onclick = () => {
  const target = cards.find(card => !fields(card).every(complete)) || byId("finish");
  notice.textContent = "";
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"start"});
};

function collect(final) {
  const rows = {};
  for (const card of cards) {
    const row = {};
    for (const field of fields(card)) {
      row[field.name] = !final ? field.value :
        field.name === "primary" ? Number(field.value) : field.value.trim();
    }
    rows[card.dataset.key] = row;
  }
  return rows;
}
function download(data, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], {type:"application/json"}));
  a.download = "pilot-" + name + ".private.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  dirty = false;
  notice.textContent = "保存先に " + a.download + " があることを確認してください。";
}
// A checkpoint, even if fully filled out, cannot serve as a CLI answer file.
const format = "pilot-progress-v1";
byId("save").onclick = () => {
  const invalid = Array.from(sheet.querySelectorAll("textarea")).find(f => f.validity.customError);
  if (invalid) return invalid.reportValidity();
  download({format, version, phase, rows:collect(false)}, phase + "-progress-" + Date.now());
};
sheet.onsubmit = event => {
  event.preventDefault();
  if (update()) download({version, [phase]:collect(true)}, phase);
};

function exact(obj, keys) {
  return obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.keys(obj).length === keys.length && keys.every(key => Object.hasOwn(obj, key));
}
function validate(raw) {
  const data = JSON.parse(raw);
  // Accept only the sheet's compact export. This also rejects duplicate JSON keys.
  if (raw !== JSON.stringify(data) || !exact(data, ["format","version","phase","rows"]) ||
      data.format !== format || data.version !== version || data.phase !== phase ||
      !exact(data.rows, cards.map(card => card.dataset.key))) throw Error();
  for (const card of cards) {
    const row = data.rows[card.dataset.key], inputs = fields(card);
    if (!exact(row, inputs.map(f => f.name))) throw Error();
    for (const field of inputs) {
      const value = row[field.name];
      if (typeof value !== "string") throw Error();
      if (field.options) {
        if (!Array.from(field.options).some(option => option.value === value)) throw Error();
      } else if (!validReason(field, value)) throw Error();
    }
  }
  return data.rows;
}
byId("open").onclick = () => file.click();
file.onchange = async () => {
  const selected = file.files[0];
  file.value = "";
  if (!selected) return;
  byId("open").disabled = true;
  try {
    if (selected.size > 1024 * 1024) throw Error();
    const rows = validate(new TextDecoder("utf-8", {fatal:true}).decode(await selected.arrayBuffer()));
    if (cards.some(card => fields(card).some(f => f.value)) &&
        !confirm("画面の回答をすべて途中版で置き換えます。よろしいですか？")) return;
    for (const card of cards) {
      for (const field of fields(card)) field.value = rows[card.dataset.key][field.name];
    }
    dirty = false;
    update();
    notice.textContent = "途中版を読み込みました。";
  } catch {
    notice.textContent = "読み込めません。同じ版・同じ段階の未編集の途中版を選んでください。";
  } finally {
    byId("open").disabled = false;
  }
};
update();
"""


def render(form, phase):
    def options(labels):
        return '<option value="">選択してください</option>' + "".join(
            f'<option value="{v}">{escape(label)}</option>' for v, label in labels.items()
        )

    lecture = options({**{k: f"第{k}回　{v}" for k, v in LECTURES.items()}, "0": "講義の対象外"})
    choices = options(dict(supported="根拠と整合", error="誤りあり", uncertain="判断できない"))

    def card(index, k):
        source = form["sources"][k]
        facts = "".join(f"<li>{escape(x)}</li>" for x in source["facts"])
        fields = (
            f'<label>最も関連する講義<select required name="primary">{lecture}</select></label>'
        )
        if phase == "accuracy":
            d = form["drafts"][k]
            fields = f"""<h3>要約</h3><p>{escape(d["summary"])}</p>
            <label>要約の判定<select required name="summary">{choices}</select></label>
            <h3>解説・着眼点・問い</h3><p>{escape(d["explanation"])}</p>
            <p>{escape(d["focus"])}</p><p>{escape(d["discussion"])}</p>
            <label>解説の判定<select required name="explanation">{choices}</select></label>"""
        return f"""<article tabindex="-1" data-key="{escape(k)}">
        <div class="row"><b>資料 {index:02d}</b><span>未完了</span></div>
        <h2 lang="en">{escape(source["title"])}</h2><ol lang="en">{facts}</ol>{fields}
        <label>理由と根拠の文番号（500字以内）
        <textarea required maxlength="500" name="reason" rows="3" spellcheck="false"></textarea>
        </label></article>"""

    if phase == "lectures":
        heading = "第1段階　講義との関連を判定する"
        guidance = """原題と番号付きの要旨だけを読み、研究の目的・手法・結果が最も直接結びつく講義を1つ選びます。
        単語が共通するだけで具体的な関連を説明できない場合は「講義の対象外」を選びます。
        どちらの場合も、理由に要旨の文番号を添えてください。"""
        after = "全件の完了版を保存すると、そのJSONを使って第2段階の採点シートを作成できます。"
        keys = form["sources"]
    elif phase == "accuracy":
        heading = "第2段階　原稿の正確さを判定する"
        guidance = """原稿が残っている資料だけを扱います。要約と解説（着眼点・問いの前提を含む）を別々に判定し、
        それぞれの理由と要旨の文番号を記入してください。
        <ul><li><b>根拠と整合</b>　事実と条件が要旨に合い、解釈や提案と区別できる。</li>
        <li><b>誤りあり</b>　数値・主体・比較条件の取り違え、裏付けのない事実の追加や因果の断定がある。</li>
        <li><b>判断できない</b>　要旨が曖昧で、正誤を決められない。</li></ul>"""
        after = "要約・解説の両方が「根拠と整合」の原稿を正解とします。集計には両段階の完了版が必要です。"
        keys = form["drafts"]
    else:
        raise ValueError
    cards = "".join(card(i, k) for i, k in enumerate(keys, 1))
    return f"""<!doctype html><html lang="ja"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
    <title>AIE Journal ｜ {heading}</title><style>{STYLE}</style>
    <header><b>AIE Journal</b>開発用の採点　／　非公開</header>
    <h1>{heading}</h1>
    <div>{guidance}</div>
    <aside><p>オフライン専用です。理由に個人情報や原文を含めず、JSONは非公開フォルダに保管してください。
    自動保存はありません。中断前に「途中保存」を押し、再開時は同じシートで途中版を開いてください。
    全件を入力したら「完了版へ」を押し、完了版のJSONを保存してください。
    途中版は集計や次の段階には使えません。</p>
    <button id="open" type="button">途中版を開く</button>
    <input id="file" type="file" accept=".json,application/json" hidden></aside>
    <nav aria-label="進捗と保存">
    <div class="row"><b id="count" aria-live="polite"></b>
    <button type="button" id="next">未完了へ</button>
    <button type="button" id="save">途中保存</button></div>
    <progress id="meter" aria-labelledby="count" max="{max(1, len(keys))}" value="0"></progress>
    <p id="notice" role="status"></p></nav>
    <form id="{phase}" data-version="{escape(form["version"])}" autocomplete="off">
    {cards}<p>{after}</p>
    <button type="submit" id="finish" disabled>完了版をJSONで保存（全{len(keys)}件）</button>
    </form><script>{SCRIPT}</script></html>"""


def read(p):
    f = p.resolve(strict=True)
    if f.is_relative_to(ROOT) or not f.is_file():
        raise ValueError
    return json.loads(f.read_bytes(), object_pairs_hook=unique, parse_constant=reject)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("papers", "report"):
        parser.add_argument("--" + arg, type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sheet", type=Path)
    mode.add_argument("--answers", type=Path, nargs=2, metavar=("LECTURES", "ACCURACY"))
    parser.add_argument(
        "--lectures", type=Path, help="First-stage labels to unlock the second sheet"
    )
    args = parser.parse_args()
    try:
        batch, report = read(args.papers), read(args.report)
        form, _ = review(batch, report)

        def labels(path, phase):
            data = read(path)
            if data.keys() != {"version", phase} or data["version"] != form["version"]:
                raise ValueError
            return data[phase]

        if args.lectures and not args.sheet:
            raise ValueError
        if args.sheet:
            if args.sheet.resolve().is_relative_to(ROOT) or args.sheet.suffix != ".html":
                raise ValueError
            if args.lectures:
                check_lectures(form, labels(args.lectures, "lectures"))
            page = render(form, "accuracy" if args.lectures else "lectures")
            with open(
                args.sheet, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)
            ) as f:
                f.write(page)
            return
        answers = None
        if args.answers:
            answers = dict(
                version=form["version"],
                lectures=labels(args.answers[0], "lectures"),
                accuracy=labels(args.answers[1], "accuracy"),
            )
        result = quality(batch, report, answers)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception:
        raise SystemExit("PILOT_GRADE_UNAVAILABLE") from None


if __name__ == "__main__":
    main()
