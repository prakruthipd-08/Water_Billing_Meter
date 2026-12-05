sap.ui.define([
  "sap/ui/core/UIComponent",
  "sap/ui/model/json/JSONModel"
], function (UIComponent, JSONModel) {
  "use strict";

  /** Demo sign-in. Each role maps to a demo API key on the server. */
  var STAFF = {
    admin: { name: "Administrator", key: "admin-demo-key", initials: "AD" },
    billing: { name: "Billing team", key: "billing-demo-key", initials: "BT" },
    support: { name: "Support team", key: "support-demo-key", initials: "ST" }
  };
  // What each staff role can open in the sidebar (mirrors ROLE_PERMISSIONS on the server).
  var PAGES = {
    admin: ["home", "alerts", "bills", "complaints", "incidents", "messages", "activity", "performance"],
    billing: ["home", "alerts", "bills", "complaints", "messages", "activity"],
    support: ["home", "alerts", "complaints", "incidents", "messages", "activity"]
  };

  return UIComponent.extend("sw.portal.Component", {
    metadata: { manifest: "json", interfaces: ["sap.ui.core.IAsyncContentCreation"] },

    init: function () {
      UIComponent.prototype.init.apply(this, arguments);
      var params = new URLSearchParams(window.location.search);
      this.setModel(new JSONModel({
        apiBase: params.get("api") || "",
        asOf: "2025-12-15",          // demo "today" inside the 2025 data
        role: null, isStaff: false, customerId: null, apiKey: "", displayName: "", initials: "",
        pages: {}
      }), "session");

      var router = this.getRouter();
      router.attachBeforeRouteMatched(this._applyIdentity, this);
      router.initialize();
    },

    STAFF: STAFF,

    /** Sign in as a staff role (remembered in this browser). */
    signInStaff: function (role) {
      window.localStorage.setItem("sw.staffRole", role);
      this._setStaff(role);
    },

    _setStaff: function (role) {
      var s = this.getModel("session"), r = STAFF[role], pages = {};
      PAGES[role].forEach(function (p) { pages[p] = true; });
      s.setData(Object.assign(s.getData(), {
        role: role, isStaff: true, customerId: null, apiKey: r.key, displayName: r.name, initials: r.initials,
        pages: pages, canLogComplaint: role !== "billing", canCheckBill: role !== "support",
        canIncident: role !== "billing"
      }));
    },

    _setCustomer: function (cid) {
      var s = this.getModel("session");
      s.setData(Object.assign(s.getData(), {
        role: "customer", isStaff: false, customerId: cid, apiKey: "customer-" + cid.toLowerCase() + "-key",
        displayName: "Customer " + cid, initials: cid.slice(1), pages: {}
      }));
    },

    // Who you are follows the address: customer/<id>/... is that customer;
    // staff/... uses the staff role chosen on the start page (default: Administrator).
    _applyIdentity: function (e) {
      var name = e.getParameter("name"), args = e.getParameter("arguments") || {};
      if (name === "start") { return; }
      if (args.customerId) {
        this._setCustomer(args.customerId.toUpperCase());
      } else {
        var role = window.localStorage.getItem("sw.staffRole");
        this._setStaff(STAFF[role] ? role : "admin");
      }
    }
  });
});
