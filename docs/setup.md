# 導入と設定

開発環境での起動、本番環境への導入、nginx 経由での運用、環境変数の一覧です。

## 開発環境での起動

ソースを変更して動かす場合です。試すだけなら [README](../README.md#すぐに試す) の手順で、ソースを取得せずに動かせます。

```bash
git clone https://github.com/mtakemi/LiteVoteBoard.git
cd LiteVoteBoard
```

```bash
docker compose up -d --build
```

http://127.0.0.1:8000 を開き、ユーザー登録してから管理者にします。

```bash
docker compose exec -T app python -m litevoteboard promote <ユーザー名>
```

```bash
docker compose exec -T app python -m litevoteboard add-category ui 画面
```

テスト:

```bash
docker compose run --rm -T app pytest
```

`compose.yaml` は開発用です(ソースをマウントし、テスト用の依存も入る)。

## 本番環境

本番は `compose.prod.yaml` を使います。ソースはイメージに焼き込まれ、外部に出るのは nginx だけです。
設定は `.env` に書きます。設定例 [.env.example](../.env.example) をコピーし、最低限 `LVB_ORIGIN` を書き換えてください。

### Docker Hub のイメージを使う

ソースを取得せずに動かせます。必要なのは `compose.prod.yaml` と `.env` の2つだけです。

```bash
mkdir litevoteboard && cd litevoteboard
curl -fsSLO https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/.env.example
# .env の LVB_ORIGIN などを書き換える
docker compose -f compose.prod.yaml up -d
```

- イメージは `mtakemi/litevoteboard`(アプリ)と `mtakemi/litevoteboard-web`(nginx)の2つで、amd64 と arm64 に対応しています
- バージョンは `.env` の `LVB_VERSION` で固定します。更新するときは書き換えてから `pull` し、`up -d` し直します。
  アプリと nginx は必ず同じバージョンの組で使います(静的ファイルのURLを合わせるため)

```bash
docker compose -f compose.prod.yaml pull
docker compose -f compose.prod.yaml up -d
```

- nginx の設定はイメージに焼き込まれています。変えたい場合は [deploy/nginx.conf](../deploy/nginx.conf) を取得して書き換え、
  別の compose ファイルで `/etc/nginx/conf.d/default.conf` にマウントし、`-f compose.prod.yaml -f <そのファイル>` で起動してください(`-f` を使うと `compose.override.yaml` は自動では読み込まれません)

### ソースからビルドする

```bash
cp .env.example .env
```

```bash
docker compose -f compose.prod.yaml up -d --build
```

ビルドしたイメージにも Docker Hub と同じ名前(タグは `.env` の `LVB_VERSION`)が付きます。

### Docker Hub に公開する(メンテナー向け)

[docker-bake.hcl](../docker-bake.hcl) で、amd64 / arm64 のアプリと nginx のイメージを同じバージョンの組で作って push します。

1. `pyproject.toml` の `version` を上げてコミットし、同じ番号の git タグ(例 `v0.1.0`)を付ける
2. `docker login` する(Docker Hub のアクセストークンを使う)
3. バージョンを指定してビルドと push を行う

```powershell
$env:VERSION = "0.1.0"
docker buildx bake -f docker-bake.hcl --push
```

- `-f docker-bake.hcl` は省略しないでください(省略すると開発用の `compose.yaml` も読み込まれます)
- 既定で `latest` タグも付け替えます。古い版の修正版を出すときなど、`latest` を動かしたくない場合は `$env:LATEST = "0"` を指定します
- フォークして自分のアカウントに公開するときは `$env:REPO = "<ユーザー名>/litevoteboard"` を指定し、使う側は `.env` に `LVB_IMAGE` を書きます
- Docker Hub の各リポジトリの説明文は [docs/dockerhub/](dockerhub/) にあります。内容を変えたら、Docker Hub の各リポジトリの画面で Overview に貼り直します。短い説明(100文字以内)は次のとおりです
  - `mtakemi/litevoteboard`: `提案に賛成・反対とコメントを付けられる軽量Webサービス(アプリ)。-web と同じバージョンで使う`
  - `mtakemi/litevoteboard-web`: `LiteVoteBoard の nginx と静的ファイル。mtakemi/litevoteboard と同じバージョンで使う`

### 初期管理者

`.env` に `LVB_ADMIN_PASSWORD`(と必要なら `LVB_ADMIN_USERNAME`、既定は `admin`)を書いて起動すると、
管理者が1人もいない場合に限り、その名前とパスワードで管理者が作られます。

- 作られるのは最初の1回だけです。以後の起動では何もしないので、管理画面で変えたパスワードが `.env` の値に戻ることはありません。
  管理者の名前を変えたり削除したりしても作り直されません
- 同じ名前の一般ユーザーが既にいる場合は、その人を管理者にはせず、エラーで起動を止めます
- **ログインしたらパスワードを変更し、`.env` から `LVB_ADMIN_PASSWORD` を消してください**
  (コンテナの環境変数は `docker inspect` などで見えるため)
- 名前やパスワードが条件(名前は半角英小文字・数字・_ の3〜20文字、パスワードは8文字以上)を満たさないと起動しません

`.env` を使わず、登録済みのユーザーを管理者にすることもできます。

```bash
docker compose -f compose.prod.yaml exec -T app python -m litevoteboard promote <ユーザー名>
```

- HTTPS は前段のリバースプロキシ(Caddy やロードバランサーなど)で終端し、`127.0.0.1:8080` へ転送してください。
  前段には `X-Forwarded-For` を付けさせます(Caddy などは既定で付けます)。nginx はプライベートアドレスからの
  接続に限ってこのヘッダーを信用し、ログインなどの回数制限を利用者ごとのIPで数えます
- 前段を置かずに直接公開する場合は、[deploy/nginx.conf](../deploy/nginx.conf) の `set_real_ip_from` の行を消してください
  (利用者がヘッダーを偽って回数制限を逃れられるため)
- `Dockerfile` は2つのイメージを作ります。`app`(Python)と、静的ファイルと `deploy/nginx.conf` を焼き込んだ `web`(nginx)です
- コンテナはルートファイルシステムを読み取り専用にし、権限を落として動かします。書き込むのはボリューム `litevoteboard-data`(DB・静的HTML・アップロード)だけです
- バックアップはこのボリュームを丸ごと取ります
- ソースからビルドしている場合、コードを更新したら `--build` を付けて起動し直します

## nginx 経由で動かす(開発環境)

```bash
docker compose --profile nginx up -d
```

http://127.0.0.1:8080 では [deploy/nginx.conf](../deploy/nginx.conf) の `try_files` により、
生成済みのページは nginx がディスクから返し、Python は呼ばれません。
この構成では `FORWARDED_ALLOW_IPS=*` を設定してください(レート制限が接続元IPを正しく見るため)。

全ページをまとめて書き出すこともできます。

```bash
docker compose exec -T app python -m litevoteboard build
```

## 設定(環境変数)

| 変数 | 既定値 | 内容 |
| --- | --- | --- |
| `LVB_DATA_DIR` | `data` | DB・秘密鍵・静的HTMLの置き場所 |
| `LVB_DATABASE_URL` | `sqlite:///<data>/litevoteboard.db` | SQLAlchemy の接続URL |
| `LVB_SITE_DIR` | `<data>/site` | 静的HTMLの出力先 |
| `LVB_SITE_NAME` | `LiteVoteBoard` | サイト名 |
| `LVB_DEFAULT_LANG` | `ja` | 言語を選んでいない閲覧者に見せる言語 |
| `LVB_ORIGIN` | (なし) | 公開URLのオリジン。パスキーに必須(`https://...`) |
| `LVB_SECRET_KEY` | 自動生成して `<data>/secret_key` に保存 | セッション署名用の鍵 |
| `LVB_COOKIE_SECURE` | `0` | HTTPS で公開するときは `1` |
| `LVB_STATIC_CACHE` | `1` | `0` で静的HTMLを使わず毎回描画 |
| `LVB_LIST_PURGE_INTERVAL` | `5` | 一覧ページを作り直す最短間隔(秒)。`0` で即時 |
| `LVB_PAGE_SIZE` | `20` | 一覧の1ページあたりの件数 |
| `LVB_OPEN_REGISTRATION` | `1` | `0` で新規登録を止める |
| `LVB_PLUGINS` | (なし) | 読み込むプラグインのモジュール名(カンマ区切り) |
| `LVB_ADMIN_USERNAME` | `admin` | 初期管理者の名前 |
| `LVB_ADMIN_PASSWORD` | (なし) | 指定すると、管理者がいないときに初期管理者を作る。作成後は消す |
| `LVB_MAX_IMAGE_MB` | `10` | 画像1枚の上限 |
| `LVB_MAX_VIDEO_MB` | `100` | 動画1本の上限 |
| `LVB_MAX_FILE_MB` | `25` | 添付ファイル1つの上限 |
| `LVB_UPLOAD_QUOTA_MB` | `500` | 1人が24時間にアップロードできる合計 |
