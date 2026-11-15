// 静的HTMLに「自分の状態」(ログイン名・自分の投票・管理メニュー)を後から反映する。
// JSが無効でも投票やコメントは普通のフォーム送信として動く。
(function () {
  "use strict";

  // ログインしていない閲覧者はサーバーに問い合わせない(アプリへのアクセスを増やさない)
  if (!/(?:^|;\s*)lvb_auth=1(?:;|$)/.test(document.cookie)) return;

  var proposalId = document.body.dataset.proposalId;
  var url = "/api/me" + (proposalId ? "?p=" + encodeURIComponent(proposalId) : "");

  fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (res) { return res.ok ? res.json() : null; })
    .then(function (me) {
      if (!me || !me.user) return;

      var link = document.getElementById("account-link");
      if (link) link.textContent = me.user; // textContent なのでHTMLとして解釈されない
      document.querySelectorAll(".auth-only").forEach(function (el) { el.hidden = false; });

      if (me.admin) {
        document.querySelectorAll(".admin-only").forEach(function (el) { el.hidden = false; });
      }
      // 自分の提案・コメントにだけ編集ボタンを出す(サーバー側でも本人か確かめている)
      if (me.mine) {
        if (me.mine.proposal) {
          document.querySelectorAll("[data-own-proposal]").forEach(function (el) { el.hidden = false; });
        }
        (me.mine.comments || []).forEach(function (id) {
          var el = document.querySelector('[data-own-comment="' + Number(id) + '"]');
          if (el) el.hidden = false;
        });
      }
      if (me.vote) {
        var button = document.querySelector(me.vote > 0 ? ".vote .up" : ".vote .down");
        if (button) {
          button.classList.add("active");
          button.setAttribute("aria-pressed", "true");
        }
      }
    })
    .catch(function () {});
})();
