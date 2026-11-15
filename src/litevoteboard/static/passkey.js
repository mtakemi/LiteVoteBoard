// パスキー (WebAuthn) の登録とログイン。ログイン画面とアカウント画面だけが読み込む。
// サーバーとは base64url の JSON でやり取りし、ブラウザAPIが求めるバイナリへここで変換する。
(function () {
  "use strict";

  var login = document.querySelector("[data-passkey-login]");
  var register = document.querySelector("[data-passkey-register]");
  var signup = document.querySelector("[data-passkey-signup]");
  // 非対応なら何も出さない(新規登録はパスワードのフォームのまま動く)
  if (!window.PublicKeyCredential || !navigator.credentials) return;

  var unsupported = document.querySelector("[data-passkey-unsupported]");
  if (unsupported) unsupported.hidden = true;

  function toBuffer(text) {
    var base64 = text.replace(/-/g, "+").replace(/_/g, "/");
    var binary = atob(base64 + "===".slice((base64.length + 3) % 4));
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes.buffer;
  }

  function toText(buffer) {
    var bytes = new Uint8Array(buffer);
    var binary = "";
    for (var i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function decodeDescriptors(list) {
    return (list || []).map(function (item) {
      return Object.assign({}, item, { id: toBuffer(item.id) });
    });
  }

  function encodeCredential(credential) {
    var r = credential.response;
    var response = { clientDataJSON: toText(r.clientDataJSON) };
    if (r.attestationObject) {
      response.attestationObject = toText(r.attestationObject);
      if (r.getTransports) response.transports = r.getTransports();
    } else {
      response.authenticatorData = toText(r.authenticatorData);
      response.signature = toText(r.signature);
      if (r.userHandle && r.userHandle.byteLength) response.userHandle = toText(r.userHandle);
    }
    return {
      id: credential.id,
      rawId: toText(credential.rawId),
      type: credential.type,
      response: response,
      clientExtensionResults: {},
    };
  }

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body || {}),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw { serverMessage: data.error || "" };
        return data;
      });
    });
  }

  // box: ボタンとエラー表示欄を含む要素。run: Promise を返す処理
  function wire(box, run) {
    var button = box.querySelector("button");
    var message = box.querySelector("[role=alert]");
    box.hidden = false;
    button.addEventListener("click", function () {
      button.disabled = true;
      message.hidden = true;
      run().catch(function (err) {
        // サーバーが返した文言(翻訳済み)があればそれを、無ければ既定の文言を出す。
        // 利用者がダイアログを閉じた場合や通信エラーもここに来る
        message.textContent = (err && err.serverMessage) || box.dataset.error;
        message.hidden = false;
        button.disabled = false;
      });
    });
  }

  if (login) {
    wire(login, function () {
      return post("/passkey/login/options").then(function (options) {
        var publicKey = options.publicKey;
        publicKey.challenge = toBuffer(publicKey.challenge);
        publicKey.allowCredentials = decodeDescriptors(publicKey.allowCredentials);
        return navigator.credentials.get({ publicKey: publicKey });
      }).then(function (credential) {
        return post("/passkey/login/verify", {
          credential: encodeCredential(credential),
          next: login.dataset.next,
        });
      }).then(function (result) {
        location.assign(result.next || "/"); // サーバーがサイト内のパスに限定済み
      });
    });
  }

  // 新規登録: 「パスキー / パスワード」を選ばせる。パスキーのときはフォーム送信を横取りする
  var methods = signup && signup.querySelector("[data-signup-method]");
  if (signup && methods) {
    var passwordFields = signup.querySelector("[data-password-fields]");
    var passwordInput = passwordFields.querySelector("input");
    var hint = methods.querySelector("[data-passkey-hint]");
    var signupError = signup.querySelector("[data-signup-error]");
    var submit = signup.querySelector("button");

    var usePasskey = function () {
      return methods.querySelector("input[value=passkey]").checked;
    };
    var sync = function () {
      var passkey = usePasskey();
      passwordFields.hidden = passkey;
      passwordInput.required = !passkey;
      hint.hidden = !passkey;
    };
    methods.hidden = false;
    methods.addEventListener("change", sync);
    sync();

    signup.addEventListener("submit", function (event) {
      if (!usePasskey()) return; // パスワード登録は普通に送信する
      event.preventDefault();
      if (!signup.reportValidity()) return;
      submit.disabled = true;
      signupError.hidden = true;
      var username = signup.querySelector("[name=username]").value;
      post("/passkey/signup/options", { username: username }).then(function (options) {
        var publicKey = options.publicKey;
        publicKey.challenge = toBuffer(publicKey.challenge);
        publicKey.user.id = toBuffer(publicKey.user.id);
        publicKey.excludeCredentials = decodeDescriptors(publicKey.excludeCredentials);
        return navigator.credentials.create({ publicKey: publicKey });
      }).then(function (credential) {
        return post("/passkey/signup/verify", {
          credential: encodeCredential(credential),
          next: signup.dataset.next,
        });
      }).then(function (result) {
        location.assign(result.next || "/");
      }).catch(function (err) {
        signupError.textContent = (err && err.serverMessage) || signup.dataset.error;
        signupError.hidden = false;
        submit.disabled = false;
      });
    });
  }

  if (register) {
    wire(register, function () {
      var name = register.querySelector("input");
      return post("/passkey/register/options").then(function (options) {
        var publicKey = options.publicKey;
        publicKey.challenge = toBuffer(publicKey.challenge);
        publicKey.user.id = toBuffer(publicKey.user.id);
        publicKey.excludeCredentials = decodeDescriptors(publicKey.excludeCredentials);
        return navigator.credentials.create({ publicKey: publicKey });
      }).then(function (credential) {
        return post("/passkey/register/verify", {
          credential: encodeCredential(credential),
          name: name ? name.value : "",
        });
      }).then(function () {
        location.reload();
      });
    });
  }
})();
