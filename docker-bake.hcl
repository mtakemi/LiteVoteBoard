# Docker Hub に公開するイメージのビルド定義(docker buildx bake)。
#
#   $env:VERSION = "0.1.0"                         # PowerShell。bash なら VERSION=0.1.0 を前に付ける
#   docker buildx bake -f docker-bake.hcl          # ビルドだけ(確認用)
#   docker buildx bake -f docker-bake.hcl --push   # amd64 / arm64 をビルドして push
#
# -f を必ず付ける。付けないと compose.yaml(開発用)も読み込まれて定義が混ざる。
# app と web は必ず同じ VERSION で組にして push する(静的ファイルのハッシュ付きURLが一致するように)。

variable "VERSION" {
  default = ""
  validation {
    condition     = can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", VERSION))
    error_message = "VERSION に公開するバージョン(例 0.1.0)を指定してください。pyproject.toml の version と合わせます。"
  }
}

# 公開先。フォークして自分のアカウントに push するときは REPO を変える
variable "REPO" {
  default = "mtakemi/litevoteboard"
}

# 1 にすると latest タグも付ける(最新の安定版を出すとき)
variable "LATEST" {
  default = "1"
}

group "default" {
  targets = ["image-app", "image-web"]
}

target "_common" {
  context   = "."
  platforms = ["linux/amd64", "linux/arm64"]
  args      = { VERSION = VERSION }
}

target "image-app" {
  inherits = ["_common"]
  target   = "app"
  tags     = concat(["${REPO}:${VERSION}"], LATEST == "1" ? ["${REPO}:latest"] : [])
}

target "image-web" {
  inherits = ["_common"]
  target   = "web"
  tags     = concat(["${REPO}-web:${VERSION}"], LATEST == "1" ? ["${REPO}-web:latest"] : [])
}
