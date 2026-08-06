/* Shared per-character helpers for all tabs.
   Every tab lives at /<slug>/<tab>; the slug identifies the character and
   namespaces server documents (lore, sheet). Loaded synchronously in <head>
   so page scripts can read window.DND.slug immediately. */
(function () {
  "use strict";

  var parts = location.pathname.split("/").filter(Boolean);
  var knowledge = parts[0] === "knowledge";
  var slug = knowledge ? "" : decodeURIComponent(parts[0] || "");
  var tab = parts[1] || "";

  if (knowledge) {
    window.DND = {
      slug: "",
      tab: tab,
      knowledge: true,
      api: function () { return Promise.reject(new Error("not a character page")); },
      getDoc: async function () { return null; },
      putDoc: async function () { return null; },
      getMeta: async function () { return null; },
    };
    return;
  }

  function api(method, path, body) {
    var opt = { method: method, headers: {}, credentials: "same-origin" };
    if (body !== undefined) {
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    return fetch("/api/" + path, opt).then(function (res) {
      if (res.status === 401 && path.indexOf("auth/") !== 0) {
        location.href = "/login";
      }
      return res;
    });
  }

  function charPath(name) {
    return "characters/" + encodeURIComponent(slug) + "/" + name;
  }

  // Returns parsed JSON doc, or null if the character has no such doc yet.
  async function getDoc(name) {
    try {
      var res = await api("GET", charPath(name));
      if (res.status === 200) return await res.json();
      return null;
    } catch (e) {
      console.error("getDoc failed", e);
      return null;
    }
  }

  async function putDoc(name, data) {
    try {
      var res = await api("PUT", charPath(name), data);
      return res.ok;
    } catch (e) {
      console.error("putDoc failed", e);
      return false;
    }
  }

  async function getMeta() {
    try {
      var res = await api("GET", "characters/" + encodeURIComponent(slug));
      if (res.status === 200) return await res.json();
      return null;
    } catch (e) {
      return null;
    }
  }

  function wireNav() {
    document.querySelectorAll(".nav a[data-tab]").forEach(function (a) {
      a.setAttribute("href", "/" + encodeURIComponent(slug) + "/" + a.dataset.tab);
      a.classList.toggle("current", a.dataset.tab === tab);
    });
    document.querySelectorAll("[data-home-link]").forEach(function (a) {
      a.setAttribute("href", "/characters");
    });
  }

  async function applyName() {
    var meta = await getMeta();
    var name = (meta && meta.name) || slug;
    document.querySelectorAll("[data-char-name]").forEach(function (el) {
      el.textContent = name;
    });
    var t = document.title;
    var i = t.indexOf("—");
    if (i > -1) document.title = name + " " + t.slice(i);
    return meta;
  }

  window.DND = {
    slug: slug,
    tab: tab,
    api: api,
    getDoc: getDoc,
    putDoc: putDoc,
    getMeta: getMeta,
  };

  document.addEventListener("DOMContentLoaded", function () {
    wireNav();
    applyName();
  });
})();
