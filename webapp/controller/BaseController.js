sap.ui.define([
  "sap/ui/core/mvc/Controller",
  "sap/ui/core/Fragment",
  "sap/ui/core/routing/History",
  "sap/ui/model/json/JSONModel",
  "sap/m/MessageBox",
  "sap/m/MessageToast",
  "sw/portal/model/api",
  "sw/portal/model/labels"
], function (Controller, Fragment, History, JSONModel, MessageBox, MessageToast, api, L) {
  "use strict";

  /** Shared helpers for every page: API calls, navigation, plain-language formatters. */
  return Controller.extend("sw.portal.controller.BaseController", {
    L: L,

    session: function () { return this.getOwnerComponent().getModel("session"); },
    router: function () { return this.getOwnerComponent().getRouter(); },
    cid: function () { return this.session().getProperty("/customerId"); },

    get: function (path) { return api.get(this.session(), path); },
    post: function (path, body) { return api.post(this.session(), path, body); },
    patch: function (path, body) { return api.patch(this.session(), path, body); },

    model: function (name, data) {
      var m = this.getView().getModel(name);
      if (!m) { m = new JSONModel(data); this.getView().setModel(m, name); } else if (data !== undefined) { m.setData(data); }
      return m;
    },

    onRoute: function (routeName, fn) {
      this.router().getRoute(routeName).attachPatternMatched(fn, this);
    },

    navTo: function (route, args, query) {
      var a = Object.assign({}, args || {});
      if (query) { a["?query"] = query; }
      if (route.charAt(0) === "c" && route !== "complaints" && !a.customerId) { a.customerId = this.cid(); }
      this.router().navTo(route, a);
    },

    /** Back button: browser history if there is one, otherwise the parent page. */
    onNavBack: function () {
      var parent = this.getView().data("parent") || (this.session().getProperty("/isStaff") ? "home" : "cHome");
      if (History.getInstance().getPreviousHash() !== undefined) { window.history.go(-1); } else { this.navTo(parent); }
    },

    error: function (e) {
      var msg = (e && e.message) || String(e);
      MessageBox.error(msg.replace(/^\d{3}: /, ""), { title: "That didn't work" });
    },
    toast: function (msg) { MessageToast.show(msg, { duration: 3000 }); },

    // ---------------- customer "ask a question / report a problem" dialog ----------------
    ASK_TOPICS: {
      bill: [
        { key: "high", text: "The amount looks too high", sentence: "My bill amount looks too high." },
        { key: "usage", text: "The water used doesn't look right", sentence: "The water usage on my bill does not look right." },
        { key: "twice", text: "I think I was charged twice", sentence: "I think I was charged twice on this bill." },
        { key: "view", text: "I can't download or view this bill", sentence: "I cannot download or view my bill on the portal." },
        { key: "other", text: "Something else", sentence: "" }
      ],
      problem: [
        { key: "supply", text: "No water or very low pressure", sentence: "There is no water supply or the water pressure is very low." },
        { key: "leak", text: "A leak or burst pipe", sentence: "There is a water leak or burst pipe at my premises." },
        { key: "meter", text: "A problem with my meter", sentence: "My water meter seems faulty or the reading looks wrong." },
        { key: "portal", text: "The website or portal isn't working", sentence: "The customer portal is not working for me." },
        { key: "other", text: "Something else", sentence: "" }
      ]
    },

    /** Open the dialog. bill: {bill_id, billing_month} to ask about a bill, or null for a general problem. */
    openAsk: function (bill) {
      var v = this.getView(), L = this.L;
      this.model("ask", {
        mode: bill ? "bill" : "problem", bill_id: bill ? bill.bill_id : null,
        title: bill ? "Ask about bill " + bill.bill_id + " (" + L.month(bill.billing_month) + ")" : "Report a problem",
        intro: bill ? "Your question goes straight to our Billing team, together with this bill."
          : "Tell us what's wrong. We'll send it to the right team straight away.",
        topics: this.ASK_TOPICS[bill ? "bill" : "problem"], topic: 0, details: "", done: false, result: ""
      });
      if (!this._askDialog) {
        this._askDialog = Fragment.load({ id: v.getId(), name: "sw.portal.view.fragment.AskQuestion", controller: this })
          .then(function (d) { v.addDependent(d); return d; });
      }
      return this._askDialog.then(function (d) { d.open(); return d; });
    },

    onAskSend: function () {
      var a = this.model("ask").getData(), t = a.topics[a.topic] || a.topics[0], details = (a.details || "").trim(), self = this;
      if (t.key === "other" && !details) { this.error(new Error("Please tell us a little more in the box.")); return; }
      var text = (t.sentence + " " + details).trim();
      this.post("/complaints", { complaint_id: "WEB" + Date.now().toString().slice(-8), complaint_text: text, bill_id: a.bill_id })
        .then(function (r) {
          var m = self.model("ask");
          m.setProperty("/done", true);
          m.setProperty("/result", "Thank you. Your request number is " + r.complaint_id + ". It was sent to our " + r.routing.team + " team." +
            (r.incident_id ? " Other customers have reported the same problem, so our team is already looking into it." : ""));
          self.getOwnerComponent().getEventBus().publish("sw", "changed");
          if (self.afterAsk) { self.afterAsk(r); }
        }).catch(this.error.bind(this));
    },
    onAskClose: function () { this.byId("askDialog").close(); },
    onAskToRequests: function () { this.byId("askDialog").close(); this.navTo("cRequests"); },

    // ---------------- formatters (usable from XML as '.fmtX') ----------------
    fmtInr: function (v) { return L.inr(v); },
    fmtKl: function (v) { return L.kl(v); },
    fmtDate: function (v) { return L.date(v); },
    fmtDateTime: function (v) { return L.dateTime(v); },
    fmtMonth: function (v) { return L.month(v); },
    fmtPct: function (v) { return v === null || v === undefined ? "–" : Math.round(v * 100) + "%"; },
    fmtCaseTitle: function (type, alert, bill) { return L.caseTitle(type, alert, bill); },
    fmtCaseStatus: function (s) { return L.caseStatus(s).text; },
    fmtCaseState: function (s) { return L.caseStatus(s).state; },
    fmtSeverity: function (s) { return s === "high" ? "Urgent" : s === "medium" ? "Normal" : "Low"; },
    fmtSeverityState: function (s) { return s === "high" ? "Error" : s === "medium" ? "Warning" : "Information"; },
    fmtBillStatus: function (s) { return L.billStatus(s).text; },
    fmtBillState: function (s) { return L.billStatus(s).state; },
    fmtBillCheck: function (e) { return L.billError(e); },
    fmtTicketStatus: function (s) { return L.ticketStatus(s).text; },
    fmtTicketState: function (s) { return L.ticketStatus(s).state; },
    fmtIncStatus: function (s) { return L.incidentStep(s).label; },
    fmtIncState: function (s) { return L.incidentStep(s).state; },
    fmtIncProgress: function (s) { return L.incidentStep(s).progress; },
    fmtAction: function (a) { return L.action(a); },
    fmtActor: function (a) { return L.actor(a); },
    fmtWho: function (actor, reason) { return L.actor(actor) + (reason ? " – “" + reason + "”" : ""); },
    fmtTriage: function (urgent, manual) {
      return urgent ? "Urgent – needs a person" : manual ? "Needs sorting by a person" : "Sorted automatically";
    },
    fmtTriageState: function (urgent, manual) { return urgent ? "Error" : manual ? "Warning" : "Success"; },
    fmtCustStatus: function (s) { return L.customerTicket(s).text; },
    fmtCustState: function (s) { return L.customerTicket(s).state; },
    fmtCustBill: function (s) { return L.customerBill(s).text; },
    fmtCustBillState: function (s) { return L.customerBill(s).state; },
    fmtNotEmpty: function (v) { return !!(v && (v.length === undefined || v.length)); }
  });
});
