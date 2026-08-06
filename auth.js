/* Shared auth helpers for hub pages. */
(function () {
  "use strict";

  async function me() {
    try {
      var res = await fetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" });
      if (!res.ok) return null;
      var data = await res.json();
      return data.user || null;
    } catch (e) {
      return null;
    }
  }

  async function requireUser() {
    var user = await me();
    if (!user) {
      location.href = "/login";
      return null;
    }
    return user;
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    location.href = "/login";
  }

  function mountAccountBar(user, mountEl) {
    if (!mountEl || !user) return;
    mountEl.innerHTML =
      '<span class="acct-login">' + escapeHtml(user.login) + "</span>" +
      '<button type="button" class="acct-out" id="acct-logout">Выйти</button>';
    var btn = document.getElementById("acct-logout");
    if (btn) btn.addEventListener("click", logout);
  }

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }

  window.DNDAuth = { me: me, requireUser: requireUser, logout: logout, mountAccountBar: mountAccountBar };
})();
