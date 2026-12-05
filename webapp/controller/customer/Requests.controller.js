sap.ui.define([
  "sw/portal/controller/BaseController",
  "sap/ui/core/Fragment"
], function (BaseController, Fragment) {
  "use strict";

  return BaseController.extend("sw.portal.controller.customer.Requests", {
    onInit: function () {
      this.model("cr", []);
      this.model("rq", {});
      this.onRoute("cRequests", function (e) {
        var q = e.getParameter("arguments")["?query"] || {};
        this.load();
        if (q.new) { this.openAsk(null); }
      });
    },

    load: function () {
      var self = this, L = this.L;
      return this.get("/customers/" + this.cid() + "/complaints").then(function (rows) {
        rows.forEach(function (r) {
          r.meta = "Request " + r.complaint_id + " · sent " + L.dateTime(r.created_at_ist) + (r.bill_id ? " · about bill " + r.bill_id : "") +
            (r.team ? " · handled by our " + r.team + " team" : "");
          r.reply = r.status === "closed" && r.status_reason ? "Our reply: " + r.status_reason.replace(/^resolved via INC-\S+$/, "The problem was fixed.") : "";
        });
        self.model("cr", rows);
      }).catch(this.error.bind(this));
    },

    afterAsk: function () { this.load(); },
    onReport: function () { this.openAsk(null); },

    onPress: function (e) {
      var r = e.getParameter("listItem").getBindingContext("cr").getObject(), v = this.getView();
      var steps = (r.history || []).map(function (h) {
        var ev = h.event || "", title = ({
          received: "We received your request", routed: "Sent to our " + h.team + " team",
          linked_to_incident: "Linked to a known problem that other customers also reported",
          assigned: "Moved to our " + h.team + " team", marked_exception: "We're still working on your request",
          closed_with_incident: "The problem was fixed and your request was closed",
          "status:closed": "Answered and closed", "status:open": "Reopened – we're looking at it again"
        })[ev] || (ev === "unlinked" ? "" : "Closed");
        return { title: title, at: h.at };
      }).filter(function (s) { return s.title; });
      this.model("rq", Object.assign({}, r, { steps: steps }));
      if (!this._req) {
        this._req = Fragment.load({ id: v.getId(), name: "sw.portal.view.fragment.RequestDetail", controller: this })
          .then(function (d) { v.addDependent(d); return d; });
      }
      this._req.then(function (d) { d.open(); });
    },

    onReqClose: function () { this.byId("reqDialog").close(); },
    onOpenBill: function () { this.byId("reqDialog").close(); this.navTo("cBill", { billId: this.model("rq").getProperty("/bill_id") }); }
  });
});
