sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  return BaseController.extend("sw.portal.controller.staff.Incidents", {
    onInit: function () {
      this.model("inc", []);
      this.onRoute("incidents", this.load);
    },
    load: function () {
      var self = this;
      this.get("/incidents").then(function (rows) {
        rows.forEach(function (r) { r.title = r.title.replace(/^Candidate (\w+) incident: /, function (_, c) { return c.charAt(0).toUpperCase() + c.slice(1) + ": "; }); });
        self.model("inc", rows);
      }).catch(this.error.bind(this));
    },
    onPress: function (e) {
      var src = e.getParameter("listItem") || e.getSource();
      this.navTo("incident", { incidentId: src.getBindingContext("inc").getProperty("incident_id") });
    }
  });
});
