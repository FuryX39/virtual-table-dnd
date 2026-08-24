/* Shared per-character helpers for all tabs.
   Every tab lives at /<slug>/<tab>; the slug identifies the character and
   namespaces server documents (lore, sheet). Loaded synchronously in <head>
   so page scripts can read window.DND.slug immediately. */
(function () {
  "use strict";

  var parts = location.pathname.split("/").filter(Boolean);
  var knowledge = parts[0] === "knowledge";
  var homebrew = parts[0] === "editor" && parts[1] === "homebrew" && !!parts[2];
  var slug = knowledge ? "" : decodeURIComponent(parts[0] || "");
  var tab = parts[1] || "";

  if (knowledge) {
    window.DND = {
      slug: "",
      tab: tab,
      knowledge: true,
      homebrew: false,
      worldMap: false,
      api: function () { return Promise.reject(new Error("not a character page")); },
      getDoc: async function () { return null; },
      putDoc: async function () { return null; },
      getMeta: async function () { return null; },
      renameCharacter: async function () { return null; },
      setDisplayName: function () {},
    };
    return;
  }

  if (parts[0] === "editor" && !(parts[1] === "homebrew" && parts[2])) {
    window.DND = {
      slug: parts[1] === "maps" ? decodeURIComponent(parts[2] || "") : "",
      tab: parts[1] || "",
      knowledge: false,
      homebrew: false,
      worldMap: parts[1] === "maps",
      api: function () { return Promise.reject(new Error("not a character page")); },
      getDoc: async function () { return null; },
      putDoc: async function () { return null; },
      getMeta: async function () { return null; },
      renameCharacter: async function () { return null; },
      setDisplayName: function () {},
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

  function setDisplayName(name) {
    var n = (name || "").trim() || slug;
    document.querySelectorAll("[data-char-name]").forEach(function (el) {
      el.textContent = n;
    });
    var t = document.title;
    var i = t.indexOf("—");
    if (i > -1) document.title = n + " " + t.slice(i);
    return n;
  }

  if (homebrew) {
    slug = decodeURIComponent(parts[2] || "");
    tab = "lore";

    function hbPath(suffix) {
      var base = "homebrew/" + encodeURIComponent(slug);
      return suffix ? base + "/" + suffix : base;
    }

    async function getDoc() {
      try {
        var res = await api("GET", hbPath("lore"));
        if (res.status === 200) return await res.json();
        return null;
      } catch (e) {
        console.error("getDoc failed", e);
        return null;
      }
    }

    async function putDoc(_name, data) {
      try {
        var res = await api("PUT", hbPath("lore"), data);
        if (!res.ok) {
          var errBody = null;
          try { errBody = await res.json(); } catch (_) { /* */ }
          console.error("putDoc failed", res.status, errBody);
          return false;
        }
        return true;
      } catch (e) {
        console.error("putDoc failed", e);
        return false;
      }
    }

    async function renameCharacter(name) {
      try {
        var res = await api("PUT", hbPath(""), { name: name });
        if (!res.ok) {
          var errBody = null;
          try { errBody = await res.json(); } catch (_) { /* */ }
          console.error("renameCharacter failed", res.status, errBody);
          return null;
        }
        return await res.json();
      } catch (e) {
        console.error("renameCharacter failed", e);
        return null;
      }
    }

    async function getMeta() {
      try {
        var res = await api("GET", hbPath(""));
        if (res.status === 200) return await res.json();
        return null;
      } catch (e) {
        return null;
      }
    }

    async function applyName() {
      var meta = await getMeta();
      var name = (meta && meta.name) || slug;
      setDisplayName(name);
      return meta;
    }

    window.DND = {
      slug: slug,
      tab: tab,
      knowledge: false,
      homebrew: true,
      api: api,
      getDoc: getDoc,
      putDoc: putDoc,
      getMeta: getMeta,
      renameCharacter: renameCharacter,
      setDisplayName: setDisplayName,
    };

    document.addEventListener("DOMContentLoaded", function () {
      applyName();
    });
    return;
  }

  function charPath(name) {
    return "characters/" + encodeURIComponent(slug) + "/" + name;
  }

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
      if (!res.ok) {
        var errBody = null;
        try { errBody = await res.json(); } catch (_) { /* */ }
        console.error("putDoc failed", res.status, errBody);
        return false;
      }
      return true;
    } catch (e) {
      console.error("putDoc failed", e);
      return false;
    }
  }

  async function renameCharacter(name) {
    try {
      var res = await api("PUT", "characters/" + encodeURIComponent(slug), { name: name });
      if (!res.ok) {
        var errBody = null;
        try { errBody = await res.json(); } catch (_) { /* */ }
        console.error("renameCharacter failed", res.status, errBody);
        return null;
      }
      return await res.json();
    } catch (e) {
      console.error("renameCharacter failed", e);
      return null;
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
    setDisplayName(name);
    return meta;
  }

  window.DND = {
    slug: slug,
    tab: tab,
    knowledge: false,
    homebrew: false,
    api: api,
    getDoc: getDoc,
    putDoc: putDoc,
    getMeta: getMeta,
    renameCharacter: renameCharacter,
    setDisplayName: setDisplayName,
  };

  document.addEventListener("DOMContentLoaded", function () {
    wireNav();
    applyName();
  });
})();
