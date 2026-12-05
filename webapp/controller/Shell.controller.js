sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  var STAFF_ITEMS = {
    home: ["Home – today's work", "sap-icon://home"],
    alerts: ["Alerts to review", "sap-icon://alert"],
    bills: ["Bills", "sap-icon://receipt"],
    complaints: ["Complaints", "sap-icon://comment"],
    incidents: ["Incidents", "sap-icon://group"],
    messages: ["Messages to customers", "sap-icon://email"],
    activity: ["Activity log", "sap-icon://history"],
    performance: ["How well it works", "sap-icon://performance"]
  };
  var ORDER = ["home", "alerts", "bills", "complaints", "incidents", "messages", "activity", "performance"];
  var CUSTOMER_ITEMS = [
    ["cHome", "My overview", "sap-icon://home"],
    ["cBills", "My bills", "sap-icon://receipt"],
    ["cRequests", "My questions & requests", "sap-icon://comment"],
    ["cMessages", "Messages from us", "sap-icon://email"]
  ];
  // Detail pages highlight their list page in the menu.
  var PARENT = { alert: "alerts", incident: "incidents", cBill: "cBills", guide: "help", cGuide: "help" };

  return BaseController.extend("sw.portal.controller.Shell", {
    onInit: function () {
      this.model("shell", { items: [], selected: "", who: "" });
      this.router().attachRouteMatched(this._onRoute, this);
      this.getOwnerComponent().getEventBus().subscribe("sw", "changed", this._counts, this);
    },

    _onRoute: function (e) {
      var name = e.getParameter("name");
      if (name === "start") { return; }
      var s = this.session(), key = (s.getProperty("/role") || "") + "|" + (s.getProperty("/customerId") || "");
      if (key !== this._identity) { this._identity = key; this._buildMenu(); }
      this.model("shell").setProperty("/selected", PARENT[name] || name);
      this._counts();
    },

    _buildMenu: function () {
      var s = this.session(), m = this.model("shell");
      if (s.getProperty("/isStaff")) {
        var pages = s.getProperty("/pages"), role = s.getProperty("/role");
        m.setProperty("/items", ORDER.filter(function (k) { return pages[k]; }).map(function (k) {
          var text = k === "complaints" && role === "billing" ? "Customer questions" : STAFF_ITEMS[k][0];
          return { key: k, base: text, text: text, icon: STAFF_ITEMS[k][1] };
        }));
        m.setProperty("/who", s.getProperty("/displayName"));
      } else {
        m.setProperty("/items", CUSTOMER_ITEMS.map(function (c) { return { key: c[0], base: c[1], text: c[1], icon: c[2] }; }));
        m.setProperty("/who", s.getProperty("/displayName"));
        var self = this;
        this.get("/customers").then(function (rows) {
          if (rows[0]) { m.setProperty("/who", rows[0].customer_id + " · " + rows[0].customer_type); }
        }).catch(function () { self._identity = null; });
      }
    },

    /** Show how many items are waiting next to each menu entry. */
    _counts: function () {
      var s = this.session(), m = this.model("shell");
      var set = function (key, n) {
        m.getProperty("/items").forEach(function (it, i) {
          if (it.key === key) { m.setProperty("/items/" + i + "/text", it.base + (n ? " (" + n + ")" : "")); }
        });
      };
      if (s.getProperty("/isStaff")) {
        this.get("/dashboard").then(function (d) {
          set("alerts", d.open_risk_cases);
          set("bills", d.drafts_on_hold);
          set("complaints", d.manual_triage);
          set("incidents", d.open_incidents);
        }).catch(function () {});
      } else if (s.getProperty("/customerId")) {
        this.get("/customers/" + s.getProperty("/customerId") + "/complaints").then(function (rows) {
          set("cRequests", rows.filter(function (r) { return r.status === "open" || r.status === "exception"; }).length);
        }).catch(function () {});
      }
    },

    onNavSelect: function (e) {
      var key = e.getParameter("item").getKey();
      if (key === "help") { key = this.session().getProperty("/isStaff") ? "guide" : "cGuide"; }
      this.navTo(key);
    },

    onToggleSide: function () {
      var tp = this.byId("toolPage");
      tp.setSideExpanded(!tp.getSideExpanded());
    },

    onSwitchUser: function () { this.navTo("start"); }
  });
});
