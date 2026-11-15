"""Markdown の描画とアップロードのテスト。"""

import struct
import zlib
from urllib.parse import quote

from starlette.testclient import TestClient

from conftest import make_app, post
from litevoteboard import richtext


def png(extra=b""):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"tEXt", b"Comment\x00SECRET" + extra)
            + chunk(b"IDAT", zlib.compress(b"\x00\x00")) + chunk(b"IEND", b""))


def jpeg():
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 2)
    tiff += struct.pack(">HHIHH", 0x0112, 3, 1, 6, 0) + struct.pack(">HHII", 0x8825, 4, 1, 0)
    tiff += struct.pack(">I", 0) + b"GPSDATA"
    app1 = b"Exif\x00\x00" + tiff
    com = b"SECRET comment"
    return (b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
            + b"\xff\xfe" + struct.pack(">H", len(com) + 2) + com
            + b"\xff\xda\x00\x02" + b"\x12\x34" + b"\xff\xd9")


def upload(client, data, name, **headers):
    return client.post("/upload", content=data, headers={
        "Content-Type": "application/octet-stream", "X-Upload-Name": quote(name), **headers})


def test_markdown_is_safe():
    html = str(richtext.render(
        "# 見出し\n<script>x</script> [a](javascript:alert(1)) ![b](https://evil.test/x.png) "
        "https://example.com"))
    assert "<h3>" in html and "<script>" not in html and "&lt;script&gt;" in html
    assert 'href="javascript' not in html and "<img" not in html
    assert 'href="https://evil.test/x.png"' in html
    assert '<a href="https://example.com" rel="nofollow ugc noopener">' in html
    video = str(richtext.render("![v](/media/v/" + "a" * 22 + ".mp4)"))
    assert "<video" in video and "controls" in video


def test_image_upload_strips_metadata(alice):
    res = upload(alice, png(), "スクショ.png")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["kind"] == "image" and data["markdown"].startswith("![")
    got = alice.get(data["url"])
    assert got.headers["content-type"] == "image/png"
    assert "sandbox" in got.headers["content-security-policy"]
    assert b"SECRET" not in got.content and b"IDAT" in got.content

    data = upload(alice, jpeg(), "photo.jpeg").json()
    body = alice.get(data["url"]).content
    assert b"GPSDATA" not in body and b"SECRET" not in body
    assert struct.pack(">HHIHH", 0x0112, 3, 1, 6, 0) in body  # 向きは残る


def test_files_are_download_only(alice):
    data = upload(alice, b"%PDF-1.4 test", "資料.pdf").json()
    assert data["kind"] == "file"
    res = alice.get(data["url"])
    assert res.headers["content-type"] == "application/octet-stream"
    assert res.headers["content-disposition"].startswith("attachment")
    assert upload(alice, b"<svg></svg>", "a.svg").json()["kind"] == "file"
    assert upload(alice, b"<html>", "a.html").status_code == 400
    assert upload(alice, b"MZ\x90\x00", "a.exe").status_code == 400
    assert upload(alice, b"", "a.txt").status_code == 400
    assert alice.get("/media/f/" + "a" * 22 + "/..").status_code == 404


def test_upload_requires_login_and_same_origin(client, alice):
    assert upload(alice, png(), "a.png", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert alice.post("/upload", content=png(), headers={"Content-Type": "image/png"}).status_code == 415
    post(alice, "/logout")
    assert upload(client, png(), "a.png").status_code == 403
    assert client.post("/preview", json={"text": "x"}).status_code == 403


def test_size_limit_and_quota(tmp_path):
    app = make_app(tmp_path, max_file_mb=1, upload_quota_mb=1)
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="bob", password="password1")
        assert upload(c, b"x" * (2 * 1024 * 1024), "big.txt").status_code == 413
        assert upload(c, b"x" * 600_000, "a.txt").status_code == 200
        res = upload(c, b"x" * 600_000, "b.txt")
        assert res.status_code == 400 and "MB" in res.json()["error"]


def test_post_links_media_and_hiding_removes_it(admin, ctx):
    from datetime import timedelta

    from litevoteboard import media
    from litevoteboard.models import Attachment

    used = upload(admin, png(), "a.png").json()
    orphan = upload(admin, png(), "b.png").json()
    assert post(admin, "/submit", title="画像つき", body=used["markdown"]).status_code == 303
    assert f'<img src="{used["url"]}"' in admin.get("/p/1/").text

    with ctx.Session.begin() as s:
        for att in s.query(Attachment):
            att.created_at -= timedelta(days=2)
    assert media.cleanup(ctx) == 1
    assert admin.get(orphan["url"]).status_code == 404
    assert admin.get(used["url"]).status_code == 200

    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    assert admin.get(used["url"]).status_code == 404
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="0")
    assert admin.get(used["url"]).status_code == 200


def test_hiding_proposal_hides_comment_files(admin, proposal):
    att = upload(admin, png(), "c.png").json()
    post(admin, "/p/1/comment", body="図を付けます", attachments=att["token"])
    assert admin.get(att["url"]).status_code == 200

    # 提案を非表示にすると、コメントに付けたファイルもURLから見えなくなる
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    assert admin.get(att["url"]).status_code == 404

    # 提案が非表示の間は、コメントを出し入れしてもファイルは公開されない
    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    post(admin, "/admin/hide", kind="comment", id="1", hidden="0")
    assert admin.get(att["url"]).status_code == 404

    post(admin, "/admin/hide", kind="proposal", id="1", hidden="0")
    assert admin.get(att["url"]).status_code == 200

    # 個別に非表示にしたコメントのファイルは、提案を再表示しても戻らない
    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="0")
    assert admin.get(att["url"]).status_code == 404


def test_preview(alice):
    res = alice.post("/preview", json={"text": "**太字** <b>x</b>"})
    assert res.json()["html"].startswith("<p><strong>太字</strong> &lt;b&gt;")


def test_editor_is_on_forms(alice, proposal):
    for url in ("/submit", "/p/1/"):
        text = alice.get(url).text
        assert "data-editor" in text and "editor." in text and ".js" in text


# --- 添付一覧(本文に挿入しない添付) -------------------------------------


def test_attachments_are_listed_below_body(alice, ctx):
    img = upload(alice, png(), "写真.png").json()
    doc = upload(alice, b"%PDF-1.4 x", "資料.pdf").json()
    inline = upload(alice, png(), "inline.png").json()
    assert img["token"] and img["size"].endswith("B")
    body = "本文です\n" + inline["markdown"]
    res = post(alice, "/submit", title="添付の一覧", body=body,
               attachments=f"{img['token']},{doc['token']},{inline['token']}")
    assert res.status_code == 303

    page = alice.get("/p/1/").text
    listed = page[page.index('<ul class="attachments"'):]
    listed = listed[: listed.index("</ul>")]
    # 画像は別タブで開き、ファイルはダウンロード。本文に挿入したものは一覧に出ない
    assert f'href="{img["url"]}" class="attachment-link image" target="_blank" rel="noopener"' in listed
    assert f'href="{doc["url"]}" class="attachment-link file" download' in listed
    assert "写真.png" in listed and "資料.pdf" in listed and inline["url"] not in listed
    assert f'<img src="{inline["url"]}" alt="inline.png"' in page  # 本文中に表示


def test_comment_attachments_and_edit(alice, proposal, ctx):
    from litevoteboard.models import Attachment

    a = upload(alice, png(), "a.png").json()
    b = upload(alice, b"%PDF-1.4 x", "b.pdf").json()
    post(alice, "/p/1/comment", body="添付つきコメント", attachments=f"{a['token']},{b['token']}")
    assert "b.pdf" in alice.get("/p/1/").text

    form = alice.get("/comments/1/edit").text  # 編集画面に添付欄が戻る
    assert f'value="{a["token"]},{b["token"]}"' in form and "b.pdf" in form

    post(alice, "/comments/1/edit", body="添付つきコメント", attachments=a["token"])
    page = alice.get("/p/1/").text
    assert "b.pdf" not in page and "a.png" in page and 'class="edited"' in page
    with ctx.Session() as s:
        assert {x.filename: x.comment_id for x in s.query(Attachment)} == {"a.png": 1, "b.pdf": None}


def test_others_uploads_cannot_be_attached(app, alice, proposal, ctx):
    from conftest import post as form_post
    from litevoteboard.models import Attachment

    mine = upload(alice, png(), "mine.png").json()
    with TestClient(app, follow_redirects=False) as bob:
        form_post(bob, "/register", username="bob", password="password1")
        form_post(bob, "/p/1/comment", body="他人のファイル", attachments=mine["token"])
        assert "mine.png" not in bob.get("/p/1/").text
    with ctx.Session() as s:
        assert s.query(Attachment).one().comment_id is None


def test_attachment_count_limit(alice):
    tokens = ",".join(upload(alice, b"%PDF x", f"{i}.pdf").json()["token"] for i in range(21))
    res = post(alice, "/submit", title="多すぎる添付", body="x", attachments=tokens)
    assert res.status_code == 400 and "20" in res.text
    assert res.text.count("data-token=") == 21  # 入力エラーでも添付欄は戻る


def test_preview_includes_attachment_list(alice):
    a = upload(alice, b"%PDF-1.4 x", "doc.pdf").json()
    html = alice.post("/preview", json={"text": "本文", "attachments": a["token"]}).json()["html"]
    assert 'class="attachments"' in html and "doc.pdf" in html
