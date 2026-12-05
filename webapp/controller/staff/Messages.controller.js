sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  return BaseController.extend("sw.portal.controller.staff.Messages", {
    onInit: function () {
      this.model("msg", []);
      this.onRoute("messages", function () {
        var self = this;
        this.get("/notifications").then(function (r) { self.model("msg", r); }).catch(this.error.bind(this));
      });
    }
  });
});
