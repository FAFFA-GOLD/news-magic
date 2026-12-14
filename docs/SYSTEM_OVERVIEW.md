# news-magic システム概要

このドキュメントは、リポジトリ内のコード・設定・ワークフローだけを根拠に、**AI ニュース・デイリーパイプライン**（news-magic）の動作を説明します。別の AI やエンジニアが**このファイルだけ**読んで安全に変更できることを目的としています。コードにない運用の細部は「リポジトリ外」と明記し、不確かな点は推測しません。

---

## 1. 概要

news-magic は、多数の RSS/Atom フィードから **AI 関連ニュース**を毎日収集し、各記事に **日本語要約・重要度・カテゴリ・タグ**を付けて **Notion の記事データベース**に保存し、同日分の **朝ダイジェスト**を Notion の **AIダイジェスト** データベースの 1 行（ページ本文にブロック）として書き出す Python パイプラインです（DB が無いときのみ親ページ直下の子ページにフォールバック）。任意で Webhook に Markdown を投稿します。

| 要素 | 内容 |
|------|------|
| エントリポイント | `python -m ai_news.pipeline`（レガシー: `python ai_news_fetcher.py`） |
| フィード定義 | リポジトリ直下 `feeds.yaml` |
| 本番実行 | GitHub Actions `.github/workflows/ai-news-daily.yml` |
| LLM（推奨） | Google Gemini（`GEMINI_API_KEY`） |
| LLM（代替） | OpenAI 互換 API（`OPENAI_API_KEY` 等） |
| 永続化 | Notion API（記事 DB + 親ページ配下の **AIダイジェスト** データベース行、またはフォールバック時は子ページ） |

ダイジェスト本文の組み立て（`digest.py` / `digest_blocks.py`）は **整形のみで LLM を呼びません**。

---

## 2. 起動の仕組み

### 2.1 ワークフロー

| 項目 | 値 |
|------|-----|
| ファイル | `.github/workflows/ai-news-daily.yml` |
| ワークフロー名 | `AI News Daily` |
| トリガー | **`workflow_dispatch` のみ**（`on.schedule` は意図的に無し） |

ワークフロー内コメントおよび README の説明:

- GitHub Actions の **`schedule`（cron）は使わない**（遅延 cron による二重実行を避けるため）。
- 毎日 **06:30 JST** の定期実行は、外部の **cron-job.org** が GitHub の **`workflow_dispatch`** API でこのワークフローを起動する運用。

cron-job.org 側の具体的な設定（URL・認証・ペイロード）は**このリポジトリには含まれません**。運用上、オーナー指示どおり次のような dispatch が想定されています（GitHub API の一般的な形）:

- リクエスト body に **`{"ref":"main"}`**（`main` ブランチでワークフローを実行）

### 2.2 手動入力（workflow_dispatch）

| 入力名 | 既定 | 効果 |
|--------|------|------|
| `reanalyze_fallback` | `false` | `true` → `python -m ai_news.pipeline --reanalyze-fallback` |
| `cleanup_text` | `false` | `true` → `python -m ai_news.pipeline --cleanup-text` |

両方 `true` の場合、ワークフロー shell では **`cleanup_text` が優先**されます（`elif` 分岐）。

### 2.3 実行環境

- `runs-on: ubuntu-latest`
- `timeout-minutes: 90`
- Python **3.12**
- `pip install -r requirements.txt` の後、`python -m ai_news.pipeline` を実行

---

## 3. 処理フロー全体

### 3.1 フロー図（通常の日次収集 `run_collect`）

```mermaid
flowchart TD
  A[cron-job.org 06:30 JST\nworkflow_dispatch ref:main] --> B[GitHub Actions\nai-news-daily.yml]
  B --> C[Settings.from_env]
  C --> D[prepare_gemini\nGEMINI キーあり・dry-run 以外]
  D --> E[collect_recent_entries\nfeeds.yaml 有効フィードのみ]
  E --> F[URL 正規化で収集時重複除外]
  F --> G[Notion preload_recent_urls\nNOTION_DEDUPE_DAYS 既定 14日]
  G --> H[select_entries_for_processing\nストーリー dedup]
  H --> I{各記事}
  I --> J[fetch_article_content\nLLM 有効時のみ HTTP]
  J --> K[analyze_article\nGemini または OpenAI 互換 1回/記事]
  K --> L[save_to_notion\nURL 重複スキップ]
  L --> I
  I --> M[build_digest_markdown\nbuild_notion_digest_blocks]
  M --> N[upsert_digest]
  N --> N1{resolve_digest_database_id}
  N1 -->|NOTION_DIGEST_DATABASE_ID\nまたは child_database\nタイトル AIダイジェスト| N2[upsert_digest_in_database\n日付/タイトルで行を特定]
  N1 -->|DB 未検出| N3[upsert_digest_page\n子ページ レガシー]
  N2 --> N4[新規: 既読=false\n更新: 本文差替のみ既読維持]
  N3 --> N4
  N4 --> O[post_digest_webhook 任意]
  O --> P[_finalize_exit\n失敗時 exit 1]
```

### 3.2 ステップ一覧（通常収集）

1. **設定読込** — `ai_news/config.py` の `Settings.from_env()`（CLI: `--dry-run` / `--reanalyze-fallback` / `--cleanup-text`）。
2. **Gemini 準備** — `GEMINI_API_KEY` があり `dry_run` でなければ `prepare_gemini()`（ListModels・モデル ID 解決）。失敗時は exit 1。
3. **RSS 収集** — `collect_recent_entries()`:
   - `HOURS_WINDOW`（既定 **24**）以内の `published` / `updated` のエントリのみ。
   - `feeds.yaml` で **`enabled: true`（省略時も true）** のフィードのみ（`load_feed_definitions(..., enabled_only=True)`）。
   - フィードごとの読み取り上限: **`max_entries`（YAML）または `MAX_ENTRIES_PER_FEED`（既定 25）** × **`COLLECT_POOL_MULTIPLIER`（既定 2）**。
   - 収集結果を **`normalize_article_url()`** で正規化し、**同一ラン内の URL 重複**を除外。
4. **Notion URL 重複** — Notion 有効かつ本番なら、`preload_recent_urls(notion_dedupe_days)` で **取得日が直近 N 日**（既定 **14 日**）の URL をキャッシュ。処理候補から除外（LLM も呼ばない）。
5. **ストーリー dedup** — `ai_news/dedup.py` の `select_entries_for_processing()`:
   - `STORY_DEDUP_ENABLED`（既定 **有効**）時、見出し類似度で同一ストーリーを 1 本にまとめ、スキップ分はプール後方の記事で**ユニーク本数を維持**しようとする（追加 LLM なし）。
   - 重複と判定されたが代表に残した記事には **`related_sources`**（ソース名, URL のタプル）を付与。**Notion プロパティには保存されず**、当実行のダイジェスト表示用（`SavedArticle.related_sources`）。
6. **記事ごと処理**:
   - LLM 有効時: `fetch_article_content` で本文（最大 `CONTENT_MAX_CHARS` = 6000、タイムアウト 12s）。失敗時は RSS 要約またはタイトル。
   - **`analyze_article()`**（`ai_news/llm.py`）で **記事あたり 1 回**（リトライは同一 API 内の短縮プロンプト・JSON 修復であり、別記事ではない）。
   - Notion に `save_to_notion`（URL が `existing_urls` にあればスキップ）。
7. **ダイジェスト** — 当実行で **`saved` リストに載った記事のみ**で Markdown ログ出力・Notion ブロック生成。**Notion 上の直近 24 時間の全件を再クエリしてダイジェストに載せる処理ではない**（再要約フローでは異なる。後述）。
8. **Notion ダイジェスト** — `notion.upsert_digest()`（`pipeline.py` / `publish_digest()` 共通）:
   - **DB 解決**: `NOTION_DIGEST_DATABASE_ID` があればその ID（ハイフン除去）。なければ `discover_child_database_id()` で親ページ直下の `child_database` タイトル **`AIダイジェスト`**（定数 `DIGEST_DATABASE_TITLE`）を検索。複数一致時は先頭を使い警告ログ。
   - **行の特定**: `resolve_digest_row_page_id()` が DB 内でプロパティ **`日付`**（`digest_date_jst()` = JST の `YYYY-MM-DD`）または **`タイトル`**（`digest_title()` = `AIダイジェスト YYYY-MM-DD`）の OR 一致で検索。
   - **新規行**: `タイトル`・`日付`・**`既読`=false** を付与し、ページ本文に `build_notion_digest_blocks()` のブロックを作成（100 ブロック超は分割 append）。
   - **既存行の更新**: 子ブロックを全削除して本文を差し替え、`タイトル`/`日付` プロパティのみ PATCH。**`既読` は PATCH に含めない**ため、オーナーが Notion で付けたチェックは再実行後も維持される（`tests/test_notion_digest.py` で検証）。
   - **フォールバック**: DB が解決できない場合は警告のうえ `upsert_digest_page()`（親直下の `child_page` タイトル一致）にフォールバック。
   - **載せる記事**: 当実行の **`saved`** のみ（再要約モードは Notion から再取得。後述）。
9. **終了コード** — 候補ありで 0 件保存、または LLM 試行の **90% 以上が RSS フォールバック**なら **exit 1**。

### 3.2.1 ダイジェスト DB スキーマ（Notion 側・手動作成）

コードは DB スキーマを自動作成しません。オーナーが親ページの子として **AIダイジェスト** DB を用意し、インテグレーションを接続します（README と同じ）。

| プロパティ | 型 | パイプラインが使う用途 |
|-----------|-----|------------------------|
| タイトル | title | `AIダイジェスト YYYY-MM-DD` |
| 日付 | date | JST 暦日（`digest_date_jst()`） |
| 既読 | checkbox | 新規のみ `false`；更新時は触らない |

**オーナー向けメモ（Notion 運用）:** 一覧は **AIダイジェスト** DB 上で **日付** や **既読** で並べ替え・フィルタする想定です。未読のダイジェストは **未読** ビュー（例: フィルタ「既読」が未チェック）で確認し、読み終えた行に **既読** を付けます。日次再実行や `reanalyze_fallback` で本文が差し替わっても **既読** はパイプラインがリセットしないため、未読ビューは「まだ読んでいない号」用としてそのまま使えます。

### 3.3 副次モード

| モード | 入口 | 要点 |
|--------|------|------|
| `--dry-run` | CLI / `DRY_RUN=1` | Notion・Gemini 実呼び出しを省略または限定；ダイジェストを stdout |
| `--reanalyze-fallback` | Actions 入力 | Notion からタグ **`要約未処理`** の行を再 `analyze_article`；更新後 `publish_digest(..., from_notion_hours=hours_window)` で記事を再取得し **`upsert_digest`** で当日ダイジェスト行を更新（**既読** 維持の挙動は通常収集と同じ） |
| `--cleanup-text` | Actions 入力 | `normalize_stored_text` / `normalize_stored_summary` で既存行を PATCH（LLM 不使用） |

### 3.4 Gemini 分析の要点（`analyze_article`）

| 項目 | コード上の挙動 |
|------|----------------|
| 既定モデル | `GEMINI_MODEL` 未設定・空 → **`gemini-3.1-flash-lite`**（`DEFAULT_GEMINI_MODEL`） |
| 404 時 | ListModels 由来カタログから **1 回だけ**別モデルへ再選択 |
| 出力 | `responseSchema` で JSON 強制（要約・重要度 1–5・カテゴリ・タグ） |
| 思考 | Gemini 3+ 系は `thinkingConfig.thinkingLevel`；`gemini-3.1-flash-lite` は **`minimal`**（`thinkingBudget` は送らない） |
| ペース | `GEMINI_PACE_SECONDS`（既定 **4.0**）秒間隔 |
| API キーなし | `_fallback_analysis`（RSS 抜粋、重要度 3、タグ `要約未処理`） |
| 早期中断 | 最初の数回が連続 4xx かつ成功 0 なら `LlmProbeState` で打ち切り |

---

## 4. ファイル・モジュール一覧

| パス | 役割 |
|------|------|
| `feeds.yaml` | RSS ソース一覧（`enabled` / `max_entries`） |
| `ai_news_fetcher.py` | レガシー入口 → `ai_news.pipeline.main` |
| `ai_news/pipeline.py` | 収集・再要約・クリーンアップのオーケストレーション |
| `ai_news/config.py` | 環境変数・既定値・カテゴリ一覧 |
| `ai_news/feeds.py` | YAML 読込、RSS 取得、`FeedEntry` 生成 |
| `ai_news/text_utils.py` | URL/タイトル/要約の正規化、Google News 見出し補正 |
| `ai_news/dedup.py` | 見出し類似によるストーリー dedup、関連リンク集約 |
| `ai_news/content.py` | 記事 HTML から本文抽出 |
| `ai_news/llm.py` | `analyze_article`、Gemini/OpenAI 互換、フォールバック |
| `ai_news/gemini_models.py` | ListModels、モデル選択、404 再選択、probe 状態 |
| `ai_news/json_parse.py` | LLM JSON のパース・修復 |
| `ai_news/http_retry.py` | 429/5xx リトライ付き HTTP |
| `ai_news/notion_store.py` | 記事 CRUD、URL dedupe クエリ、`upsert_digest` / `upsert_digest_in_database`、`discover_child_database_id`、`DIGEST_DATABASE_TITLE` |
| `ai_news/digest.py` | Markdown ダイジェスト、Webhook、`digest_title`、`digest_date_jst` |
| `ai_news/digest_blocks.py` | Notion ブロック（`heading_2` / `bulleted_list_item`）、カテゴリ上限 10 件 |
| `setup_notion_db.py` | 初回 Notion 記事 DB 作成 |
| `scripts/verify_feeds.py` | 有効フィードの HTTP/RSS 死活確認 |
| `.github/workflows/ai-news-daily.yml` | 本番 CI 実行定義 |
| `requirements.txt` | `feedparser`, `requests`, `beautifulsoup4`, `pyyaml` |
| `tests/test_notion_digest.py` | ダイジェスト DB 検出・upsert・既読維持のモックテスト |
| `tests/test_*.py` | その他 `unittest` 単体テスト |

---

## 5. 設定値一覧

### 5.1 環境変数（`Settings.from_env` および関連）

空文字の GitHub Repository Variable はコード上 **未設定扱い**（README 記載どおり）。

| 変数名 | 既定 | 意味 |
|--------|------|------|
| `FEEDS_PATH` | `feeds.yaml`（リポジトリ直下） | フィード YAML パス |
| `DRY_RUN` | 空（無効） | `1`/`true` で dry-run |
| `REANALYZE_FALLBACK` | 空 | 環境から再要約モード（通常は CLI） |
| `CLEANUP_TEXT` | 空 | 環境からテキストクリーンアップ |
| `HOURS_WINDOW` | `24` | RSS の公開時刻フィルタ時間 |
| `MAX_ENTRIES_PER_FEED` | `25` | YAML `max_entries` 未指定時の基準件数 |
| `COLLECT_POOL_MULTIPLIER` | `2`（最小 1） | フィードあたり RSS 読み取り上限 = 基準 × 倍率 |
| `GEMINI_API_KEY` | なし | Gemini 認証（Secret 想定） |
| `GEMINI_MODEL` | なし → コード既定 `gemini-3.1-flash-lite` | 明示モデル ID |
| `GEMINI_PACE_SECONDS` | `4.0` | Gemini 呼び出し間隔（秒、`<=0` で無効） |
| `GEMINI_MAX_OUTPUT_TOKENS` | `8192` | Gemini `maxOutputTokens` |
| `GEMINI_SUMMARY_INPUT_MAX_CHARS` | `2800` | LLM 入力抜粋上限 |
| `OPENAI_API_KEY` | なし | Gemini 無し時の互換 API |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | 互換 API ベース URL |
| `OPENAI_MODEL` | `gpt-4o-mini` | 互換 API モデル名 |
| `NOTION_TOKEN` | なし | Notion インテグレーション |
| `NOTION_DATABASE_ID` | なし | 記事 DB |
| `NOTION_PARENT_PAGE_ID` | なし | ダイジェスト親ページ |
| `NOTION_DIGEST_DATABASE_ID` | なし | ダイジェスト DB ID（未設定時は親直下の **AIダイジェスト** を検出） |
| `DIGEST_WEBHOOK_URL` | なし | Slack 等 incoming webhook |
| `NOTION_DEDUPE_DAYS` | `14` | Notion URL 重複キャッシュ日数 |
| `STORY_DEDUP_ENABLED` | `1`（`0`/`false`/`no` で無効） | 見出しベース dedup |
| `STORY_DEDUP_THRESHOLD` | `0.75` | 類似度しきい値（高いほど厳しい） |

### 5.2 `setup_notion_db.py` のみ

| 変数名 | 既定 | 意味 |
|--------|------|------|
| `NOTION_DATABASE_TITLE` | `AIニュース記事` | 新規 DB のタイトル |

### 5.3 コード定数（環境変数なし）

| 名前 | 値 | 意味 |
|------|-----|------|
| `CONTENT_MAX_CHARS` | 6000 | 本文取得上限 |
| `DIGEST_CAP_PER_CATEGORY` | 10 | Notion ダイジェスト各カテゴリ表示上限 |
| `FALLBACK_SECTION_CAP` | 5 | 「要約未処理」セクション上限 |
| `CATEGORIES` | 6 種（`config.py`） | LLM が選ぶカテゴリ |

### 5.4 GitHub Actions がワークフローで渡す Secret / Variable

**Secret 名のみ**（値は公開リポジトリのためここに書かない）:

- `GEMINI_API_KEY`
- `OPENAI_API_KEY`
- `NOTION_TOKEN`
- `NOTION_DATABASE_ID`
- `NOTION_PARENT_PAGE_ID`
- `DIGEST_WEBHOOK_URL`

**Repository Variables**（ワークフロー `env` に記載）:

- `GEMINI_MODEL`
- `GEMINI_PACE_SECONDS`
- `OPENAI_BASE_URL`
- `OPENAI_MODEL`
- **`NOTION_DIGEST_DATABASE_ID`** — 任意。未設定時は親直下の **AIダイジェスト** `child_database` を自動検出

`STORY_DEDUP_*` や `HOURS_WINDOW` 等は **現行ワークフロー YAML には未記載**のため、Actions 上ではコード既定値が使われます。変更する場合はワークフローの `env` に追加するか、別途実行環境で設定が必要です。

---

## 6. feeds.yaml の構造とジャンル

### 6.1 構造

```yaml
feeds:
  - source: 表示名（Notion「ソース」select に入る）
    url: RSS/Atom URL
    enabled: true   # 省略時 true
    max_entries: 10 # 省略時 MAX_ENTRIES_PER_FEED
```

- 検証コメント: ファイル先頭に「2026-11-24 動作確認済み URL」の注記あり。
- **総フィード数 43**（2026-12 時点のファイル内容）: **有効 38**、**`enabled: false` 5**。

### 6.2 ジャンル（コメント区分と件数）

| 区分 | 有効数（概算） | 内容 |
|------|----------------|------|
| 主要ラボ・公式 | 8 | OpenAI, Google, Anthropic/Mistral/Meta/xAI の Google News 等 |
| 研究系（停止中） | 0（5 件すべて `enabled: false`） | DeepMind, MS Research, Allen AI, HF Blog, Meta Engineering |
| 開発ツール・プロダクト | 6 | GitHub Blog, Cursor, Cloudflare AI, n8n, AWS ML, Together |
| ニュースレター・キュレーション | 4 | The Rundown, Simon Willison, SemiAnalysis, Latent Space |
| メディア・業界 | 7 | MIT TR, TechCrunch, Verge, Ars, WIRED, NVIDIA |
| お得情報・料金 | 2 | Google News JP キーワード RSS |
| 国内メディア・コミュニティ | 8 | Zenn, Qiita, ITmedia, @IT, Publickey, 日経クロステック, ASCII |
| アグリゲータ | 4 | HNRSS, Lobsters, OpenAI Community |

### 6.3 研究系が `enabled: false` のまま残る理由

`feeds.yaml` コメント: **「停止中・将来別計画で利用の可能性あり」**。  
`enabled: false` は収集・`verify_feeds.py` の HTTP 検証対象外（SKIP）だが、**定義を削除せず再有効化しやすくする**ための運用です（README の「一時停止」方針と同じ）。

---

## 7. コストの考え方

### 7.1 課金が乗る箇所

| 処理 | LLM 呼び出し |
|------|----------------|
| 各記事の `analyze_article` | **1 回/処理対象記事**（Gemini または OpenAI 互換） |
| ダイジェスト生成 | **なし**（ソート・文字列整形・Notion ブロックのみ） |
| ストーリー dedup | **なし**（`difflib` 等） |
| `--cleanup-text` | **なし** |

したがって **コストは「その実行で Gemini 分析した記事数」にほぼ比例**し、ダイジェストの表示件数や Notion ページの長さ自体は LLM コストを増やしません。

### 7.2 README と実測（運用）

README では Gemini を「数十件/日想定なら月数円〜数十円程度」と記載しています。オーナー計測の目安（**リポジトリ内に請求 API の記載は無く、運用観測値として記録**）:

| 指標 | 目安 |
|------|------|
| 1 日あたり | おおよそ **20 円台/日** |
| Google 月次見込み（2026 年 12 月時点） | おおよそ **825 円/月** |
| 単価感 | 約 **200 記事/日** で **約 0.12 円/記事** |

正確な請求は Google Cloud / AI Studio の利用画面で確認してください。モデル変更（`GEMINI_MODEL` や 404 後の自動再選択）、記事数、入力長が変わると変動します。

---

## 8. 運用ルール・変更時の注意

### 8.1 オーナー方針（タスク・README から）

- **ダイジェストのフォーマット**は維持したい意図がある（Notion は `heading_2` + 箇条書き等、`digest_blocks.py` の構造）。
- **収集記事数を恣意的に減らす変更**は望ましくない運用。
- 変更は **PR 経由**、マージはオーナーが行う。
- 変更後は **テストが通ること**。

### 8.2 テストの実行

リポジトリに CI ワークフロー定義は **日次パイプラインのみ**（`.github/workflows/ai-news-daily.yml`）。ローカルまたは PR 前の確認:

```bash
cd /path/to/news-magic
pip install -r requirements.txt
python -m unittest discover -s tests -p 'test_*.py'
```

個別: `python -m unittest tests.test_story_dedup` など。

### 8.3 `verify_feeds.py`

```bash
python scripts/verify_feeds.py
```

- **`enabled: false` は SKIP**（失敗カウントしない）。
- 有効フィードは HTTP 200 と **エントリ 1 件以上**を期待（0 件は EMPTY で失敗扱い）。

### 8.4 変更時の安全チェックリスト

- `feeds.yaml` を触った → `verify_feeds.py`
- dedup / 収集上限を触った → `tests/test_story_dedup.py`, `tests/test_feeds.py`
- ダイジェスト表示を触った → `tests/test_digest_blocks.py`
- ダイジェスト DB upsert / 既読を触った → `tests/test_notion_digest.py`
- Gemini 既定・思考設定 → `tests/test_gemini_default_and_thinking.py`
- 本番 Secrets は GitHub Settings のみで管理（値をコミットしない）。

---

## 9. よくある変更のやり方

### 9.1 フィードを追加する

1. `feeds.yaml` の `feeds` に `- source:` / `url:` を追加（必要なら `max_entries`）。
2. `python scripts/verify_feeds.py` で OK を確認。
3. PR。マージ後、次回の日次実行から収集対象。

### 9.2 フィードを止める（削除しない）

```yaml
  - source: 例
    url: https://...
    enabled: false
```

再有効化は `enabled: true` またはキー削除。

### 9.3 フィードごとの取得件数を変える

- 単一フィードのみ: その行に `max_entries: N`。
- 全体既定: 環境変数 `MAX_ENTRIES_PER_FEED`（Actions ではワークフロー `env` に追記が必要）。
- 実際の RSS 読み取り上限は常に **`N × COLLECT_POOL_MULTIPLIER`**。

### 9.4 モデルを変える

- GitHub Repository Variable **`GEMINI_MODEL`** にモデル ID（ワークフローが既に `vars.GEMINI_MODEL` を渡す）。
- 未設定時は **`gemini-3.1-flash-lite`**。404 のとき **1 回**カタログから別 flash 系へ切り替わる可能性あり（コスト増に注意）。

### 9.5 ストーリー dedup の調整

- `STORY_DEDUP_THRESHOLD` を上げる → 同一判定が**厳しく**（まとまりにくい）。
- `STORY_DEDUP_ENABLED=0` で無効（URL dedup と収集プールの重複除外は残る）。
- 本番 Actions で使う場合は **ワークフローに env を追加**するか、現状どおり既定 0.75 のまま。

### 9.6 ダイジェストに載る記事の範囲を理解する

- **通常日次**: その実行で **新規に Notion 保存した記事**のみが `build_notion_digest_blocks(saved)` に入る。同日に既に URL がある記事は保存されずダイジェストにも載らない。
- **再要約後**: `hours_window` に基づき Notion から記事を読み直してダイジェストを再構築。

### 9.7 ダイジェスト用 Notion DB を使う

1. 親ページ（`NOTION_PARENT_PAGE_ID`）の子に、名前 **AIダイジェスト** のデータベースを作成（プロパティ: タイトル・日付・既読 — README 参照）。
2. インテグレーションを DB に接続。
3. （任意）自動検出を使わない場合は GitHub Variable **`NOTION_DIGEST_DATABASE_ID`** に DB ID を設定（ワークフローが `vars` 経由で渡す）。
4. 翌回の日次実行から DB 行として upsert。DB が無い間はログ警告付きで子ページフォールバック。

### 9.8 要約失敗行の救済

- タグ **`要約未処理`** が付いた行が対象（`is_fallback_candidate`）。
- ローカル: `python -m ai_news.pipeline --reanalyze-fallback`
- Actions: `reanalyze_fallback: true`

---

## 付録: 不確かさ・README との差分

| トピック | 説明 |
|----------|------|
| cron-job.org の API ペイロード | リポジトリは `workflow_dispatch` と 06:30 JST・cron-job.org を記載。**`{"ref":"main"}` の記述はリポジトリ内には無く**、GitHub dispatch の運用として外側で設定される想定。 |
| README「直近 24 時間分のダイジェスト」 | 収集窓は `HOURS_WINDOW=24`。ただし **通常実行のダイジェスト内容は当実行の新規 `saved` のみ**（上記 9.6）。 |
| README「重要度3＋業界動向」再要約 | 現行コードの `is_fallback_candidate` は **`要約未処理` タグのみ**。 |
| 関連報道リンク | dedup で付く `related_sources` は **当実行のダイジェスト/Markdown にのみ**反映；Notion 記事 DB にはプロパティとして保存されない。 |

---

*最終更新の根拠: リポジトリ `main` 系ツリー上の Python / YAML / ワークフロー。料金の円建て数値は運用観測でありコードからは検証できない。*