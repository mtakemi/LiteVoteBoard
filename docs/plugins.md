# プラグイン

プラグインは `setup(ctx)` を持つ Python モジュールです。`LVB_PLUGINS` に書いたものだけが読み込まれます。

```python
from markupsafe import Markup
from litevoteboard.hooks import Invalid

def setup(ctx):
    @ctx.hooks.on("proposal_created")
    def notify(proposal_id, user_id, ctx):
        ...  # 外部への通知など

    @ctx.hooks.filter("comment_input")
    def no_shouting(body, **_):
        if body.isupper():
            raise Invalid("大文字だけのコメントは投稿できません")
        return body

    @ctx.hooks.slot("footer")
    def footer():
        return Markup("<small>Powered by LiteVoteBoard</small>")
```

| 種類 | 名前 | 引数 |
| --- | --- | --- |
| イベント | `user_registered` | `user_id, username, ctx` |
| イベント | `proposal_created` | `proposal_id, user_id, ctx` |
| イベント | `vote_cast` | `proposal_id, user_id, value, ctx` |
| イベント | `comment_created` | `comment_id, proposal_id, user_id, ctx` |
| イベント | `passkey_registered` | `user_id, ctx` |
| イベント | `user_deleted` | `user_id, ctx` |
| イベント | `attachment_uploaded` | `attachment_id, user_id, ctx` |
| イベント | `proposal_edited` | `proposal_id, user_id, ctx` |
| イベント | `comment_edited` | `comment_id, proposal_id, user_id, ctx` |
| イベント | `status_changed` | `proposal_id, user_id, old_status, new_status, ctx` |
| フィルター | `upload_input` | `{"kind", "ext", "filename", "size", "path"}` を受け取って返す。`user_id`。`Invalid` で拒否できる |
| フィルター | `proposal_input` | `{"title", "body", "tags"}` を受け取って返す。`user_id`(編集時は `proposal_id` も) |
| フィルター | `comment_input` | 本文を受け取って返す。`user_id, proposal_id`(編集時は `comment_id` も) |
| フィルター | `render_body` | Markdown から作ったHTMLを受け取って返す。`kind`("proposal" / "comment" / "preview") |
| スロット | `head` `footer` `list_top` `proposal_footer` `submit_form` | HTML片を返す |

- スロットが返す普通の文字列はエスケープされます。HTMLとして出したいときだけ `Markup` で包みます
- `render_body` の戻り値はそのまま出力されます。安全性を壊さないのはプラグインの責任です
  (受け取る値は `Markup` なので、`str()` にしてから加工してください)。
  同じ入力には同じ結果を返してください。結果は覚えて使い回され、静的HTMLにも焼き込まれます
- `ctx.routes.append(Route(...))` で独自のURLを足せます
- `Invalid("キー")` には翻訳キーを渡せます。`ctx.i18n.add("en", {"キー": "..."})` で自分の翻訳を足します
  (カタログに無い文字列を渡すと、そのまま表示されます)
- スロットは閲覧者の言語を受け取りません。スロットの出力は全言語で同じになります
- `list_top` は `kind`("top" / "category" / "tag")と `key`(カテゴリのスラッグかタグ名)を受け取ります。
  並び順や「対応中 / 完了」は渡されないので、どの並び順でも同じ内容を返してください
- スロットとフィルターの結果は静的HTMLに焼き込まれるので、閲覧者ごとに変わる内容は出せません

同梱のサンプル: [banned_words](../src/litevoteboard/plugins/banned_words.py)(禁止語を含む投稿を拒否する)。
