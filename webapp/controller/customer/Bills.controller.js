sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  return BaseController.extend("sw.portal.controller.customer.Bills", {
    onInit: function () {
      this.model("cb", []);
      this.onRoute("cBills", function () {
        var self = this;
        this.get("/customers/" + this.cid() + "/bills").then(function (r) { self.model("cb", r); }).catch(this.error.bind(this));
      });
    },
    onPress: function (e) {
      var src = e.getParameter("listItem") || e.getSource();
      this.navTo("cBill", { billId: src.getBindingContext("cb").getProperty("bill_id") });
    }
  });
});
