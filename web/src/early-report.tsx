"use client";

import { useState } from "react";

type Report = { as_of: string; csv: string; markdown: string; due: number; missing: number };

function downloadBlob(content: string, mimeType: string, fileName: string) {
  const url = URL.createObjectURL(new Blob([content], { type: mimeType }));
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function EarlyReport({ load }: { load: () => Promise<Report> }) {
  const [report, setReport] = useState<Report | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  async function handleCreate() {
    if (loading) return;
    setLoading(true);
    setReport(null);
    setFailed(false);
    try {
      setReport(await load());
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }

  const btnClass =
    "w-full rounded-md border border-neutral-300 bg-white px-4 py-2 text-sm font-medium text-neutral-900 transition hover:bg-neutral-100 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto";

  return (
    <section className="mt-6 border-t-2 border-black pt-6 text-neutral-900">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h2 className="font-semibold text-neutral-900">12月の運転レポート</h2>
          <p className="mt-1 text-sm text-neutral-600">
            12月17日から27日までの11配信日を対象に集計します。原稿と判断理由は含みません。12月27日中に保存してください。
          </p>
        </div>
        <button
          type="button"
          onClick={handleCreate}
          disabled={loading}
          className="w-full shrink-0 rounded-md border border-blue-200 bg-blue-100 px-4 py-2 text-sm font-medium text-blue-950 transition hover:bg-blue-200 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
        >
          {loading ? "作成中" : "レポートを作成"}
        </button>
      </div>
      {failed && (
        <p role="alert" className="mt-4 rounded-md border border-neutral-300 bg-neutral-100 px-3 py-2 text-sm text-neutral-800">
          レポートの作成に失敗しました。時間をおいて再度お試しください。
        </p>
      )}
      {report && (
        <div aria-live="polite" className="mt-4 space-y-4 border-t border-neutral-200 pt-4">
          <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="rounded-md border border-blue-100 bg-blue-50 px-3 py-2">
              <dt className="text-xs text-neutral-600">集計時点</dt>
              <dd className="mt-0.5 text-sm font-medium text-neutral-900">{report.as_of.slice(0, 16).replace("T", " ")} JST</dd>
            </div>
            <div className="rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2">
              <dt className="text-xs text-neutral-600">監視期限を迎えた日</dt>
              <dd className="mt-0.5 text-sm font-medium text-neutral-900">{report.due}日</dd>
            </div>
            <div className="rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2">
              <dt className="text-xs text-neutral-600">記録が不足した日</dt>
              <dd className="mt-0.5 text-sm font-medium text-neutral-900">{report.missing}日</dd>
            </div>
          </dl>
          <div className="flex flex-col gap-2 sm:flex-row">
            <button type="button" disabled={loading} onClick={() => downloadBlob(report.csv, "text/csv;charset=utf-8", "early-report.csv")} className={btnClass}>
              CSVを保存
            </button>
            <button type="button" disabled={loading} onClick={() => downloadBlob(report.markdown, "text/markdown;charset=utf-8", "early-report.md")} className={btnClass}>
              Markdownを保存
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
