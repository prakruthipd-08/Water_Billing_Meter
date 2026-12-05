sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  return BaseController.extend("sw.portal.controller.customer.BillDetail", {
    onInit: function () {
      this.model("b", {});
      this.onRoute("cBill", function (e) { this._bill = e.getParameter("arguments").billId; this.load(); });
    },

    load: function () {
      var self = this, L = this.L;
      return this.get("/customers/" + this.cid() + "/bills/" + encodeURIComponent(this._bill)).then(function (b) {
        var checking = b.status === "being_checked";
        b.monthText = "Water bill for " + L.month(b.billing_month) + (b.issued_on ? " · issued " + L.date(b.issued_on) : "");
        b.amountText = checking ? "Not issued yet" : L.inr(b.amount_inr);
        b.note = checking ? "Our billing team is checking this bill before sending it to you. It will appear here with the amount once it's ready – you don't need to do anything."
          : b.status === "corrected" ? "We found and fixed a mistake in this bill before sending it to you. The amount shown is the corrected amount." : "";
        b.noteType = checking ? "Warning" : "Information";
        b.lines = checking ? [] : [
          { label: "Meter reading at the start of the month", how: "", value: L.kl(b.opening_reading_kl) },
          { label: "Meter reading at the end of the month", how: "", value: L.kl(b.closing_reading_kl) },
          { label: "Water used", how: "end reading − start reading", value: L.kl(b.usage_kl) },
          { label: "Water charge", how: L.kl(b.usage_kl) + " × " + L.inr(b.rate_inr_per_kl) + " per kL", value: L.inr(b.water_charge_inr) },
          { label: "Monthly fixed charge", how: "same every month", value: L.inr(b.fixed_charge_inr) },
          { label: "Total to pay", how: "water charge + fixed charge", value: L.inr(b.amount_inr), total: true }
        ];
        b.questions = (b.questions || []).map(function (q) {
          q.reply = q.status === "closed" && q.status_reason ? "Our reply: " + q.status_reason
            : "Request " + q.complaint_id + " · asked " + L.date(q.created_at_ist) + " · handled by our " + q.team + " team";
          return q;
        });
        self.model("b", b);
      }).catch(this.error.bind(this));
    },

    onAsk: function () { this.openAsk(this.model("b").getData()); },
    afterAsk: function () { this.load(); },
    onAll: function () { this.navTo("cBills"); }
  });
});
