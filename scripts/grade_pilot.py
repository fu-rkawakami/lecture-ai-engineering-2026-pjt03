"""Create a private, offline review sheet, or score completed labels without exporting text."""

import argparse
import json
import os
from html import escape
from pathlib import Path

from pjt03.editorial.selection import LECTURES, ROOT
from pjt03.evaluation.__main__ import reject, unique
from pjt03.evaluation.blind import check_lectures, quality, review


def render(form, phase):
    def options(labels):
        return '<option value="">選択してください</option>' + "".join(
            f'<option value="{v}">{escape(label)}</option>' for v, label in labels.items()
        )

    lecture = options({**{k: f"第{k}回　{v}" for k, v in LECTURES.items()}, "0": "講義の対象外"})
    choices = options(dict(supported="根拠と整合", error="誤りあり", uncertain="判断できない"))

    def card(index, k, draft):
        source = form["sources"][k]
        facts = "".join(f"<li>{escape(x)}</li>" for x in source["facts"])
        fields = (
            f'<label>最も関連する講義<select required name="primary">{lecture}</select></label>'
        )
        if draft:
            d = form["drafts"][k]
            fields = f"""<h3>要約</h3><p>{escape(d["summary"])}</p>
            <label>要約の判定<select required name="summary">{choices}</select></label>
            <h3>解説と着眼点</h3><p>{escape(d["explanation"])}</p><p>{escape(d["focus"])}</p><p>{escape(d["discussion"])}</p>
            <label>解説の判定<select required name="explanation">{choices}</select></label>"""
        return f"""<article data-key="{k}"><small>資料 {index:02d}</small>
        <h2 lang="en">{escape(source["title"])}</h2><ol lang="en">{facts}</ol>{fields}
        <label>理由・根拠の文番号<textarea required maxlength="500" name="reason" rows="2"></textarea></label></article>"""

    if phase == "lectures":
        heading = "1　講義との関連を判定する"
        guidance = (
            "原題と要旨を読み、関連が最も強い講義を選んでください。保存後に原稿の採点へ進みます。"
        )
        keys = form["sources"]
    elif phase == "accuracy":
        heading = "2　根拠と原稿を照らす"
        guidance = "事実の追加、数値、比較条件、因果の飛躍を点検します。原稿が残っていないものは含みません。"
        keys = form["drafts"]
    else:
        raise ValueError
    cards = "".join(card(i, k, phase == "accuracy") for i, k in enumerate(keys, 1))
    return f"""<!doctype html><html lang="ja"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
    <title>AIE Journal ｜ 開発用の採点</title>
    <style>
    *{{box-sizing:border-box}}body{{max-width:760px;margin:auto;padding:28px 18px 80px;font:16px/1.7 system-ui;color:#161a22}}
    header{{border-bottom:2px solid;padding-bottom:12px}}h1{{font-size:26px}}h2{{font:600 22px/1.3 Georgia,serif}}
    h3{{margin-bottom:0}}ol{{padding-left:24px}}li{{margin-bottom:.6em}}article{{overflow-wrap:anywhere;padding:30px 0;border-bottom:1px solid #b9c5cf}}
    small{{color:#305a82;background:#e4f1ff;padding:4px 9px}}label{{display:block;margin:16px 0 0;font-weight:600}}
    select,textarea,button{{display:block;margin-top:6px;border-radius:6px;font:inherit;font-weight:400;width:100%;padding:10px;background:white;color:inherit;border:1px solid #8796a6}}
    button{{background:#182c43;color:white;cursor:pointer;margin:22px 0}}
    </style><header><b>AIE Journal</b>　開発用の採点　／　非公開</header>
    <p>オフライン専用。入力は再読み込みで消えます。判定の理由に個人情報や原文を記入しないでください。</p>
    <form id="{phase}" autocomplete="off"><h1>{heading}</h1>
    <p>全{len(keys)}件。{guidance}</p>{cards}
    <button>この判定をJSONで保存</button></form>
    <script>
    const answers={{version:"{form["version"]}"}};
    const sheet=document.querySelector("form");
    function collect(form){{
      const rows={{}};
      for(const a of form.querySelectorAll("article")){{
        const values={{}};
        for(const f of a.querySelectorAll("[name]")){{
          if(!f.value.trim()){{f.value="";f.reportValidity();return null}}
          values[f.name]=f.name==="primary"? Number(f.value):f.value.trim();
        }}
        rows[a.dataset.key]=values;
      }}
      return rows;
    }}
    sheet.onsubmit=e=>{{e.preventDefault();
      answers[sheet.id]=collect(sheet);if(!answers[sheet.id])return;
      const a=document.createElement("a");
      a.href=URL.createObjectURL(new Blob([JSON.stringify(answers)],{{type:"application/json"}}));
      a.download="pilot-{phase}.private.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
    }};
    </script></html>"""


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
