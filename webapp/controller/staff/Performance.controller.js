sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";
  var pct = function (v) { return v === undefined || v === null ? "–" : Math.round(v * 100) + "%"; };
  return BaseController.extend("sw.portal.controller.staff.Performance", {
    onInit: function () {
      this.model("perf", { cards: [] });
      this.onRoute("performance", this.load);
    },
    load: function () {
      var self = this;
      this.get("/model-metrics").then(function (m) {
        var b = m.billing || {}, c = (m.consumption_risk || {}).test || {}, cl = (m.complaints || {}).classification_test || {},
            g = (m.complaints || {}).grouping || {}, f = m.forecasting || {}, me = f.month_end_test || {},
            t7 = f.test_7day || {};
        self.model("perf").setProperty("/cards", [
          { icon: "sap-icon://receipt", title: "Catching wrong bills",
            headline: b.held + " of " + b.labelled_errors + " wrong bills stopped",
            lines: [b.false_holds + " correct bills were held by mistake",
                    "The type of error was identified correctly " + pct(b.error_type_accuracy_on_errors) + " of the time"],
            caveat: "All " + (b.drafts || 132) + " draft bills checked." },
          { icon: "sap-icon://line-charts", title: "Spotting leaks and spikes",
            headline: pct(c.event_recall) + " of leak/spike events caught",
            lines: [pct(c.hourly_precision) + " of alerts were real problems",
                    "False alarms per customer per day: " + c.false_alerts_per_customer_day],
            caveat: "Tested on Nov–Dec 2025." },
          { icon: "sap-icon://comment", title: "Sending complaints to the right team",
            headline: pct(cl.routing_accuracy) + " sent to the right team",
            lines: ["Similar complaints grouped correctly: " + pct(g.pairwise_precision) + " precision, " + pct(g.pairwise_recall) + " found"],
            caveat: "The example complaints repeat a few templates, so real-world accuracy will be lower." },
          { icon: "sap-icon://trend-up", title: "Forecasting usage and bills",
            headline: "Month-end estimate off by about " + pct(me.WAPE),
            lines: ["Method used: " + (f.chosen_model === "seasonal_naive" ? "same weekday last week (it beat the ML model)" : f.chosen_model),
                    "7-day forecast error: " + pct((t7.seasonal_naive || {}).WAPE),
                    "The shown range contained the real value " + pct(me.interval_coverage) + " of the time (target 80%)"],
            caveat: "Estimates are always labelled as estimates, never as bills." }
        ]);
      }).catch(this.error.bind(this));
    }
  });
});
