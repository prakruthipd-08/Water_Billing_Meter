sap.ui.define(["sw/portal/controller/BaseController", "sw/portal/model/api"], function (BaseController, api) {
  "use strict";

  var FLOW = [
    ["sap-icon://download", "1. Data comes in", "Hourly meter readings, draft bills and customer complaints."],
    ["sap-icon://inspection", "2. The system checks it", "Recalculates every bill, watches for leaks and spikes, sorts complaints by team."],
    ["sap-icon://alert", "3. Problems go to a person", "Anything suspicious becomes an alert or an incident. Nothing changes on its own."],
    ["sap-icon://approvals", "4. Staff decide", "Correct the bill, request an inspection, or dismiss – always with a reason."],
    ["sap-icon://email", "5. Customer is told", "Messages to customers are only created after staff approve them."]
  ];

  return BaseController.extend("sw.portal.controller.Start", {
    onInit: function () {
      this.model("start", {
        staff: [
          { role: "admin", name: "Administrator", icon: "sap-icon://manager",
            what: "Sees everything: alerts, bills, complaints, incidents, sent messages, activity and model performance." },
          { role: "billing", name: "Billing team", icon: "sap-icon://receipt",
            what: "Reviews bills held for errors, corrects them, and answers customers' questions about bills." },
          { role: "support", name: "Support team", icon: "sap-icon://headset",
            what: "Handles complaints, sorts unclear tickets, reviews leak/usage alerts and resolves incidents." }
        ],
        customers: [], flow: this._flowHtml()
      });
      // Customer list for the demo picker (read with the admin demo key).
      var self = this;
      api.get({ getProperty: function (p) { return p === "/apiKey" ? "admin-demo-key" : self.session().getProperty(p); } },
              "/customers").then(function (rows) { self.model("start").setProperty("/customers", rows); })
        .catch(this.error.bind(this));
    },

    _flowHtml: function () {
      return "<div class='swFlow'>" + FLOW.map(function (f) {
        return "<div class='swFlowStep'><div class='swFlowTitle'>" + f[1] + "</div><div class='swFlowText'>" + f[2] + "</div></div>";
      }).join("<div class='swFlowArrow'>→</div>") + "</div>";
    },

    onStaff: function (e) {
      var role = e.getSource().getBindingContext("start").getProperty("role");
      this.getOwnerComponent().signInStaff(role);
      this.navTo("home");
    },

    onCustomer: function () {
      this.navTo("cHome", { customerId: this.byId("custPick").getSelectedKey() || "C001" });
    }
  });
});
