sap.ui.define([
  "sw/portal/controller/BaseController",
  "sap/ui/core/Fragment",
  "sap/m/MessageBox"
], function (BaseController, Fragment, MessageBox) {
  "use strict";

  var EVENTS = {
    received: "Received", routed: "Sorted by the system", linked_to_incident: "Linked to an incident",
    unlinked: "Removed from the incident", assigned: "Assigned to a team", marked_exception: "Kept open (exception)",
    closed_with_incident: "Closed together with the incident"
  };

  return BaseController.extend("sw.portal.controller.staff.Complaints", {
    onInit: function () {
      this.model("cl", { rows: [], all: [], view: "triage", team: "", q: "" });
      this.model("t", {});
      this.model("nc", { customers: [], customer_id: "C001", text: "", bill_id: "" });
      this.onRoute("complaints", this._matched);
    },

    _matched: function (e) {
      var q = e.getParameter("arguments")["?query"] || {}, m = this.model("cl"), billing = this.session().getProperty("/role") === "billing";
      m.setProperty("/view", q.view || (billing ? "bills" : "triage"));
      m.setProperty("/team", billing ? "Billing" : "");
      this.load();
    },

    load: function () {
      var self = this;
      return this.get("/complaints?limit=2000").then(function (rows) {
        rows.forEach(function (r) {
          var byStaff = (r.history || []).some(function (h) { return h.event === "assigned"; });
          r.sortText = r.needs_manual_triage ? (r.urgent ? "Urgent – needs a person" : "Needs sorting by a person")
            : byStaff ? "Sorted by staff" : r.urgent ? "Urgent – sorted automatically" : "Sorted automatically";
          r.sortState = r.needs_manual_triage ? (r.urgent ? "Error" : "Warning") : byStaff ? "Information" : "Success";
        });
        self.model("cl").setProperty("/all", rows);
        self._apply();
      }).catch(this.error.bind(this));
    },

    onSearch: function (e) { this.model("cl").setProperty("/q", (e.getParameter("newValue") || "").toLowerCase()); this._apply(); },

    _apply: function () {
      var m = this.model("cl"), v = m.getProperty("/view"), team = m.getProperty("/team"), q = m.getProperty("/q");
      var open = function (r) { return r.status === "open" || r.status === "exception"; };
      m.setProperty("/rows", m.getProperty("/all").filter(function (r) {
        var keep = v === "all" || (v === "open" && open(r)) || (v === "closed" && !open(r)) ||
          (v === "triage" && open(r) && r.needs_manual_triage) || (v === "bills" && open(r) && r.bill_id);
        return keep && (!team || r.team === team) &&
          (!q || (r.text_redacted + " " + r.customer_id + " " + r.complaint_id).toLowerCase().indexOf(q) >= 0);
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

    // ----- ticket detail -----
    onPress: function (e) {
      this._openTicket(e.getParameter("listItem").getBindingContext("cl").getProperty("complaint_id"));
    },

    _openTicket: function (id) {
      var self = this;
      return this.get("/complaints/" + encodeURIComponent(id)).then(function (c) {
        self._fillTicket(c);
        return self._dialog("ComplaintDetail").then(function (d) { if (!d.isOpen()) { d.open(); } });
      }).catch(this.error.bind(this));
    },

    _fillTicket: function (c) {
      var L = this.L, r = c.routing || {}, open = c.status === "open" || c.status === "exception";
      var sure = Math.round((c.confidence || 0) * 100);
      var sortText = c.needs_manual_triage
        ? "Waiting for a person: " + (r.reasons || []).slice(1).join("; ") + ". The system's best guess is " + c.team + " (" + sure + "% sure). Choose “Send to a team” below."
        : "Sent to " + c.team + ". The system was " + sure + "% sure this is a " + c.category + " problem.";
      var actions = open
        ? [{ key: "assign", text: c.needs_manual_triage ? "Send to a team" : "Send to a different team" },
           { key: "closed", text: "Reply to the customer and close" },
           { key: "duplicate", text: "Close as duplicate (already reported)" },
           { key: "spam", text: "Close as spam" },
           { key: "irrelevant", text: "Close as not relevant" }]
        : [{ key: "open", text: "Reopen the ticket" }];
      this.model("t").setData({
        complaint_id: c.complaint_id, customer_id: c.customer_id, received: L.dateTime(c.created_at_ist),
        text_redacted: c.text_redacted, bill_id: c.bill_id, incident_id: c.incident_id, status: c.status,
        needs_manual_triage: !!c.needs_manual_triage, sortText: sortText,
        canAct: this.session().getProperty("/role") !== "customer",
        actions: actions, action: actions[0].key, category: c.category, reason: "",
        history: (c.history || []).map(function (h) {
          var ev = h.event || "", title = EVENTS[ev] || (ev.indexOf("status:") === 0 ? "Status changed to “" + L.ticketStatus(ev.slice(7)).text + "”" : ev);
          var text = [h.team ? "Team: " + h.team : "", h.incident_id ? "Incident " + h.incident_id : "",
                      h.reason ? "“" + h.reason + "”" : "", h.by ? "by " + L.actor(h.by) : ""].filter(Boolean).join(" · ");
          return { title: title, text: text, at: h.at };
        }).reverse()
      });
    },

    onTicketSave: function () {
      var t = this.model("t").getData(), self = this;
      if (!(t.reason || "").trim()) {
        this.error(new Error(t.action === "closed" ? "Please write the reply the customer will see." : "Please give a short reason."));
        return;
      }
      var body = t.action === "assign" ? { category: t.category, reason: t.reason.trim() }
        : { status: t.action, reason: t.reason.trim() };
      var hadIncident = t.incident_id;
      this.patch("/complaints/" + encodeURIComponent(t.complaint_id), body).then(function (c) {
        if (c.incident_id && c.incident_id !== hadIncident) {
          MessageBox.information("Ticket " + c.complaint_id + " was sent to " + c.team + ". Other open " + c.team +
            " tickets describe the same problem, so they were grouped into incident " + c.incident_id +
            ". Open it from the link in this window or from “Incidents”.", { title: "Incident suggested" });
        } else if (t.action === "assign") {
          self.toast("Sent to " + c.team + ". It has left “Needs sorting” – find it under “All open”.");
        } else {
          self.toast("Ticket " + c.complaint_id + " saved");
        }
        self._fillTicket(c);
        self.getOwnerComponent().getEventBus().publish("sw", "changed");
        self.load();
      }).catch(this.error.bind(this));
    },

    onOpenIncident: function () {
      var id = this.model("t").getProperty("/incident_id");
      this.byId("ticketDialog").close();
      this.navTo("incident", { incidentId: id });
    },

    // ----- group tickets into an incident -----
    onGroup: function () {
      var t = this.byId("complaintTable"), self = this;
      var ids = t.getSelectedItems().map(function (it) { return it.getBindingContext("cl").getProperty("complaint_id"); });
      if (ids.length < 2) { this.toast("Tick at least 2 tickets that describe the same problem first"); return; }
      MessageBox.confirm("Group these " + ids.length + " tickets into one incident?\n\n" + ids.join(", ") +
        "\n\nYou can then fix the problem once and close all of them together.", {
        title: "Create incident", emphasizedAction: MessageBox.Action.OK,
        onClose: function (a) {
          if (a !== MessageBox.Action.OK) { return; }
          self.post("/incidents", { complaint_ids: ids, reason: "grouped by staff" }).then(function (inc) {
            t.removeSelections(true);
            self.toast("Incident " + inc.incident_id + " created with " + inc.ticket_count + " tickets");
            self.getOwnerComponent().getEventBus().publish("sw", "changed");
            self.navTo("incident", { incidentId: inc.incident_id });
          }).catch(self.error.bind(self));
        }
      });
    },

    // ----- new complaint -----
    onNew: function () {
      var m = this.model("nc");
      m.setProperty("/result", "");
      m.setProperty("/text", "");
      m.setProperty("/bill_id", "");
      this.get("/customers").then(function (rows) { m.setProperty("/customers", rows); }).catch(function () {});
      this._dialog("NewComplaint").then(function (d) { d.open(); });
    },

    onNewSubmit: function () {
      var n = this.model("nc").getData(), self = this;
      if (!(n.text || "").trim()) { this.error(new Error("Please type what the customer said.")); return; }
      this.post("/complaints", { complaint_id: "TEL" + Date.now().toString().slice(-8), customer_id: n.customer_id,
                                 bill_id: (n.bill_id || "").trim() || null, complaint_text: n.text.trim() })
        .then(function (r) {
          var ro = r.routing, m = self.model("nc");
          m.setProperty("/resultType", ro.needs_manual_triage ? "Warning" : "Success");
          m.setProperty("/result", "Ticket " + r.complaint_id + " created. " +
            (ro.needs_manual_triage ? "It needs a person to choose the team (" + ro.reasons.slice(1).join("; ") + ")."
              : "Sent to " + ro.team + " (" + Math.round(ro.confidence * 100) + "% sure).") +
            (r.incident_id ? " Other customers are reporting the same thing – it was linked to incident " + r.incident_id + "." : ""));
          m.setProperty("/text", "");
          self.getOwnerComponent().getEventBus().publish("sw", "changed");
          self.load();
        }).catch(this.error.bind(this));
    }
  });
});
