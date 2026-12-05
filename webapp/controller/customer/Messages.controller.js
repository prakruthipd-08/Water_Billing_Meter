sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  return BaseController.extend("sw.portal.controller.customer.Messages", {
    onInit: function () {
      this.model("cm", []);
      this.onRoute("cMessages", function () {
        var self = this;
        this.get("/customers/" + this.cid() + "/summary?as_of=" + this.session().getProperty("/asOf"))
          .then(function (d) { self.model("cm", d.notifications || []); }).catch(this.error.bind(this));
      });
    }
  });
});
