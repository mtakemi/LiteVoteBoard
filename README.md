# LiteVoteBoard

提案を投稿し、参加者が賛成 (Upvote) / 反対 (Downvote) とコメントを付けられる軽量なWebサービスです。

## 画面

| 人気の提案(一覧) | 提案の詳細とコメント |
| --- | --- |
| <img src="docs/screenshots/list.png" alt="人気の提案の一覧。状態の札が付き、カテゴリ・対応中か完了か・並び順で切り替えられる" width="420"> | <img src="docs/screenshots/detail.png" alt="提案の詳細。賛成・反対のボタン、Markdown の本文、状態の履歴、コメント欄" width="420"> |

| 提案の投稿(Markdown のプレビュー) | ダークモード(OS の設定に追従) |
| --- | --- |
| <img src="docs/screenshots/submit.png" alt="提案の投稿フォーム。本文の Markdown をプレビューしている" width="420"> | <img src="docs/screenshots/detail-dark.png" alt="ダークモードで表示した提案の詳細" width="420"> |

## 特長

- **軽い** — 公開ページは静的HTMLとして書き出し、nginx が直接返します。閲覧だけなら Python にも DB にも届きません
- **依存が少ない** — Python の依存は8つ。フロントは素の CSS と小さな JS だけで、npm・ビルド工程・外部CDNを使いません
- **ログインはパスキーかパスワード** — メールアドレスなどの個人情報は集めません
- **Markdown と添付** — 本文とコメントは Markdown で書け、画像・動画・ファイルを貼り付けやドラッグ&ドロップで添付できます
- **日本語と英語** — 言語は閲覧者ごとに切り替えられ、ログイン中はアカウントに保存されます
- **分類と検索** — 提案はカテゴリ(管理者が用意)とタグ(投稿者が自由に付ける)で分けられ、タイトル・本文・コメントから検索もできます
- **状態と並び順** — 提案に「検討中・対応予定・対応済み・見送り」などの状態を付けられ、一覧は人気・新着・最近の動き・コメント数・票が少ない順で並べ替えられます
- **管理機能** — カテゴリとユーザーの管理、投稿の非表示、編集履歴の確認
- **DB は SQLite** — SQLAlchemy 経由なので、接続URLを変えるだけで PostgreSQL などへ移れます
- **プラグイン** — イベント・フィルター・スロットのフックで機能を足せます

## すぐに試す

Docker があれば、ソースを取得せずに Docker Hub のイメージで動きます。
空のフォルダーで、構成ファイル `compose.yaml` と設定ファイル `.env` を用意して起動します。
`<パスワード>` は管理者のパスワード(8文字以上)に置き換えてください。

```bash
curl -fsSL -o compose.yaml https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
printf 'LVB_ORIGIN=http://localhost:8080\nLVB_COOKIE_SECURE=0\nLVB_ADMIN_PASSWORD=<パスワード>\n' > .env
docker compose up -d
```

PowerShell の場合(`curl` ではなく `curl.exe` と書きます):

```powershell
curl.exe -fsSL -o compose.yaml https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
"LVB_ORIGIN=http://localhost:8080", "LVB_COOKIE_SECURE=0", "LVB_ADMIN_PASSWORD=<パスワード>" | Set-Content .env
docker compose up -d
```

http://localhost:8080 を開き、ユーザー名 `admin` と決めたパスワードでログインすると管理者として使えます。
終わったら同じフォルダーで `docker compose down -v` を実行すると、データごと消せます。

- これは手元で試すための設定です(HTTP で動かすため Cookie の Secure 属性を外しています)
- 管理者のパスワードは `.env` とコンテナの環境変数に残ります。試した後も使い続けるなら、ログイン後にパスワードを変更し、`.env` から `LVB_ADMIN_PASSWORD` の行を消してください
- 本番環境への導入と、ソースから動かす開発環境は [導入と設定](docs/setup.md) を見てください

## ドキュメント

| ドキュメント | 内容 |
| --- | --- |
| [導入と設定](docs/setup.md) | 開発環境での起動とテスト、本番環境(`compose.prod.yaml`・Docker Hub のイメージ)、初期管理者、nginx 構成、環境変数 |
| [機能](docs/features.md) | 提案の状態、一覧の並び順、カテゴリ、Markdown と添付ファイル、検索、自分の投稿、投稿の編集、多言語、パスキー、ユーザー管理 |
| [設計](docs/architecture.md) | 構成と技術選定、静的HTMLキャッシュの仕組み、言語の追加、セキュリティ上の設計、既知の制限 |
| [プラグイン](docs/plugins.md) | プラグインの書き方と、使えるフックの一覧 |

## ライセンス

MIT
