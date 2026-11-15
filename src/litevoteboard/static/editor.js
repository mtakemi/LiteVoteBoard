// 本文・コメント欄の入力補助: 画像の貼り付け、ファイルのドラッグ&ドロップ、添付ボタン、プレビュー。
// アップロードしたファイルは添付欄に並び、投稿後は本文の下に一覧で表示される。
// 「本文に挿入」を押したものだけ、Markdown として本文中に入る。JSが無くても普通に投稿はできる。
(function () {
  "use strict";

  function setup(editor) {
    var textarea = editor.querySelector("textarea");
    var tools = editor.querySelector("[data-editor-tools]");
    var fileInput = editor.querySelector("[data-editor-file]");
    var previewButton = editor.querySelector("[data-editor-preview]");
    var output = editor.querySelector("[data-editor-output]");
    var error = editor.querySelector("[data-editor-error]");
    var files = editor.querySelector("[data-editor-files]");
    var tokensInput = editor.querySelector("[data-editor-tokens]");
    var form = editor.closest("form");
    var submit = form && form.querySelector("button:not([type=button])");
    var pending = 0;
    var text = editor.dataset;

    tools.hidden = false;

    function showError(message) {
      error.textContent = message || text.failed;
      error.hidden = false;
    }

    function setBusy(delta) {
      pending += delta;
      if (submit) submit.disabled = pending > 0; // アップロード中は投稿させない
      editor.classList.toggle("uploading", pending > 0);
    }

    // 添付欄に並んでいるもののトークンを、フォームで送る hidden 欄に書き戻す
    function syncTokens() {
      var tokens = [];
      files.querySelectorAll("li[data-token]").forEach(function (li) { tokens.push(li.dataset.token); });
      tokensInput.value = tokens.join(",");
    }

    // カーソル位置に文字列を入れる(画像などは前後を改行で区切る)
    function insert(snippet) {
      var start = textarea.selectionStart;
      var end = textarea.selectionEnd;
      var value = textarea.value;
      var before = value.slice(0, start);
      var after = value.slice(end);
      var block = (before && !/\n$/.test(before) ? "\n" : "") + snippet + (/^\n/.test(after) ? "" : "\n");
      textarea.value = before + block + after;
      var cursor = before.length + block.length;
      textarea.setSelectionRange(cursor, cursor);
      textarea.dispatchEvent(new Event("input"));
    }

    // 添付欄の1行を、サーバーが描く形と同じに組み立てる(値はすべて textContent / 属性で入れる)
    function link(file) {
      var a = document.createElement("a");
      a.href = file.url;
      a.className = "attachment-link " + file.kind;
      if (file.kind === "file") {
        a.setAttribute("download", "");
      } else {
        a.target = "_blank";
        a.rel = "noopener";
      }
      if (file.kind === "image") {
        var img = document.createElement("img");
        img.src = file.url;
        img.alt = "";
        img.className = "thumb";
        a.appendChild(img);
      } else {
        var icon = document.createElement("span");
        icon.className = "icon";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = file.kind === "video" ? "🎬" : "📄";
        a.appendChild(icon);
      }
      var name = document.createElement("span");
      name.className = "name";
      name.textContent = file.name;
      a.appendChild(name);
      return a;
    }

    function button(label, attr) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "link";
      b.setAttribute(attr, "");
      b.textContent = label;
      return b;
    }

    function addRow(name) {
      var li = document.createElement("li");
      li.className = "pending";
      var span = document.createElement("span");
      span.textContent = text.uploading.replace("{name}", name);
      li.appendChild(span);
      files.appendChild(li);
      return li;
    }

    function fillRow(li, file) {
      li.className = "";
      li.textContent = "";
      li.dataset.token = file.token;
      li.dataset.markdown = file.markdown;
      li.appendChild(link(file));
      var size = document.createElement("small");
      size.className = "size";
      size.textContent = file.size;
      li.appendChild(size);
      li.appendChild(button(text.insert, "data-file-insert"));
      li.appendChild(button(text.remove, "data-file-remove"));
      syncTokens();
    }

    // 「本文に挿入」と「削除」。サーバーが描いた行にも効くよう、まとめて受ける
    files.querySelectorAll("[data-file-insert], [data-file-remove]").forEach(function (b) { b.hidden = false; });
    files.addEventListener("click", function (event) {
      var target = event.target;
      var li = target.closest("li[data-token]");
      if (!li) return;
      if (target.hasAttribute("data-file-insert")) {
        textarea.focus();
        insert(li.dataset.markdown); // 本文に入れたものは本文中に表示されるので、一覧からは外す
        li.remove();
        syncTokens();
      } else if (target.hasAttribute("data-file-remove")) {
        li.remove(); // 投稿に結び付かなかったファイルは24時間後に自動で消える
        syncTokens();
      }
    });

    function upload(file) {
      var name = file.name || "image.png"; // 貼り付けた画像は名前が無いことがある
      var li = addRow(name);
      setBusy(1);
      error.hidden = true;
      return fetch("/upload", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Upload-Name": encodeURIComponent(name),
          Accept: "application/json",
        },
        body: file,
      })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            if (!res.ok || !data.token) throw { serverMessage: data.error };
            fillRow(li, data);
          });
        })
        .catch(function (err) {
          li.remove();
          showError(err && err.serverMessage);
        })
        .then(function () { setBusy(-1); });
    }

    function uploadAll(list) {
      for (var i = 0; i < list.length; i++) upload(list[i]);
    }

    // 他のアプリでコピーした画像の貼り付け。文字も一緒にコピーされていれば、文字の貼り付けを優先する
    textarea.addEventListener("paste", function (event) {
      var data = event.clipboardData;
      if (!data || !data.files || !data.files.length) return;
      if (Array.prototype.indexOf.call(data.types, "text/plain") >= 0) return;
      event.preventDefault();
      uploadAll(data.files);
    });

    // ドラッグ&ドロップ(入力欄の枠全体で受け付ける)
    var depth = 0;
    function hasFiles(event) {
      return event.dataTransfer && Array.prototype.indexOf.call(event.dataTransfer.types, "Files") >= 0;
    }
    editor.addEventListener("dragenter", function (event) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth++;
      editor.classList.add("dragging");
    });
    editor.addEventListener("dragover", function (event) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    });
    editor.addEventListener("dragleave", function () {
      depth = Math.max(0, depth - 1);
      if (!depth) editor.classList.remove("dragging");
    });
    editor.addEventListener("drop", function (event) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth = 0;
      editor.classList.remove("dragging");
      uploadAll(event.dataTransfer.files);
    });

    // 添付ボタン(スマホなど、ドラッグできない環境向け)
    fileInput.addEventListener("change", function () {
      uploadAll(fileInput.files);
      fileInput.value = "";
    });

    // プレビュー。サーバーが本番と同じ方法でHTMLにする(自分でHTMLを組み立てない)
    var previewing = false;
    previewButton.addEventListener("click", function () {
      previewing = !previewing;
      previewButton.textContent = previewing ? text.edit : text.preview;
      previewButton.setAttribute("aria-pressed", String(previewing));
      textarea.hidden = previewing;
      files.hidden = previewing;
      output.hidden = !previewing;
      if (!previewing) {
        textarea.focus();
        return;
      }
      output.textContent = "…";
      fetch("/preview", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ text: textarea.value, attachments: tokensInput.value }),
      })
        .then(function (res) {
          return res.json().then(function (data) {
            if (!res.ok) throw { serverMessage: data.error };
            // サーバー側で Markdown から作った安全なHTML(生のHTMLは含まれない)
            output.innerHTML = data.html || "";
            if (!data.html) output.textContent = text.empty;
          });
        })
        .catch(function (err) {
          output.textContent = "";
          showError(err && err.serverMessage);
        });
    });
  }

  document.querySelectorAll("[data-editor]").forEach(setup);
})();
