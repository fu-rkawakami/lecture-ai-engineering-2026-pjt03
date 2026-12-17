import type { Card, Filter, StoryBody } from "./api";
import { topics, examples } from "./sample-content";

const DOMAINS = [
  { name: "図書館", target: "蔵書目録とレファレンス記録" },
  { name: "博物館", target: "収蔵品台帳と展示解説文" },
  { name: "病院", target: "院内申し送りと診療記録" },
  { name: "自治体", target: "窓口案内と手続き照会" },
  { name: "学校", target: "教材資料と学習振り返り" },
  { name: "物流倉庫", target: "入出荷計画と棚卸し台帳" },
  { name: "製造工場", target: "設備点検ログと不良記録" },
  { name: "農業", target: "生育日誌と出荷予測記録" },
  { name: "鉄道", target: "保守点検計画と運行記録" },
  { name: "小売店舗", target: "発注データと接客マニュアル" },
] as const;

const TECHS = [
  {
    primary: 1,
    productTitle: "{n}向けデータ変換コード自動生成支援ツールを公開",
    researchTitle: "{n}の業務スクリプト自動生成における検証手法を発表",
    productSummary:
      "{t}の整形や集計に使う補助スクリプトを自然言語の指示から生成する製品です。生成と同時に静的検査とテスト案を提示するため、現場担当者の確認作業を効率化できます。",
    researchSummary:
      "{t}を処理する自動化コードの構文エラーと境界値漏れを抑える新しい生成手順が報告されました。段階的な自己検証を組み込むことで、従来手法と比べて手直し回数を大きく減らせることが示されています。",
  },
  {
    primary: 2,
    productTitle: "{n}の専門文脈に対応した軽量基盤モデルを提供開始",
    researchTitle: "{n}向け小型基盤モデルの長文推論性能に関する研究",
    productSummary:
      "{t}特有の表現や略語を正確に読み解くよう設計されたコンパクトな言語モデルです。省メモリ環境でも低遅延で応答できるため、端末側や小規模サーバーでの運用に適しています。",
    researchSummary:
      "{t}の文脈理解において小型モデルが大型モデルに迫る精度を出すための構造比較が行われました。注意機構の割り当てを見直すことで、推論速度を保ったまま文脈の取りこぼしを抑えられる結果が得られています。",
  },
  {
    primary: 3,
    productTitle: "{n}の定型判断を代行する自律型エージェント基盤を発売",
    researchTitle: "{n}における多段階作業エージェントの失敗回復手法",
    productSummary:
      "{t}の確認から記録更新までの一連の手順を自律的に進める業務エージェント製品です。判断に迷う箇所では自動で作業を一時停止し、担当者に承認を求める仕組みを備えています。",
    researchSummary:
      "{t}を扱う自律エージェントが途中で誤った手順を選んだ際に、元の状態へ安全に戻す制御方式が提案されました。作業履歴を細かく記録して再計画する手法により、完了率が安定して向上することが確認されています。",
  },
  {
    primary: 4,
    productTitle: "{n}のAI回答品質を自動採点する評価スイートをリリース",
    researchTitle: "{n}向け生成AIの根拠整合性を測る新評価指標を提案",
    productSummary:
      "{t}に関するAI出力の正確さと網羅性を継続的に点検できる評価ツールです。更新前後のモデルを比較し、回答の劣化や不自然な表現を自動で検出します。",
    researchSummary:
      "{t}の要約や回答において、元資料にない推測が混じる割合を定量化する評価手法が発表されました。人手による評価結果と高い相関を示しており、検証工程の自動化に役立つと期待されています。",
  },
  {
    primary: 5,
    productTitle: "{n}の資料横断検索と出典提示を一体化したRAG製品",
    researchTitle: "{n}の非定型文書向けハイブリッド検索精度の比較研究",
    productSummary:
      "{t}を含む過去資料から関連箇所を素早く抽出し、根拠付きで要約を返す検索製品です。見出し構造や表形式データを崩さずに索引化するため、細かな数値や条件も正確に参照できます。",
    researchSummary:
      "{t}のように表記ゆれが多い文書群を対象に、意味検索と語句検索の最適な組み合わせ方が検証されました。前処理で同義語辞書を動的に補うことで、検索漏れを大幅に減らせることが明らかになっています。",
  },
  {
    primary: 6,
    productTitle: "{n}の既存システムと安全につながるAPI連携ハブを提供",
    researchTitle: "{n}向けツール呼び出しプロトコルの権限分離に関する研究",
    productSummary:
      "{t}を管理する既存台帳や外部サービスへAIから安全に読み書きできる連携機能です。操作ごとのアクセス範囲を細かく制御し、意図しない一括更新を未然に防ぎます。",
    researchSummary:
      "{t}を扱う外部連携において、AIに与える操作権限を必要最小限へ絞る設計原則が示されました。処理内容に応じて一時的な権限のみを発行する方式により、誤操作時の影響範囲を局所化できると報告されています。",
  },
  {
    primary: 7,
    productTitle: "{n}の繁忙期にも対応する分散推論クラウド基盤を展開",
    researchTitle: "{n}の負荷変動に合わせたモデル配置最適化アルゴリズム",
    productSummary:
      "{t}のアクセス集中時でも応答時間を一定に保つクラウド運用向け推論基盤です。利用状況に応じて計算資源を自動で伸縮させ、待機時間の増加と余剰コストの両方を抑えます。",
    researchSummary:
      "{t}の利用時間帯ごとの波を予測し、複数拠点へ推論処理を振り分けるスケジューリング手法が開発されました。急な問い合わせ増でも応答遅延を抑えつつ、稼働率を高められることが実験で確認されています。",
  },
  {
    primary: 8,
    productTitle: "{n}向けAIの精度劣化を常時監視するMLOps基盤を発売",
    researchTitle: "{n}のデータ傾向変化を早期検知する運用監視手法を発表",
    productSummary:
      "{t}の入力傾向の変化や回答精度の低下を自動で監視し、再調整の時期を知らせる運用製品です。更新履歴と評価結果を一覧で管理できるため、安定した継続運用が可能になります。",
    researchSummary:
      "{t}のように季節や制度改定で内容が変わりやすい領域で、モデル劣化を早期に捉える統計手法が提案されました。ラベル付きデータが揃う前に兆候を検知できるため、品質低下の長期化を防げるとされています。",
  },
  {
    primary: 9,
    productTitle: "{n}の専門用語を短時間で定着させる追加学習ツールを提供",
    researchTitle: "{n}向け少量データ追加学習における忘却抑制手法",
    productSummary:
      "{t}の表現作法や固有語彙を既存の言語モデルへ効率よく学習させるカスタマイズ製品です。大規模な計算機を用意しなくても、手元の蓄積資料から専門特化モデルを構築できます。",
    researchSummary:
      "{t}に関する少量の事例を追加学習させた際、従来の汎用知識が失われる現象を抑える手法が報告されました。重要な重み更新を選択的に制限することで、専門性と汎用性の両立を実現しています。",
  },
  {
    primary: 12,
    productTitle: "{n}の個人情報と機密記述を保護するAIガードレール製品",
    researchTitle: "{n}でのプロンプト注入攻撃を防ぐ入力検査技術の研究",
    productSummary:
      "{t}を入力する際の機密情報の外部流出や不適切な出力を遮断するセキュリティ製品です。氏名や識別番号を自動で伏せ字化し、監査用のアクセス記録も改ざん耐性付きで保存します。",
    researchSummary:
      "{t}の文中に紛れ込んだ不正な指示文を、通常の業務テキストと見分けて無害化する検査モデルが研究されました。意味の文脈を損なわず攻撃パターンだけを検知でき、高い防御率を達成したことが示されています。",
  },
] as const;

function fill(template: string, domain: (typeof DOMAINS)[number]): string {
  return template.replace(/\{n\}/g, domain.name).replace(/\{t\}/g, domain.target);
}

function position(i: number) {
  const page = Math.floor(i / 10);
  const slot = i % 10;
  const product = i % 2 === 0;
  const topic = page % 2 === 0 ? slot : slot ^ 1;
  return { product, topic, sector: (topic + page) % DOMAINS.length };
}

function sampleCard(i: number): Card {
  const { product, topic, sector } = position(i);
  const tech = TECHS[topic];
  const domain = DOMAINS[sector];
  const number = String(i + 1).padStart(3, "0");
  return {
    entry_id: (product ? "product-sample-" : "sample-") + number,
    entry_version: "sample-v2",
    title: fill(product ? tech.productTitle : tech.researchTitle, domain),
    summary: fill(product ? tech.productSummary : tech.researchSummary, domain),
    primary: tech.primary,
    related: [],
    date: new Date(Date.UTC(2026, 11, 16 - Math.floor(i / 2))).toISOString().slice(0, 10),
  };
}

const cards = Array.from({ length: 100 }, (_, i) => sampleCard(i));
const normalize = (input: string) => input.normalize("NFKC").toLowerCase();

export type SampleDetail = {
  kind: "sample";
  article: Card;
  sources: [];
  body: StoryBody;
  reflection: { discussion: string; focus: string };
};

export function sampleCards(filters: Filter): Card[] {
  const query = normalize(filters.q?.trim() ?? "");
  return cards.filter(card =>
    (!filters.lecture_no || filters.lecture_no === card.primary) &&
    (!filters.since || card.date >= filters.since) &&
    (!filters.through || card.date <= filters.through) &&
    (!query || normalize(card.title).includes(query) || normalize(card.summary).includes(query))
  );
}

export function sampleDetail(entry: string): SampleDetail | undefined {
  const index = cards.findIndex(card => card.entry_id === entry);
  if (index < 0) return undefined;
  const { product, topic, sector } = position(index);
  const notes = topics[topic];
  return {
    kind: "sample",
    article: cards[index],
    sources: [],
    body: {
      detail: product ? notes.product : notes.paper,
      example: examples[topic][sector],
      significance: notes.why,
    },
    reflection: { discussion: notes.try, focus: notes.hint },
  };
}
