"""画像・動画・添付ファイルのアップロード。

安全のための方針:
* 種類はファイル名や送信側の Content-Type ではなく、中身の先頭バイトで判定する
* ブラウザ内で表示するのは、判定できたラスター画像 (PNG/JPEG/GIF/WebP) と動画 (MP4/WebM) だけ。
  それ以外(SVG・HTML を含む)は許可した拡張子だけを受け付け、必ずダウンロードさせる
* 画像は位置情報などのメタデータ(EXIF/XMP/テキスト)を取り除いてから保存する。JPEG の向きの情報だけは残す
* 保存先のパスはランダムなトークンから組み立てる。元のファイル名は無害化して表示に使うだけ

保存場所(<data>/media 以下。nginx はここを直接返す):
    i/<token>.<ext>          画像
    v/<token>.<ext>          動画
    f/<token>/<ファイル名>    その他(URLの最後がそのままダウンロード時の名前になる)
非表示にした投稿のファイルは <data>/media_hidden に移す(URLを知っていても見られない)。
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import struct
import time
import unicodedata
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import func, or_, select, true, update
from sqlalchemy.orm import Session

from .core import AppContext
from .hooks import Invalid
from .models import Attachment, Comment, utcnow

IMAGE, VIDEO, FILE = "i", "v", "f"

CONTENT_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "mp4": "video/mp4",
    "webm": "video/webm",
}

# 添付ファイルとして受け付ける拡張子(ダウンロード専用)。実行ファイルやHTMLは受け付けない
FILE_EXTENSIONS = frozenset(
    """
    pdf txt md csv tsv json log rtf
    doc docx xls xlsx ppt pptx odt ods odp key pages numbers
    zip 7z gz tgz tar
    mp3 m4a wav ogg flac
    heic heif avif svg mov
    """.split()
)

# ftyp を持つが動画ではない(静止画・音声の)ブランド。これらは添付ファイルとして扱う
_HEIF_BRANDS = {
    b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis",
    b"M4A ", b"M4B ", b"M4P ",
}

TOKEN_RE = re.compile(r"/media/[ivf]/([A-Za-z0-9_-]{22})")
_SERVE_RE = re.compile(
    r"(?:(?P<kind>[iv])/(?P<token>[A-Za-z0-9_-]{22})\.(?P<ext>png|jpg|gif|webp|mp4|webm)"
    r"|f/(?P<ftoken>[A-Za-z0-9_-]{22})/(?P<name>[^/\\]{1,120}))"
)
ORPHAN_TTL = timedelta(hours=24)


class BrokenImage(Exception):
    pass


# --- 種類の判定 -----------------------------------------------------------


def sniff(head: bytes) -> tuple[str, str] | None:
    """先頭バイトから (種類, 拡張子) を返す。表示してよい形式でなければ None。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return IMAGE, "png"
    if head.startswith(b"\xff\xd8\xff"):
        return IMAGE, "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return IMAGE, "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return IMAGE, "webp"
    if head[4:8] == b"ftyp" and head[8:12] not in _HEIF_BRANDS:
        return VIDEO, "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head[:64]:
        return VIDEO, "webm"
    return None


def safe_filename(name: str) -> str:
    """表示・ダウンロード用のファイル名。パスやURLとして悪さをしない文字だけ残す。"""
    name = unicodedata.normalize("NFKC", name or "")
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r"[^\w.\-]+", "_", name).strip("._")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = stem[: 80 - len(ext)] or "file"
    return f"{stem}.{ext.lower()}" if ext else stem


def extension(name: str) -> str:
    _, dot, ext = name.rpartition(".")
    return ext.lower() if dot else ""


# --- メタデータの除去 -----------------------------------------------------


def strip_metadata(ext: str, data: bytes) -> bytes:
    try:
        if ext == "jpg":
            return _strip_jpeg(data)
        if ext == "png":
            return _strip_png(data)
        if ext == "webp":
            return _strip_webp(data)
        return data  # GIF には位置情報を持つ仕組みが無い
    except (IndexError, struct.error, ValueError) as exc:
        raise BrokenImage() from exc


def _strip_jpeg(data: bytes) -> bytes:
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a jpeg")
    out = bytearray(b"\xff\xd8")
    orientation = None
    pos = 2
    while True:
        if data[pos] != 0xFF:
            raise ValueError("bad marker")
        marker = data[pos + 1]
        if marker == 0xFF:  # 詰め物
            pos += 1
            continue
        if marker == 0xDA or marker == 0xD9:  # 画像データの開始・終了。以降はそのまま
            if orientation:
                out += _exif_orientation_segment(orientation)
            out += data[pos:]
            return bytes(out)
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += data[pos : pos + 2]
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        segment = data[pos : pos + 2 + length]
        if len(segment) != 2 + length:
            raise ValueError("truncated")
        payload = segment[4:]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            orientation = _read_orientation(payload[6:]) or orientation
        # APP1 (EXIF/XMP), APP13 (IPTC), COM (コメント) は捨てる。APP2 (色の情報) などは残す
        if marker not in (0xE1, 0xED, 0xFE):
            out += segment
        pos += 2 + length


def _read_orientation(tiff: bytes) -> int | None:
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return None
    (ifd,) = struct.unpack(order + "I", tiff[4:8])
    (count,) = struct.unpack(order + "H", tiff[ifd : ifd + 2])
    for i in range(min(count, 512)):
        entry = tiff[ifd + 2 + i * 12 : ifd + 14 + i * 12]
        tag, kind = struct.unpack(order + "HH", entry[:4])
        if tag == 0x0112 and kind == 3:
            (value,) = struct.unpack(order + "H", entry[8:10])
            return value if 1 <= value <= 8 else None
    return None


def _exif_orientation_segment(orientation: int) -> bytes:
    """向き (Orientation) だけを持つ最小の EXIF。これが無いとスマホの写真が横倒しになる。"""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8)
    tiff += struct.pack(">H", 1) + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
    tiff += struct.pack(">I", 0)
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


_PNG_DROP = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"}


def _strip_png(data: bytes) -> bytes:
    out = bytearray(data[:8])
    pos = 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ValueError("truncated")
        if kind not in _PNG_DROP:
            out += data[pos:end]
        pos = end
        if kind == b"IEND":
            break
    return bytes(out)


def _strip_webp(data: bytes) -> bytes:
    chunks = bytearray()
    pos = 12
    while pos + 8 <= len(data):
        kind = data[pos : pos + 4]
        (length,) = struct.unpack("<I", data[pos + 4 : pos + 8])
        end = pos + 8 + length + (length & 1)
        if pos + 8 + length > len(data):
            raise ValueError("truncated")
        chunk = bytearray(data[pos:end])
        if kind == b"VP8X":
            chunk[8] &= ~0x0C & 0xFF  # EXIF と XMP を持つという印を消す
        if kind not in (b"EXIF", b"XMP "):
            chunks += chunk
        pos = end
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WEBP" + bytes(chunks)


# --- 保存・参照 -----------------------------------------------------------


def media_root(ctx: AppContext, hidden: bool = False) -> Path:
    return ctx.settings.data_dir / ("media_hidden" if hidden else "media")


def relative_path(att: Attachment) -> str:
    if att.kind == FILE:
        return f"f/{att.token}/{att.filename}"
    return f"{att.kind}/{att.token}.{att.ext}"


def url_of(att: Attachment) -> str:
    return "/media/" + quote(relative_path(att))


def markdown_of(att: Attachment) -> str:
    label = re.sub(r"[\[\]()\n]", "", att.filename)
    if att.kind == FILE:
        return f"[{label}]({url_of(att)})"
    return f"![{label}]({url_of(att)})"  # 動画も同じ書き方。表示時に <video> になる


def limit_bytes(ctx: AppContext, kind: str) -> int:
    s = ctx.settings
    mb = {IMAGE: s.max_image_mb, VIDEO: s.max_video_mb, FILE: s.max_file_mb}[kind]
    return mb * 1024 * 1024


def max_upload_bytes(ctx: AppContext) -> int:
    return max(limit_bytes(ctx, k) for k in (IMAGE, VIDEO, FILE))


def store(ctx: AppContext, user_id: int, tmp_path: Path, original_name: str) -> Attachment:
    """一時ファイルを検査して保存する。失敗したら Invalid。一時ファイルは必ず消える。"""
    try:
        size = tmp_path.stat().st_size
        if size == 0:
            raise Invalid("upload.empty")
        with open(tmp_path, "rb") as f:
            head = f.read(64)

        filename = safe_filename(original_name)
        detected = sniff(head)
        if detected:
            kind, ext = detected
        else:
            kind, ext = FILE, extension(filename)
            if ext not in FILE_EXTENSIONS:
                raise Invalid("upload.type", ext=ext or "?")
        if kind != FILE:  # 表示名の拡張子は中身に合わせる
            stem = filename.rsplit(".", 1)[0] if "." in filename else filename
            filename = f"{stem}.{ext}"
        if size > limit_bytes(ctx, kind):
            raise Invalid("upload.too_large", max=limit_bytes(ctx, kind) // (1024 * 1024))

        info = ctx.hooks.apply(
            "upload_input",
            {"kind": kind, "ext": ext, "filename": filename, "size": size, "path": tmp_path},
            user_id=user_id,
        )
        filename = info["filename"]

        if kind == IMAGE:
            try:
                cleaned = strip_metadata(ext, tmp_path.read_bytes())
            except BrokenImage:
                raise Invalid("upload.broken") from None
            tmp_path.write_bytes(cleaned)
            size = len(cleaned)

        with ctx.Session.begin() as s:
            _check_quota(ctx, s, user_id, size)
            att = Attachment(
                token=secrets.token_urlsafe(16),
                owner_id=user_id,
                kind=kind,
                ext=ext,
                filename=filename,
                size=size,
            )
            s.add(att)
            s.flush()
            target = media_root(ctx) / relative_path(att)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(tmp_path, target)
            os.chmod(target, 0o644)
        ctx.hooks.emit("attachment_uploaded", attachment_id=att.id, user_id=user_id, ctx=ctx)
        return att
    finally:
        tmp_path.unlink(missing_ok=True)


def _check_quota(ctx: AppContext, s: Session, user_id: int, size: int) -> None:
    since = utcnow() - timedelta(hours=24)
    used = s.scalar(
        select(func.coalesce(func.sum(Attachment.size), 0)).where(
            Attachment.owner_id == user_id, Attachment.created_at >= since
        )
    )
    if used + size > ctx.settings.upload_quota_mb * 1024 * 1024:
        raise Invalid("upload.quota", max=ctx.settings.upload_quota_mb)


MAX_ATTACHMENTS = 20  # 1つの投稿に付けられる数(本文に挿入したものを含む)
_TOKEN_ONLY_RE = re.compile(r"[A-Za-z0-9_-]{22}")


def parse_tokens(raw: str) -> list[str]:
    """フォームの attachments 欄(カンマ区切りのトークン)を読む。形式が違うものは無視する。"""
    tokens: list[str] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if _TOKEN_ONLY_RE.fullmatch(part) and part not in tokens:
            tokens.append(part)
    return tokens


def check_count(body: str, tokens: list[str]) -> None:
    if len(set(TOKEN_RE.findall(body)) | set(tokens)) > MAX_ATTACHMENTS:
        raise Invalid("upload.too_many_files", max=MAX_ATTACHMENTS)


def body_tokens(body: str) -> set[str]:
    return set(TOKEN_RE.findall(body))


def link(s: Session, owner_id: int, body: str, proposal_id: int | None = None,
         comment_id: int | None = None, extra: list[str] | tuple[str, ...] = ()) -> None:
    """本文中で参照している、または添付欄に並べた自分のアップロードを、その投稿に結び付ける
    (掃除の対象から外れる)。"""
    tokens = body_tokens(body) | set(extra)
    if not tokens:
        return
    s.execute(
        update(Attachment)
        .where(
            Attachment.token.in_(tokens),
            Attachment.owner_id == owner_id,
            Attachment.proposal_id.is_(None),
            Attachment.comment_id.is_(None),
        )
        .values(proposal_id=proposal_id, comment_id=comment_id)
    )


def relink(s: Session, owner_id: int, body: str, proposal_id: int | None = None,
           comment_id: int | None = None, extra: list[str] | tuple[str, ...] = ()) -> None:
    """編集後の本文と添付欄に合わせて結び付けをやり直す。

    どちらからも消えたファイルは投稿から外し、その時点から24時間後に cleanup() で消えるようにする
    (誤って貼った画像などを残さない)。新しく貼ったファイルは結び付ける。
    """
    tokens = body_tokens(body) | set(extra)
    cond = (Attachment.comment_id == comment_id) if comment_id is not None else (
        (Attachment.proposal_id == proposal_id) & Attachment.comment_id.is_(None)
    )
    s.execute(
        update(Attachment)
        .where(cond, Attachment.token.not_in(tokens) if tokens else true())
        # created_at を今にして、掃除までの猶予を24時間にする。
        # (その分、アップロード量の上限の計算ではもう一度数えられる)
        .values(proposal_id=None, comment_id=None, created_at=utcnow())
    )
    link(s, owner_id, body, proposal_id=proposal_id, comment_id=comment_id, extra=extra)


# --- 添付一覧の表示 -------------------------------------------------------


def size_label(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def view(att: Attachment) -> dict:
    """テンプレートと editor.js に渡す形。"""
    return {
        "token": att.token,
        "url": url_of(att),
        "name": att.filename,
        "kind": {IMAGE: "image", VIDEO: "video", FILE: "file"}[att.kind],
        "size": size_label(att.size),
        "markdown": markdown_of(att),
    }


def listed(atts: list[Attachment], body: str) -> list[dict]:
    """本文の下に並べる添付(本文に挿入済みのものは本文中に出るので除く)。"""
    inline = body_tokens(body)
    return [view(a) for a in sorted(atts, key=lambda a: a.id) if a.token not in inline and not a.hidden]


def attachments_of(s: Session, proposal_id: int | None = None,
                   comment_ids: list[int] | None = None) -> dict:
    """提案(comment_id が None)とコメントに結び付いた添付。{None: 提案の分, コメントID: …}"""
    result: dict = {}
    conds = []
    if proposal_id is not None:
        conds.append((Attachment.proposal_id == proposal_id) & Attachment.comment_id.is_(None))
    if comment_ids:
        conds.append(Attachment.comment_id.in_(comment_ids))
    if not conds:
        return result
    for att in s.scalars(select(Attachment).where(or_(*conds), Attachment.hidden.is_(False))):
        result.setdefault(att.comment_id, []).append(att)
    return result


def own_views(ctx: AppContext, owner_id: int, tokens: list[str]) -> list[dict]:
    """入力エラーでフォームを出し直すとき、添付欄を元に戻すための情報。"""
    if not tokens:
        return []
    with ctx.Session() as s:
        atts = s.scalars(
            select(Attachment).where(Attachment.token.in_(tokens), Attachment.owner_id == owner_id)
        )
        by_token = {a.token: a for a in atts}
    return [view(by_token[t]) for t in tokens if t in by_token]


def _move(ctx: AppContext, att: Attachment, hidden: bool) -> None:
    source = media_root(ctx, not hidden) / relative_path(att)
    target = media_root(ctx, hidden) / relative_path(att)
    if source.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)
        if att.kind == FILE:
            _remove_empty_dir(source.parent)


def _remove_empty_dir(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


def set_hidden(ctx: AppContext, hidden: bool, *, proposal_id: int | None = None,
               comment_id: int | None = None, owner_id: int | None = None) -> None:
    """投稿の非表示に合わせて、その添付ファイルを公開場所から出し入れする。"""
    if proposal_id is not None:
        # 提案を非表示にすると、そのコメントも見えなくなる。コメントに付いたファイルも一緒に出し入れする
        # (個別に非表示にしたコメントのファイルは、提案を再表示しても戻さない)
        visible_comments = select(Comment.id).where(
            Comment.proposal_id == proposal_id, Comment.hidden.is_(False)
        )
        cond = or_(
            Attachment.proposal_id == proposal_id, Attachment.comment_id.in_(visible_comments)
        )
    elif comment_id is not None:
        cond = Attachment.comment_id == comment_id
    elif owner_id is not None:
        cond = Attachment.owner_id == owner_id
    else:
        raise ValueError("no target")
    with ctx.Session.begin() as s:
        for att in s.scalars(select(Attachment).where(cond, Attachment.hidden.is_not(hidden))):
            _move(ctx, att, hidden)
            att.hidden = hidden


def cleanup(ctx: AppContext) -> int:
    """投稿されないまま時間が経ったアップロードと、残った一時ファイルを消す。消した数を返す。"""
    cutoff = utcnow() - ORPHAN_TTL
    removed = 0
    with ctx.Session.begin() as s:
        orphans = s.scalars(
            select(Attachment).where(
                Attachment.proposal_id.is_(None),
                Attachment.comment_id.is_(None),
                Attachment.created_at < cutoff,
            )
        )
        for att in orphans:
            for hidden in (False, True):
                path = media_root(ctx, hidden) / relative_path(att)
                path.unlink(missing_ok=True)
                if att.kind == FILE:
                    _remove_empty_dir(path.parent)
            s.delete(att)
            removed += 1
    tmp = ctx.settings.data_dir / "tmp"
    if tmp.is_dir():
        for path in tmp.iterdir():
            if time.time() - path.stat().st_mtime > 3600:
                path.unlink(missing_ok=True)
    return removed


def resolve(ctx: AppContext, path: str) -> tuple[Path, str, bool] | None:
    """/media/ 以下のパスを、(ファイル, Content-Type, ダウンロードさせるか) にする。"""
    match = _SERVE_RE.fullmatch(path)
    if not match:
        return None
    root = media_root(ctx).resolve()
    if match["kind"]:
        file = root / match["kind"] / f"{match['token']}.{match['ext']}"
        content_type, download = CONTENT_TYPES[match["ext"]], False
    else:
        name = match["name"]
        if name in (".", ".."):
            return None
        file = root / FILE / match["ftoken"] / name
        content_type, download = "application/octet-stream", True
    file = file.resolve()
    if not file.is_relative_to(root) or not file.is_file():
        return None
    return file, content_type, download


def new_tmp_path(ctx: AppContext) -> Path:
    tmp = ctx.settings.data_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return tmp / secrets.token_hex(16)
