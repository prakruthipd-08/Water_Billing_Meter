sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  var GROUPS = { todo: ["open"], progress: ["confirmed", "inspection_requested"], done: ["resolved", "dismissed"] };

  return BaseController.extend("sw.portal.controller.staff.Alerts", {
    onInit: function () {
      this.model("alerts", { rows: [], all: [], status: "todo", type: "all", q: "" });
      this.onRoute("alerts", this._matched);
    },

    _matched: function (e) {
      var q = e.getParameter("arguments")["?query"] || {}, m = this.model("alerts"), role = this.session().getProperty("/role");
      m.setProperty("/type", q.type || (role === "billing" ? "billing" : role === "support" ? "consumption" : "all"));
      if (q.status) { m.setProperty("/status", q.status); }
      this.load();
    },

    load: function () {
      var m = this.model("alerts"), type = m.getProperty("/type"), self = this;
      this.get("/risks?limit=1000" + (type !== "all" ? "&case_type=" + type : "")).then(function (rows) {
        m.setProperty("/all", rows);
        self._apply();
      }).catch(this.error.bind(this));
    },

    onSearch: function (e) { this.model("alerts").setProperty("/q", (e.getParameter("newValue") || "").toUpperCase()); this._apply(); },

    _apply: function () {
      var m = this.model("alerts"), st = GROUPS[m.getProperty("/status")], q = m.getProperty("/q");
      m.setProperty("/rows", m.getProperty("/all").filter(function (r) {
        return (!st || st.indexOf(r.status) >= 0) &&
          (!q || r.customer_id.indexOf(q) >= 0 || (r.bill_id || "").toUpperCase().indexOf(q) >= 0);
      }));
    },

    onPress: function (e) {
      var src = e.getParameter("listItem") || e.getSource();
      this.navTo("alert", { caseId: src.getBindingContext("alerts").getProperty("case_id") });
    }
  });
});
