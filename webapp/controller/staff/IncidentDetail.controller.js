sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  return BaseController.extend("sw.portal.controller.staff.IncidentDetail", {
    onInit: function () {
      this.model("i", {});
      this.onRoute("incident", function (e) { this._id = e.getParameter("arguments").incidentId; this.load(); });
    },

    load: function () {
      var self = this;
      return this.get("/incidents/" + encodeURIComponent(this._id)).then(function (d) { self._show(d); })
        .catch(this.error.bind(this));
    },

    _next: function (d) {
      var n = d.ticket_count, cat = d.category;
      switch (d.status) {
        case "candidate": return {
          title: "Step 1 of 5 – Are these really the same problem?",
          text: "The system noticed " + n + " similar " + cat + " complaints arriving close together. Read a few of the tickets below. If they describe the same problem, confirm the incident.",
          primary: { action: "confirm", label: "Yes – confirm the incident" },
          secondary: { action: "reject", label: "No – they're unrelated" },
          noteLabel: "Note", notePlaceholder: "Needed only if you reject: why aren't they the same problem?" };
        case "confirmed": return {
          title: "Step 2 of 5 – Start the investigation",
          text: "Check that the right team is responsible, then start investigating. The team works on the root cause once for all " + n + " tickets.",
          primary: { action: "start_investigation", label: "Start investigating" },
          secondary: { action: "reject", label: "Not one problem – reject" },
          noteLabel: "Note", notePlaceholder: "Optional (required if you reject)" };
        case "investigating": return {
          title: "Step 3 of 5 – Fix the problem",
          text: "When the problem has been fixed, describe what was done. This note is kept with the incident.",
          primary: { action: "mark_fixed", label: "Mark as fixed" },
          noteLabel: "What was fixed?", noteRequired: true, notePlaceholder: "e.g. Invoice PDF service restarted and patched" };
        case "fixed": return {
          title: "Step 4 of 5 – Check that the fix works",
          text: "Try it yourself or ask one affected customer. Only continue when you are sure the problem is gone.",
          primary: { action: "verify_fix", label: "Yes – the fix works" } };
        case "verified": return {
          title: "Step 5 of 5 – Close everything and tell the customers",
          text: "All open tickets in this incident will be closed together. Tickets you marked as exceptions stay open. Each affected customer gets one message.",
          primary: { action: "close", label: "Close the incident and all its tickets" }, notify: true };
        case "closed": return { text: "Done. This incident is closed and its tickets were closed together. Fix note: " + (d.resolution_note || "–") };
        default: return { text: "Rejected: these tickets are handled as separate complaints." };
      }
    },

    _show: function (d) {
      var L = this.L, idx = L.incidentStep(d.status).index;
      var steps = L.INCIDENT_STEPS.map(function (s, i) {
        var cls = d.status === "rejected" ? "" : i < idx ? "swStepDone" : i === idx ? "swStepNow" : "";
        return "<div class='swStep " + cls + "'><span class='swStepNum'>" + (i < idx ? "✓" : i + 1) + "</span>" + s.label + "</div>";
      }).join("<div class='swStepLine'></div>");
      var next = this._next(d);
      this.model("i").setData({
        incident_id: d.incident_id, status: d.status, team: d.team, category: d.category, ticket_count: d.ticket_count,
        title: d.title.replace(/^Candidate (\w+) incident: /, function (_, c) { return c.charAt(0).toUpperCase() + c.slice(1) + " problem: "; }),
        first: L.dateTime(d.first_ticket_at), last: L.dateTime(d.last_ticket_at),
        stepsHtml: "<div class='swSteps'>" + steps + "</div>", next: next, note: "", notify: true,
        message: "Good news: the " + d.category + " problem you reported has been fixed. Thank you for your patience. If you still have trouble, simply reply to your ticket.",
        editable: ["closed", "rejected"].indexOf(d.status) < 0, tickets: d.tickets, audit: d.audit
      });
      var t = this.byId("incTickets");
      if (t) { t.removeSelections(true); }
    },

    _patch: function (body, done) {
      var self = this;
      return this.patch("/incidents/" + encodeURIComponent(this._id), body).then(function (d) {
        self.toast(done);
        self._show(d);
        self.getOwnerComponent().getEventBus().publish("sw", "changed");
      }).catch(this.error.bind(this));
    },

    onStep: function (e) {
      var d = this.model("i").getData(), step = d.next[e.getSource().data("which")], note = (d.note || "").trim();
      if ((step.action === "reject" || step.action === "mark_fixed") && !note) {
        this.error(new Error(step.action === "reject" ? "Please write in the Note box why these are not the same problem."
          : "Please describe what was fixed."));
        return;
      }
      this._patch({ action: step.action, reason: note || null, team: d.team,
                    notify_customers: step.action === "close" && d.notify,
                    message: step.action === "close" && d.notify ? d.message : null }, "Done: " + step.label);
    },

    _selected: function () {
      return this.byId("incTickets").getSelectedItems().map(function (it) { return it.getBindingContext("i").getProperty("complaint_id"); });
    },

    onExceptions: function () {
      var ids = this._selected();
      if (!ids.length) { this.toast("Tick one or more tickets first"); return; }
      this._patch({ action: "edit", exception_tickets: ids, reason: "kept open as exception" }, ids.length + " ticket(s) will stay open");
    },

    onUnlink: function () {
      var ids = this._selected();
      if (!ids.length) { this.toast("Tick one or more tickets first"); return; }
      this._patch({ action: "edit", remove_tickets: ids }, ids.length + " ticket(s) removed from the incident");
    },

    onAll: function () { this.navTo("incidents"); }
  });
});
