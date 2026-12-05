sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  return BaseController.extend("sw.portal.controller.staff.Home", {
    onInit: function () {
      this.model("home", { todo: [], stats: [], total: null });
      this.onRoute("home", this.load);
    },

    load: function () {
      var self = this, s = this.session(), pages = s.getProperty("/pages"), role = s.getProperty("/role");
      this.get("/dashboard").then(function (d) {
        var todo = [];
        if (pages.alerts && role !== "support") {
          todo.push({ count: d.open_billing_cases, icon: "sap-icon://receipt", color: "#bb0000",
            title: "Bills held because they look wrong",
            text: "These draft bills were stopped before reaching the customer. Check the numbers and correct or release each one.",
            button: "Review bill alerts", route: "alerts", query: { type: "billing" } });
        }
        if (pages.alerts && role !== "billing") {
          todo.push({ count: d.open_consumption_cases, icon: "sap-icon://line-charts", color: "#e76500",
            title: "Possible leaks or unusual water use",
            text: "A customer's meter shows much more water than normal. Decide whether to request an inspection or dismiss it.",
            button: "Review usage alerts", route: "alerts", query: { type: "consumption" } });
        }
        if (pages.complaints) {
          todo.push(role === "billing"
            ? { count: d.bill_questions_open, icon: "sap-icon://question-mark", color: "#0070f2",
                title: "Customer questions about bills",
                text: "Customers asked about a specific bill. Open each one, reply and close it.",
                button: "Answer questions", route: "complaints", query: { view: "bills" } }
            : { count: d.manual_triage, icon: "sap-icon://person-placeholder", color: "#0070f2",
                title: "Complaints that need sorting",
                text: "The system wasn't sure which team should handle these, or they sound urgent. Pick the right team.",
                button: "Sort complaints", route: "complaints", query: { view: "triage" } });
        }
        if (pages.incidents) {
          todo.push({ count: d.open_incidents, icon: "sap-icon://group", color: "#7800a4",
            title: "Incidents: many complaints, one problem",
            text: "Similar complaints arriving together were grouped. Confirm the group, fix the issue, then close all tickets at once.",
            button: "Work on incidents", route: "incidents" });
        }
        var stats = [
          { label: "Bills checked", value: d.drafts_validated, hint: d.errors_caught_before_publication + " errors caught before sending" },
          { label: "Bills on hold", value: d.drafts_on_hold, hint: "waiting for a decision" },
          { label: "Complaints received", value: d.complaints, hint: d.open_complaints + " still open" },
          { label: "Meter readings received", value: (d.readings_ingested || 0).toLocaleString("en-IN"),
            hint: d.quarantined_readings + " set aside (conflicting)" },
          { label: "Messages to customers", value: d.notifications_queued, hint: "approved by staff" }
        ];
        self.model("home").setData({ todo: todo, stats: stats,
          total: todo.reduce(function (a, t) { return a + (t.count || 0); }, 0) });
      }).catch(this.error.bind(this));
    },

    onTodo: function (e) {
      var t = e.getSource().getBindingContext("home").getObject();
      this.navTo(t.route, {}, t.query);
    }
  });
});
