sap.ui.define([], function () {
  "use strict";

  /** Turns system codes into plain language for staff and customers. */
  var BILL_ERRORS = {
    normal: "All checks passed",
    overcharge: "Amount is higher than it should be",
    undercharge: "Amount is lower than it should be",
    duplicate_fixed_charge: "Monthly fixed charge added twice",
    incorrect_usage: "Water used doesn't match the meter",
    incorrect_tariff: "Wrong price (tariff) used",
    duplicate_bill: "A second bill for the same month",
    missing_boundary: "Meter reading missing for the billing period",
    unknown_tariff: "No price (tariff) on record for this customer"
  };
  var CHECKS = {
    trusted_tariff: "Customer has a price (tariff) on record",
    duplicate_bill: "Only one bill for this month",
    cycle_boundaries: "Meter readings found for the start and end of the month",
    opening_reading: "Start-of-month reading matches the meter",
    closing_reading: "End-of-month reading matches the meter",
    negative_usage: "Water used is not negative",
    billed_usage: "Water billed equals water used on the meter",
    tariff_rate: "Correct price per kL",
    fixed_charge: "Correct monthly fixed charge",
    amount: "Total amount is correct",
    usage_pattern: "Usage is similar to previous months"
  };
  var USAGE_ALERTS = {
    spike: "Sudden jump in water use",
    sustained_elevated_usage: "Water use stayed high for hours (possible leak)",
    unusual_pattern: "Unusual pattern of water use",
    unusual_bill_usage: "This month's usage is very different from usual"
  };
  var CASE_STATUS = {
    open: { text: "To do", state: "Warning" },
    confirmed: { text: "Confirmed – in progress", state: "Information" },
    inspection_requested: { text: "Waiting for inspection", state: "Information" },
    resolved: { text: "Done – fixed", state: "Success" },
    dismissed: { text: "Done – no problem found", state: "None" }
  };
  var BILL_STATUS = {
    on_hold: { text: "On hold – not sent", state: "Error" },
    released: { text: "Approved – sent to customer", state: "Success" },
    corrected: { text: "Corrected – then sent", state: "Information" }
  };
  var TICKET_STATUS = {
    open: { text: "Open", state: "Warning" },
    closed: { text: "Closed", state: "Success" },
    exception: { text: "Kept open (exception)", state: "Error" },
    spam: { text: "Spam", state: "None" },
    duplicate: { text: "Duplicate", state: "None" },
    irrelevant: { text: "Not relevant", state: "None" }
  };
  var CUSTOMER_TICKET = {
    open: { text: "We're working on it", state: "Warning" },
    exception: { text: "We're working on it", state: "Warning" },
    closed: { text: "Answered / resolved", state: "Success" },
    spam: { text: "Closed", state: "None" },
    duplicate: { text: "Closed – already reported", state: "None" },
    irrelevant: { text: "Closed", state: "None" }
  };
  var CUSTOMER_BILL = {
    issued: { text: "Issued", state: "Success" },
    corrected: { text: "Issued (checked and corrected)", state: "Information" },
    being_checked: { text: "Being checked – not issued yet", state: "Warning" }
  };
  // Incident lifecycle, in the order staff go through it.
  var INCIDENT_STEPS = [
    { key: "candidate", label: "Suggested", state: "Warning" },
    { key: "confirmed", label: "Confirmed", state: "Information" },
    { key: "investigating", label: "Investigating", state: "Information" },
    { key: "fixed", label: "Fixed", state: "Information" },
    { key: "verified", label: "Fix verified", state: "Information" },
    { key: "closed", label: "Closed", state: "Success" }
  ];
  var ACTIONS = {
    validate_bill: "Checked a draft bill",
    submit_complaint: "Received a complaint",
    create_risk_case: "Raised a usage alert",
    suggest_incident: "Suggested an incident (similar complaints)",
    risk_confirm: "Confirmed the problem",
    risk_request_inspection: "Requested a meter inspection",
    risk_correct: "Corrected the bill",
    risk_resolve: "Marked as fixed",
    risk_dismiss: "Dismissed (no problem)",
    incident_confirm: "Confirmed the incident",
    incident_reject: "Rejected the incident",
    incident_start_investigation: "Started investigating",
    incident_mark_fixed: "Marked as fixed",
    incident_verify_fix: "Verified the fix",
    incident_close: "Closed the incident and its tickets",
    incident_edit: "Edited the linked tickets",
    incident_create_manual: "Grouped tickets into an incident",
    complaint_assign: "Assigned the ticket to a team",
    complaint_closed: "Closed the ticket",
    complaint_open: "Reopened the ticket",
    complaint_spam: "Marked as spam",
    complaint_duplicate: "Marked as duplicate",
    complaint_irrelevant: "Marked as not relevant",
    quarantine_reading: "Set aside a conflicting meter reading"
  };
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function num(v, d) {
    return Number(v).toLocaleString("en-IN", { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
  }

  return {
    BILL_ERRORS: BILL_ERRORS,
    INCIDENT_STEPS: INCIDENT_STEPS,
    inr: function (v) { return v === null || v === undefined || v === "" ? "–" : "₹ " + num(v, 2); },
    kl: function (v) { return v === null || v === undefined || v === "" ? "–" : num(v, 1) + " kL"; },
    month: function (m) {
      if (!m) { return ""; }
      var p = String(m).split("-");
      return MONTHS[parseInt(p[1], 10) - 1] + " " + p[0];
    },
    date: function (v) {
      if (!v) { return ""; }
      var d = new Date(String(v).replace(" ", "T"));
      return isNaN(d) ? String(v) : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
    },
    dateTime: function (v) {
      if (!v) { return ""; }
      var d = new Date(String(v).replace(" ", "T"));
      return isNaN(d) ? String(v) : d.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric",
                                                             hour: "2-digit", minute: "2-digit" });
    },
    checks: function (list) {
      return (list || []).map(function (k) { return { passed: k.passed, label: CHECKS[k.name] || k.name, detail: k.detail }; });
    },
    billError: function (e) { return BILL_ERRORS[e] || e || ""; },
    usageAlert: function (a) { return USAGE_ALERTS[a] || a || ""; },
    caseTitle: function (type, alert, bill) {
      if (type === "billing") { return "Bill " + (bill || "") + ": " + (BILL_ERRORS[alert] || alert || "").toLowerCase(); }
      return USAGE_ALERTS[alert] || "Unusual water use";
    },
    caseStatus: function (s) { return CASE_STATUS[s] || { text: s || "", state: "None" }; },
    billStatus: function (s) { return BILL_STATUS[s] || { text: s || "", state: "None" }; },
    ticketStatus: function (s) { return TICKET_STATUS[s] || { text: s || "", state: "None" }; },
    customerTicket: function (s) { return CUSTOMER_TICKET[s] || { text: s || "", state: "None" }; },
    customerBill: function (s) { return CUSTOMER_BILL[s] || { text: s || "", state: "None" }; },
    incidentStep: function (s) {
      if (s === "rejected") { return { label: "Rejected – not one problem", state: "None", index: -1, progress: "" }; }
      for (var i = 0; i < INCIDENT_STEPS.length; i++) {
        if (INCIDENT_STEPS[i].key === s) {
          return Object.assign({ index: i, progress: "Step " + (i + 1) + " of " + INCIDENT_STEPS.length }, INCIDENT_STEPS[i]);
        }
      }
      return { label: s || "", state: "None", index: -1, progress: "" };
    },
    action: function (a) { return ACTIONS[a] || (a || "").replace(/_/g, " "); },
    actor: function (a) {
      if (!a) { return ""; }
      if (a === "system") { return "System (automatic)"; }
      var p = a.split(":");
      return ({ admin: "Administrator", billing: "Billing team", support: "Support team" })[p[0]] ||
        (p[0] === "customer" ? "Customer " + p[1] : a);
    }
  };
});
