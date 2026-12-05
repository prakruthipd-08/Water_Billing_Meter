sap.ui.define([], function () {
  "use strict";

  /** Thin REST client for the FastAPI backend. */
  function call(session, method, path, body) {
    var opts = {
      method: method,
      headers: { "X-API-Key": session.getProperty("/apiKey"), "Content-Type": "application/json" }
    };
    if (body !== undefined) { opts.body = JSON.stringify(body); }
    return fetch(session.getProperty("/apiBase") + path, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) {
          var msg = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))
            : res.statusText;
          throw new Error(res.status + ": " + msg);
        }
        return data;
      });
    });
  }

  return {
    get: function (s, p) { return call(s, "GET", p); },
    post: function (s, p, b) { return call(s, "POST", p, b); },
    patch: function (s, p, b) { return call(s, "PATCH", p, b); }
  };
});
