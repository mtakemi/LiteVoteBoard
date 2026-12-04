# LiteVoteBoard (web)

[LiteVoteBoard](https://hub.docker.com/r/mtakemi/litevoteboard) の nginx イメージです。
静的ファイルと nginx の設定を焼き込んであり、書き出された静的HTMLとアップロードを直接返し、それ以外をアプリへ転送します。

nginx image for LiteVoteBoard, a lightweight proposal voting service. Use it together with `mtakemi/litevoteboard` of the same version.

- ソースコードとドキュメント: https://github.com/mtakemi/LiteVoteBoard
- ライセンス: MIT

## 使い方

**単体では動きません。** アプリのイメージ [`mtakemi/litevoteboard`](https://hub.docker.com/r/mtakemi/litevoteboard) と**同じバージョンの組で**、`compose.prod.yaml` から起動してください。
静的ファイルのURLにはハッシュが付いており、バージョンが違うと CSS や JS が読み込めません。

```bash
mkdir litevoteboard && cd litevoteboard
curl -fsSLO https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/compose.prod.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/mtakemi/LiteVoteBoard/main/.env.example
# .env を書き換える(最低限 LVB_ORIGIN)
docker compose -f compose.prod.yaml up -d
```

手順と設定の詳細は [`mtakemi/litevoteboard`](https://hub.docker.com/r/mtakemi/litevoteboard) と [導入と設定](https://github.com/mtakemi/LiteVoteBoard/blob/main/docs/setup.md) を見てください。

- 対応アーキテクチャ: `linux/amd64`, `linux/arm64`
- タグ: バージョン番号 (`0.1.0` など) と `latest`

## nginx の設定を変える

設定は `/etc/nginx/conf.d/default.conf` に焼き込まれています。アップロードの上限を上げる、前段のプロキシを置かずに直接公開するなどで変える場合は、
[deploy/nginx.conf](https://github.com/mtakemi/LiteVoteBoard/blob/main/deploy/nginx.conf) を取得して書き換え、別の compose ファイル(例 `compose.nginx.yaml`)でマウントします。

```yaml
services:
  nginx:
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
```

`-f` で両方を指定して起動します(`-f` を使うと `compose.override.yaml` は自動では読み込まれません)。

```bash
docker compose -f compose.prod.yaml -f compose.nginx.yaml up -d
```
