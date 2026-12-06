# LiteVoteBoard

提案を投稿し、参加者が賛成 (Upvote) / 反対 (Downvote) とコメントを付けられる軽量なWebサービスです。
公開ページは静的HTMLとして書き出し、nginx が直接返すので、閲覧だけなら Python にも DB にも届きません。

A lightweight web service for posting proposals that people can upvote, downvote and comment on (Japanese / English UI).

- ソースコードとドキュメント: https://github.com/mtakemi/LiteVoteBoard
- ライセンス: MIT

![提案の一覧](https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/docs/screenshots/list.png)

## 特長

- **軽い** — 公開ページは静的HTML。DB は SQLite で、外部のDBサーバーは要りません
- **ログインはパスキーかパスワード** — メールアドレスなどの個人情報は集めません
- **Markdown と添付** — 本文とコメントは Markdown。画像・動画・ファイルを添付できます
- **状態と並び順** — 「検討中・対応予定・対応済み・見送り」などの状態、人気・新着・最近の動きなどの並び順
- **分類と検索** — カテゴリ・タグ・キーワード検索
- **日本語と英語** — 閲覧者ごとに切り替え
- **プラグイン** — イベント・フィルター・スロットのフックで機能を足せます

## イメージ

| イメージ | 中身 |
| --- | --- |
| `mtakemi/litevoteboard` (このイメージ) | アプリ本体 (Python / Starlette) |
| [`mtakemi/litevoteboard-web`](https://hub.docker.com/r/mtakemi/litevoteboard-web) | nginx と静的ファイル。外部に公開するのはこちら |

**2つは必ず同じバージョンの組で使ってください。** 静的ファイルのURLにはハッシュが付いており、バージョンが違うと CSS や JS が読み込めません。
単体では動かさず、下の `compose.prod.yaml` で組にして起動します。

- 対応アーキテクチャ: `linux/amd64`, `linux/arm64`
- タグ: バージョン番号 (`0.1.0` など) と `latest`。本番ではバージョン番号で固定することを推奨します

## すぐに試す

空のフォルダーで次を実行します。`<パスワード>` は管理者のパスワード(8文字以上)に置き換えてください。

```bash
curl -fsSL -o compose.yaml https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
printf 'LVB_ORIGIN=http://localhost:8080\nLVB_COOKIE_SECURE=0\nLVB_ADMIN_PASSWORD=<パスワード>\n' > .env
docker compose up -d
```

Windows の PowerShell では [README](https://github.com/mtakemi/LiteVoteBoard#すぐに試す) の手順を使ってください。

http://localhost:8080 を開き、ユーザー名 `admin` と決めたパスワードでログインします。`docker compose down -v` でデータごと消せます。
これは HTTP で手元で試すための設定です。公開するときは次の手順で `.env` を使ってください。

## 使い方

`compose.prod.yaml` と設定ファイル `.env` の2つを置いて起動します。

```bash
mkdir litevoteboard && cd litevoteboard
curl -fsSLO https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/.env.example
# .env を書き換える(最低限 LVB_ORIGIN。初期管理者を作るなら LVB_ADMIN_PASSWORD も)
docker compose -f compose.prod.yaml up -d
```

既定では `127.0.0.1:8080` で待ち受けます。HTTPS は前段のリバースプロキシ(Caddy など)で終端し、ここへ転送してください。

### 主な設定 (`.env`)

| 変数 | 内容 |
| --- | --- |
| `LVB_ORIGIN` | 公開URL(例 `https://vote.example.com`)。**必須**。パスキーはこの値に紐付きます |
| `LVB_VERSION` | 使うイメージのバージョン(例 `0.1.0`) |
| `LVB_ADMIN_USERNAME` / `LVB_ADMIN_PASSWORD` | 管理者が1人もいないときだけ、この名前とパスワードで管理者を作ります。作成後は `LVB_ADMIN_PASSWORD` を消してください |
| `LVB_SITE_NAME` | サイト名 |
| `LVB_DEFAULT_LANG` | 既定の言語 (`ja` / `en`) |
| `LVB_OPEN_REGISTRATION` | `0` で新規登録を止める |
| `LVB_BIND` / `LVB_PORT` | nginx を公開するアドレスとポート(既定 `127.0.0.1` / `8080`) |
| `LVB_COOKIE_SECURE` | HTTPS なら `1`(既定)。HTTP だけで試すときは `0` |

すべての設定は [.env.example](https://github.com/mtakemi/LiteVoteBoard/blob/main/.env.example) にあります。

### データ

DB・書き出した静的HTML・アップロードは、ボリューム `litevoteboard-data`(コンテナ内 `/data`)にだけ書き込まれます。バックアップはこのボリュームを丸ごと取ってください。
コンテナはルートファイルシステムを読み取り専用にし、root 以外のユーザーで動きます。

### 更新

`.env` の `LVB_VERSION` を書き換えてから、次を実行します。

```bash
docker compose -f compose.prod.yaml pull
docker compose -f compose.prod.yaml up -d
```

### 管理者にする

```bash
docker compose -f compose.prod.yaml exec -T app python -m litevoteboard promote <ユーザー名>
```

## ドキュメント

- [導入と設定](https://github.com/mtakemi/LiteVoteBoard/blob/main/docs/setup.md)
- [機能](https://github.com/mtakemi/LiteVoteBoard/blob/main/docs/features.md)
- [設計](https://github.com/mtakemi/LiteVoteBoard/blob/main/docs/architecture.md)
- [プラグイン](https://github.com/mtakemi/LiteVoteBoard/blob/main/docs/plugins.md)
