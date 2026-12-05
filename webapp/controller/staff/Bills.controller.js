sap.ui.define([
  "sw/portal/controller/BaseController",
  "sap/ui/core/Fragment"
], function (BaseController, Fragment) {
  "use strict";

  var EXAMPLES = {
    over: { bill_id: "B0003", customer_id: "C001", billing_month: "2025-04", opening_reading_kl: 3651.015,
            closing_reading_kl: 4629.003, billed_usage_kl: 977.988, rate_inr_per_kl: 80, fixed_charge_inr: 500,
            draft_amount_inr: 98423.80 },
    ok: { bill_id: "B0002", customer_id: "C001", billing_month: "2025-03", opening_reading_kl: 2694.278,
          closing_reading_kl: 3651.015, billed_usage_kl: 956.737, rate_inr_per_kl: 80, fixed_charge_inr: 500,
          draft_amount_inr: 77038.96 }
  };

  return BaseController.extend("sw.portal.controller.staff.Bills", {
    onInit: function () {
      this.model("bills", { rows: [], all: [], filter: "on_hold", q: "" });
      this.model("bd", {});
      this.model("bc", Object.assign({}, EXAMPLES.over));
      this.model("bcr", {});
      this.onRoute("bills", function (e) {
        var q = e.getParameter("arguments")["?query"] || {};
        if (q.filter) { this.model("bills").setProperty("/filter", q.filter); }
        this.load();
      });
    },

    load: function () {
      var self = this;
      this.get("/bills").then(function (rows) {
        rows.sort(function (a, b) { return (b.updated_at || "").localeCompare(a.updated_at || "") || b.bill_id.localeCompare(a.bill_id); });
        self.model("bills").setProperty("/all", rows);
        self._apply();
      }).catch(this.error.bind(this));
    },

    onSearch: function (e) { this.model("bills").setProperty("/q", (e.getParameter("newValue") || "").toUpperCase()); this._apply(); },

    _apply: function () {
      var m = this.model("bills"), f = m.getProperty("/filter"), q = m.getProperty("/q");
      m.setProperty("/rows", m.getProperty("/all").filter(function (r) {
        return (f === "all" || r.status === f) && (!q || r.customer_id.indexOf(q) >= 0 || r.bill_id.toUpperCase().indexOf(q) >= 0);
      }));
    },

    _dialog: function (name) {
      var v = this.getView();
      this._dialogs = this._dialogs || {};
      if (!this._dialogs[name]) {
        this._dialogs[name] = Fragment.load({ id: v.getId(), name: "sw.portal.view.fragment." + name, controller: this })
          .then(function (d) { v.addDependent(d); return d; });
      }
      return this._dialogs[name];
    },
    onCloseDialog: function (e) { e.getSource().getParent().close(); },

    // ----- bill details -----
    onPress: function (e) {
      var id = e.getParameter("listItem").getBindingContext("bills").getProperty("bill_id"), self = this, L = this.L;
      this.get("/bills/" + encodeURIComponent(id)).then(function (b) {
        var v = b.validation || {}, p = b.payload || {}, held = b.status === "on_hold";
        self.model("bd").setData({
          bill_id: b.bill_id, month: L.month(b.billing_month), case_id: b.case_id,
          headline: held ? "On hold: " + L.billError(b.error_type).toLowerCase() + ". It has not been sent to the customer."
            : b.status === "corrected" ? "This bill was corrected by staff and then sent to the customer."
              : "All checks passed. The bill was approved and sent.",
          headlineType: held ? "Error" : b.status === "corrected" ? "Information" : "Success",
          facts: [
            { label: "Customer", value: b.customer_id },
            { label: "Amount now on the bill", value: L.inr(p.draft_amount_inr) },
            { label: "Correct amount (from meter)", value: L.inr(v.expected_amount_inr), state: "Success" },
            { label: "Water billed", value: L.kl(p.billed_usage_kl) },
            { label: "Water used on the meter", value: L.kl(v.expected_usage_kl) },
            { label: "Status", value: L.billStatus(b.status).text, state: L.billStatus(b.status).state }
          ],
          checks: L.checks(v.checks), questions: b.questions || []
        });
        return self._dialog("BillDetail").then(function (d) { d.open(); });
      }).catch(this.error.bind(this));
    },

    onOpenCase: function (e) {
      e.getSource().getParent().close();
      this.navTo("alert", { caseId: this.model("bd").getProperty("/case_id") });
    },

    // ----- check a new draft -----
    onCheckNew: function () {
      this.model("bcr").setData({});
      this._dialog("BillCheck").then(function (d) { d.open(); });
    },

    onExample: function (e) {
      this.model("bc").setData(Object.assign({}, EXAMPLES[e.getSource().data("ex")]));
      this.model("bcr").setData({});
    },

    onRunCheck: function () {
      var b = Object.assign({}, this.model("bc").getData()), self = this, L = this.L;
      ["opening_reading_kl", "closing_reading_kl", "billed_usage_kl", "rate_inr_per_kl", "fixed_charge_inr", "draft_amount_inr"]
        .forEach(function (k) { b[k] = parseFloat(b[k]); });
      if (!b.bill_id || !b.customer_id || !/^\d{4}-\d{2}$/.test(b.billing_month || "")) {
        this.error(new Error("Please fill in the bill number, customer and billing month (YYYY-MM)."));
        return;
      }
      this.post("/bills/validate?dry_run=true", b).then(function (r) {
        var held = r.decision === "hold", unusual = r.decision === "release_with_consumption_risk";
        self.model("bcr").setData({
          decision: r.decision, type: held ? "Error" : unusual ? "Warning" : "Success",
          headline: held
            ? "This bill is wrong: " + L.billError(r.error_type).toLowerCase() + ". A real draft like this would be put on hold and sent to the Billing team as an alert."
            : unusual ? "The amount is correct, but this month's usage is unusual. A real draft would be sent, and an alert would ask someone to look at the usage."
              : "This bill is correct. A real draft like this would be approved and sent to the customer.",
          facts: [
            { label: "Amount on the bill", value: L.inr(r.draft_amount_inr) },
            { label: "Correct amount", value: L.inr(r.expected_amount_inr), state: "Success" },
            { label: "Difference", value: L.inr(r.amount_difference_inr), state: r.amount_difference_inr ? "Warning" : "None" },
            { label: "Water used on the meter", value: L.kl(r.expected_usage_kl) }
          ],
          checks: L.checks(r.checks)
        });
      }).catch(this.error.bind(this));
    }
  });
});
