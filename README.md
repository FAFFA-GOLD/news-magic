# AIニュース・デイリーパイプライン

システム全体の設計・処理フロー・設定一覧は [docs/SYSTEM_OVERVIEW.md](docs/SYSTEM_OVERVIEW.md) を参照してください。

RSS から AI 関連ニュースを毎朝集め、**日本語要約付き**で Notion に保存し、カテゴリ別の**朝ダイジェスト**を自動作成する GitHub Actions 向けパイプラインです。

## できること

- `feeds.yaml` に定義した幅広い AI ソースを巡回（海外ラボ、国内メディア、HN/Lobsters、料金・キャンペーン系キーワード RSS など）
- 新規記事ごとに **日本語要約（2〜4文）・重要度 1〜5・カテゴリ・タグ** を付与（LLM / 未設定時は RSS 要約で代替）
- Notion データベースへ URL 重複なしで保存
- 直近 24 時間分をカテゴリ別・重要度順にまとめた **AIダイジェスト YYYY-MM-DD** を Notion の **AIダイジェスト** データベースに 1 行（ページ）として作成（DB が無い場合は従来どおり親ページ直下の子ページ）
- （任意）Slack / Discord などへ `DIGEST_WEBHOOK_URL` で投稿
- LLM 失敗時はタグ **要約未処理** を付与し、後から `--reanalyze-fallback` で再要約可能

## クイックスタート

### 1. Gemini API キー（推奨・安価）

1. [Google AI Studio](https://aistudio.google.com/apikey) で API キーを発行
2. GitHub リポジトリの **Settings → Secrets → Actions** に `GEMINI_API_KEY` を登録

`GEMINI_MODEL` 未設定・空文字のときの既定モデルは **`gemini-3.1-flash-lite`** です。Variable を設定した場合はそのモデル ID を使います。指定モデルが 404 のときは ListModels の候補から 1 回だけ再選択します。空の Repository Variable は未設定扱いです。
Gemini は **responseSchema** で JSON を強制し、`maxOutputTokens` 既定 8192。要約は思考トークンを使わない短い JSON なので、Gemini 3 系には `thinkingLevel` だけを送ります。`gemini-3.1-flash-lite` は **`minimal`**（API が許す最小。思考ほぼなし）です。このモデルに `thinkingBudget` を送ると 400 になるため使いません。
Gemini 呼び出しは既定で **4 秒間隔**（`GEMINI_PACE_SECONDS`、無料枠の RPM 対策）。

### 2. Notion インテグレーション

1. [Notion Integrations](https://www.notion.so/my-integrations) でインテグレーションを作成し **Internal Integration Token** を取得 → `NOTION_TOKEN`
2. ダイジェストや DB を置きたい **親ページ** を開き、右上「…」→「コネクト」でインテグレーションを追加
3. 親ページの URL からページ ID をコピー → `NOTION_PARENT_PAGE_ID`
4. ローカルまたは CI で DB を作成:

```bash
export NOTION_TOKEN=secret_...
export NOTION_PARENT_PAGE_ID=xxxxxxxx...
pip install -r requirements.txt
python setup_notion_db.py
```

出力された `NOTION_DATABASE_ID` を GitHub Secrets に登録。

#### Notion プロパティ一覧

| プロパティ | 型 |
|-----------|-----|
| タイトル | title |
| 要約 | rich text |
| 重要度 | number |
| カテゴリ | select（新モデル / ツール・サービス / お得情報・料金 / 研究 / 業界動向 / 国内） |
| タグ | multi-select |
| ソース | select |
| URL | url |
| 公開日 | date |
| 取得日 | date |

#### ダイジェスト用データベース（AIダイジェスト）

親ページ（`NOTION_PARENT_PAGE_ID`）の子として **AIダイジェスト** という名前のデータベースを置くと、日次ダイジェストはその中の行として作成されます（インテグレーションに DB を接続してください）。

| プロパティ | 型 | 説明 |
|-----------|-----|------|
| タイトル | title | 例: `AIダイジェスト 2026-12-14` |
| 日付 | date | ダイジェスト対象日（JST、日付のみ） |
| 既読 | checkbox | 作成時は `false`。Notion 上で読んだらチェック（再実行で本文更新しても **既読は維持**） |

データベース ID は **設定しなくても構いません**。`NOTION_DIGEST_DATABASE_ID` が未設定のときは、親ページの直下にある `child_database` タイトル **AIダイジェスト** を API で自動検出します。見つからない場合のみ、従来の「親ページ直下の子ページ」にフォールバックし、ログに警告を出します。

任意の Repository **Variable**: `NOTION_DIGEST_DATABASE_ID`（自動検出を使わない場合や複数 DB があるときの明示指定）

### 3. GitHub Secrets（必須・任意）

| Secret / Variable | 必須 | 説明 |
|-------------------|------|------|
| `GEMINI_API_KEY` | 推奨 | 要約用（未設定時は RSS 抜粋のみ） |
| `NOTION_TOKEN` | 本番推奨 | Notion インテグレーション |
| `NOTION_DATABASE_ID` | 本番推奨 | 記事 DB |
| `NOTION_PARENT_PAGE_ID` | 推奨 | ダイジェスト親ページ（記事 DB・ダイジェスト DB の親） |
| `OPENAI_API_KEY` | 任意 | Gemini が無い場合の互換 API（xAI 等は `OPENAI_BASE_URL` / `OPENAI_MODEL` も） |
| `DIGEST_WEBHOOK_URL` | 任意 | Slack incoming webhook 等 |

Repository **Variables**（任意）: `GEMINI_MODEL`, `GEMINI_PACE_SECONDS`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `NOTION_DIGEST_DATABASE_ID`  
未設定・空文字の Variable はコード側のデフォルトが使われます（ダイジェスト DB ID 未設定時は親ページ配下の **AIダイジェスト** DB を自動検出）。

同一ニュースの複数報道を Gemini 要約前にまとめる（**タイトル類似度**、LLM 追加呼び出しなし）:

| Variable | 既定 | 説明 |
|----------|------|------|
| `STORY_DEDUP_ENABLED` | `1` | `0` / `false` で無効 |
| `STORY_DEDUP_THRESHOLD` | `0.75` | 見出しの類似度しきい値（高いほど厳しく同一判定） |
| `COLLECT_POOL_MULTIPLIER` | `2` | フィードあたりの取得上限倍率（重複除外分のバックフィル用） |

### 4. ローカル dry-run（キー不要）

```bash
pip install -r requirements.txt
python -m ai_news.pipeline --dry-run
```

フィード取得とダイジェスト出力まで動作確認できます。

### 5. フィードの追加・停止

`feeds.yaml` の `feeds` リストに `source` と `url` を追加してください。

| フィールド | 既定 | 説明 |
|-----------|------|------|
| `enabled` | `true` | `false` にすると日次収集の対象外（定義は残す。将来の再有効化用） |
| `max_entries` | 環境変数 `MAX_ENTRIES_PER_FEED`（既定 25） | そのフィードの**基準**件数。日次収集では `max_entries`（または既定）× `COLLECT_POOL_MULTIPLIER` 件まで RSS を読み、Notion/ストーリー重複除外後のバックフィル用プールを確保する |

例: `max_entries: 10` かつ `COLLECT_POOL_MULTIPLIER=2` のフィードは最大 20 件まで取得。未指定フィードは `25 × 2 = 50` 件まで。

一時停止するだけなら該当行に `enabled: false` を付けてください（エントリを削除する必要はありません）。再有効化は `enabled: false` を削除するか `enabled: true` に戻すだけです。

変更後:

```bash
python scripts/verify_feeds.py
```

`verify_feeds.py` は有効なフィードのみ HTTP 検証し、無効なフィードは `SKIP` 表示で失敗扱いにしません。

## GitHub Actions

ワークフロー: `.github/workflows/ai-news-daily.yml`

- **定期実行**: GitHub Actions の `schedule` は使わない。毎日 **06:30 JST** は外部の cron-job.org が `workflow_dispatch` を起動する（GitHub の遅延 cron と二重実行しないため）
- **手動実行**: `workflow_dispatch`（`reanalyze_fallback=true` で要約未処理行の再要約＋当日ダイジェスト更新）
- **Python**: 3.12
- **失敗時**: 候補があるのに 0 件保存、または LLM がほぼ全件失敗した場合は exit code 1

### ダイジェスト表示

Notion 上の各ダイジェスト行（ページ本文）は `heading_2`・`bulleted_list_item`（タイトルリンク・重要度・要約）で構成されます。Webhook / ログ出力のみ Markdown です。`要約未処理` タグ付きは末尾セクションに分離されます。一覧は **AIダイジェスト** データベースで **日付** や **既読** で整理できます。

### 既存行のテキストクリーンアップ

`python -m ai_news.pipeline --cleanup-text` または Actions で `cleanup_text=true`（LLM 不使用）。

### フォールバック記事の再要約

初回実行で Gemini モデル未設定などにより RSS フォールバックになった行（タグ `要約未処理`、または 重要度3＋業界動向）は、次で再処理できます。

```bash
python -m ai_news.pipeline --reanalyze-fallback
```

GitHub Actions では **Run workflow** → `reanalyze_fallback` にチェック。

## コストの目安

- **GitHub Actions**: パブリックリポジトリなら無料枠内が一般的（1 回あたり数分・日 1 回。起動は cron-job.org。GitHub `schedule` は無効）
- **Gemini**: 既定は `gemini-3.1-flash-lite`、要約の思考レベルは `minimal`。新規記事数 × 短文 JSON で、数十件/日想定なら **月数円〜数十円程度**（モデルとトークン量で変動）
- **Notion**: 無料プランで十分なことが多い

## ディレクトリ構成

```
feeds.yaml              # RSS ソース一覧
ai_news/                # パイプライン本体
setup_notion_db.py      # Notion DB 初回作成
scripts/verify_feeds.py # フィード死活確認
```

## 検証時に落としたソース（代替あり）

公式 RSS が 404/410、またはエントリ 0 のため `feeds.yaml` には含めていません。必要なら Google News ウィジェット RSS 等で代替してください。

- Anthropic / Mistral / Meta AI / xAI の公式ブログ RSS（404 または 403）→ Google News 検索 RSS で代替
- `blog.google/feed/`（パースエラー）→ `blog.google/technology/ai/rss/`
- Microsoft AI ブログ（410）→ Microsoft Research フィード
- Mistral 公式 RSS、Cohere、Replicate、LangChain、Stability AI、Groq、xAI 直接 RSS
- ArXiv cs.AI / cs.LG（当環境では 0 件）
- hnrss の複雑なクエリは 502 になることがあり → シンプルなクエリに変更済み
- GIGAZINE RSS（0 件・パース失敗）
- VentureBeat（429 レート制限）
- Import AI Substack（403）

## ライセンス

リポジトリオーナーに従います。