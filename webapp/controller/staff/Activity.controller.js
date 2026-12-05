sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  var ENTITY = { risk_case: "Alert #", incident: "Incident ", complaint: "Ticket ", bill: "Bill ", reading: "Reading " };
  return BaseController.extend("sw.portal.controller.staff.Activity", {
    onInit: function () {
      this.model("act", { rows: [], all: [], who: "people" });
      this.onRoute("activity", this.load);
    },
    load: function () {
      var self = this;
      this.get("/audit?limit=2000").then(function (rows) {
        rows.forEach(function (r) {
          var d = r.details || {};
          r.on = (ENTITY[r.entity_type] || r.entity_type + " ") + r.entity_id;
          r.summary = [d.reason ? "“" + d.reason + "”" : "", d.corrected_amount_inr ? "new amount ₹ " + d.corrected_amount_inr : "",
                       d.team ? "team: " + d.team : "", d.closed_tickets ? d.closed_tickets.length + " tickets closed" : "",
                       d.notification_id || (d.customers_notified && d.customers_notified.length) ? "customer notified" : ""]
            .filter(Boolean).join(" · ");
        });
        self.model("act").setProperty("/all", rows);
        self._apply();
      }).catch(this.error.bind(this));
    },
    _apply: function () {
      var m = this.model("act"), people = m.getProperty("/who") === "people";
      m.setProperty("/rows", m.getProperty("/all").filter(function (r) {
        return !people || (r.actor !== "system" && ["validate_bill", "submit_complaint"].indexOf(r.action) < 0);
      }));
    }
  });
});
