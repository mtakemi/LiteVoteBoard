# 2つのイメージを作る
#   web: 静的ファイルと設定を焼き込んだ nginx   (docker build --target web .)
#   app: Python アプリ本体                       (docker build --target app . / 既定)
# アプリが付ける静的ファイルのハッシュ付きURLと nginx の中身が一致するよう、同じソースから作る。
# Docker Hub 向けのビルドと push は docker-bake.hcl で行う(docs/setup.md 参照)。

# イメージに付けるバージョン(docker-bake.hcl から渡す。手元でのビルドは dev)
ARG VERSION=dev

# --- nginx ---------------------------------------------------------------
FROM nginx:1.27-alpine AS web
ARG VERSION
LABEL org.opencontainers.image.title="LiteVoteBoard" \
      org.opencontainers.image.description="提案に投票・コメントできる、静的HTMLキャッシュ付きの軽量Webサービス" \
      org.opencontainers.image.source="https://github.com/mtakemi/LiteVoteBoard" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY src/litevoteboard/static /srv/static

# --- アプリ ---------------------------------------------------------------
FROM python:3.13-slim AS app
ARG VERSION
LABEL org.opencontainers.image.title="LiteVoteBoard" \
      org.opencontainers.image.description="提案に投票・コメントできる、静的HTMLキャッシュ付きの軽量Webサービス" \
      org.opencontainers.image.source="https://github.com/mtakemi/LiteVoteBoard" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    LVB_DATA_DIR=/data

WORKDIR /app

# EXTRAS=dev でテスト用の依存も入る(本番ビルドでは指定しない)
ARG EXTRAS=""
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".${EXTRAS:+[$EXTRAS]}"

RUN useradd --system --uid 10001 app && mkdir -p /data && chown app /data
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/me', timeout=4)"]
CMD ["uvicorn", "litevoteboard.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
