sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  var ACTIVE = ["open", "confirmed", "inspection_requested"];
  var DONE = { correct: "Bill corrected", dismiss: "Dismissed – no problem", resolve: "Marked as fixed",
               request_inspection: "Meter inspection requested", confirm: "Problem confirmed" };

  return BaseController.extend("sw.portal.controller.staff.AlertDetail", {
    onInit: function () {
      this.model("a", {});
      this.onRoute("alert", function (e) { this._id = e.getParameter("arguments").caseId; this.load(); });
    },

    load: function () {
      var self = this;
      return this.get("/risks/" + this._id).then(function (c) { self._show(c); }).catch(this.error.bind(this));
    },

    _show: function (c) {
      var L = this.L, ev = c.evidence || {}, billing = c.case_type === "billing", facts = [], checks = [];
      if (billing) {
        var b = c.bill || {}, p = b.payload || {};
        facts = [
          { label: "Customer", value: c.customer_id },
          { label: "Bill", value: c.bill_id + " · " + L.month(b.billing_month) },
          { label: "Amount on the draft bill", value: L.inr(ev.draft_amount_inr), state: "Error" },
          { label: "Correct amount (from meter)", value: L.inr(ev.expected_amount_inr), state: "Success" },
          { label: "Difference", value: L.inr(ev.difference_inr), state: ev.difference_inr ? "Warning" : "None" },
          { label: "Water billed", value: L.kl(p.billed_usage_kl) },
          { label: "Water used on the meter", value: L.kl(ev.expected_usage_kl) },
          { label: "Bill is currently", value: L.billStatus(b.status).text, state: L.billStatus(b.status).state }
        ];
        checks = L.checks(ev.checks);
      } else {
        var f = ev.first || {}, l = ev.latest || {};
        facts = [
          { label: "Customer", value: c.customer_id + (ev.customer_type ? " · " + ev.customer_type : "") },
          { label: "First noticed", value: L.dateTime(c.first_event_at) },
          { label: "Latest reading flagged", value: L.dateTime(c.last_event_at) },
          { label: "Readings flagged", value: String(c.alert_count) },
          { label: "Water used in the first flagged hour", value: L.kl(f.usage_kl), state: "Error" },
          { label: "Normal for that hour", value: L.kl(f.same_hour_median_kl), state: "Success" },
          { label: "Latest flagged hour", value: L.kl(l.usage_kl), state: "Error" },
          { label: "Normal for that hour", value: L.kl(l.same_hour_median_kl), state: "Success" }
        ];
        if (ev.usage_history_kl) {   // unusual monthly bill usage
          facts = [{ label: "Customer", value: c.customer_id }, { label: "Bill", value: c.bill_id },
                   { label: "Water used this month", value: L.kl(ev.expected_usage_kl), state: "Error" },
                   { label: "Previous months", value: ev.usage_history_kl.map(function (v) { return Math.round(v); }).join(", ") + " kL" }];
        }
      }
      var reasons = [];
      (c.reasons || []).forEach(function (r) {
        var short = r.replace(/\(avg [^)]*\)/, "").replace(/\d+(\.\d+)? robust SDs/, "far");
        if (reasons.indexOf(short) < 0 && reasons.length < 5) { reasons.push(short); }
      });
      var active = ACTIVE.indexOf(c.status) >= 0;
      this.model("a").setData({
        case_id: c.case_id, status: c.status, severity: c.severity, case_type: c.case_type, bill_id: c.bill_id,
        customer_id: c.customer_id, raw: c,
        title: L.caseTitle(c.case_type, c.alert_type, c.bill_id),
        subtitle: "Customer " + c.customer_id + " · raised " + L.dateTime(c.first_event_at) +
          (billing ? " · the bill is held until you decide" : " · bills are never changed automatically for usage alerts"),
        reasons: reasons, recommended: c.recommended_action, facts: facts, checks: checks,
        tech: JSON.stringify({ risk_score: c.risk_score, model_version: c.model_version, evidence: ev }, null, 2),
        options: active ? this._options(c) : [], pick: null, reason: "", notify: false, message: "",
        amount: ev.expected_amount_inr, active: active,
        doneText: active ? "" : "Decision made: " + (DONE[c.disposition] || L.caseStatus(c.status).text) +
          (c.reviewed_by ? " by " + L.actor(c.reviewed_by) : "") + (c.disposition_reason ? " – “" + c.disposition_reason + "”" : ""),
        audit: c.audit || []
      });
      var list = this.byId("decisionList");
      if (list) { list.removeSelections(true); }
    },

    _options: function (c) {
      var o = [], s = c.status, ev = c.evidence || {}, L = this.L;
      var month = c.bill ? L.month(c.bill.billing_month) : "";
      if (c.case_type === "billing") {
        o.push({ action: "correct", icon: "sap-icon://edit", needReason: true, notify: true,
          label: "Correct the bill and send it",
          help: "The bill is changed to the correct amount and released to the customer.",
          message: "We checked your bill " + c.bill_id + " for " + month + " before sending it and corrected it to " +
                   L.inr(ev.expected_amount_inr) + ". No action is needed from you." });
        o.push({ action: "dismiss", icon: "sap-icon://accept", needReason: true, notify: false,
          label: "The bill is right – release it as it is",
          help: "Use this if you checked and the draft amount is actually correct. The bill is released unchanged.",
          message: "Your bill " + c.bill_id + " for " + month + " has been reviewed and issued." });
        if (s === "open") {
          o.push({ action: "confirm", icon: "sap-icon://flag", needReason: false, notify: false,
            label: "Confirm the problem – decide later",
            help: "Marks the alert as a real problem. The bill stays on hold until you correct or release it.", message: "" });
        }
      } else {
        if (s !== "inspection_requested") {
          o.push({ action: "request_inspection", icon: "sap-icon://wrench", needReason: false, notify: true,
            label: "Ask for a meter inspection",
            help: "Sends a technician to check the meter and pipes. The alert stays open until the result is known.",
            message: "We noticed unusually high water use at your premises around " + L.date(c.first_event_at) +
                     ". This can be a leak. Our team will contact you to arrange a meter inspection." });
        }
        if (s === "open") {
          o.push({ action: "confirm", icon: "sap-icon://flag", needReason: false, notify: true,
            label: "Confirm a real problem (e.g. a leak) – follow up later",
            help: "Marks it as real so it is tracked. Nothing is changed on the customer's bill.",
            message: "We noticed unusually high water use at your premises. Please check for leaks or taps left running." });
        }
        o.push({ action: "resolve", icon: "sap-icon://complete", needReason: true, notify: false,
          label: "It's explained or fixed – close it",
          help: "For example, the leak was repaired or the customer confirmed extra use (an event, cleaning…).",
          message: "Thank you – the unusual water use at your premises has been looked into and is resolved." });
        o.push({ action: "dismiss", icon: "sap-icon://decline", needReason: true, notify: false,
          label: "False alarm – close it",
          help: "Use this if the reading was wrong or the usage is normal for this customer.", message: "" });
      }
      return o;
    },

    onPick: function (e) {
      var opt = e.getParameter("listItem").getBindingContext("a").getObject(), m = this.model("a");
      m.setProperty("/pick", opt);
      m.setProperty("/notify", !!opt.notify);
      m.setProperty("/message", opt.message);
    },

    onSubmit: function () {
      var d = this.model("a").getData(), pick = d.pick, self = this;
      if (pick.needReason && !(d.reason || "").trim()) {
        this.error(new Error("Please write a short reason first – it is kept in the history."));
        return;
      }
      var body = { action: pick.action, reason: (d.reason || "").trim() || null, notify_customer: !!d.notify,
                   message: d.notify ? d.message : null };
      if (pick.action === "correct") { body.corrected_amount_inr = parseFloat(d.amount); }
      this.patch("/risks/" + d.case_id, body).then(function (c) {
        self.toast("Saved: " + pick.label);
        self.getOwnerComponent().getEventBus().publish("sw", "changed");
        self._show(c);
      }).catch(this.error.bind(this));
    },

    onNext: function () {
      var d = this.model("a").getData(), self = this;
      this.get("/risks?status=open&case_type=" + d.case_type + "&limit=1").then(function (rows) {
        if (rows.length) { self.navTo("alert", { caseId: rows[0].case_id }); } else {
          self.toast("No more alerts of this type to do. Well done!");
          self.navTo("alerts");
        }
      }).catch(this.error.bind(this));
    },

    onAll: function () { this.navTo("alerts"); }
  });
});
