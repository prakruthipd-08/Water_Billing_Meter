sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  return BaseController.extend("sw.portal.controller.customer.Home", {
    onInit: function () {
      this.model("ch", {});
      this.onRoute("cHome", this.load);
    },

    load: function () {
      var self = this, cid = this.cid(), L = this.L, asOf = this.session().getProperty("/asOf");
      Promise.all([this.get("/customers/" + cid + "/summary?as_of=" + asOf), this.get("/customers/" + cid + "/bills")])
        .then(function (res) {
          var d = res[0], bills = res[1], est = d.forecast.month_estimate || {};
          var range = function (r, f) { return r ? "likely between " + f(r[0]) + " and " + f(r[1]) : ""; };
          d.latest = bills.filter(function (b) { return b.amount_inr !== null; })[0] || null;
          d.latestAmount = d.latest ? L.inr(d.latest.amount_inr) : "–";
          d.latestText = d.latest ? L.month(d.latest.billing_month) + " · " + d.latest.bill_id : "No bills yet";
          d.perDay = "about " + L.kl(d.current.avg_daily_30d_kl) + " a day (last 30 days)";
          d.usageRange = range(est.usage_interval_kl, L.kl);
          d.billRange = range(est.bill_interval_inr, L.inr);
          d.estimateNote = "How the estimate is made: " + L.kl(est.month_to_date_kl) + " used so far this month + " +
            L.kl(est.predicted_remaining_kl) + " expected in the remaining " + est.remaining_days + " days, at " +
            L.inr((est.tariff || {}).rate_inr_per_kl) + " per kL plus a " + L.inr((est.tariff || {}).fixed_charge_inr) +
            " monthly charge. Made on " + L.date(est.estimate_date) + ". It is a forecast, not a bill.";
          d.alerts = (d.verified_alerts || []).map(function (a) {
            return { title: L.usageAlert(a.alert_type),
              text: a.status === "inspection_requested" ? "We'd like to inspect your meter – our team will contact you."
                : a.status === "resolved" ? "This has been looked into and resolved." : "Please check for leaks or taps left running.",
              when: L.date(a.first_event_at) };
          });
          self.model("ch", d);
          self._draw(d);
        }).catch(this.error.bind(this));
    },

    /** Simple SVG line chart: actual daily use (blue) + dashed forecast (orange). */
    _draw: function (d) {
      var pts = d.trend.filter(function (p) { return p.usage_kl !== null; }).map(function (p) { return { t: new Date(p.date), v: p.usage_kl }; });
      var fpts = d.forecast.next_days.map(function (p) { return { t: new Date(p.date), v: p.predicted_kl }; });
      if (pts.length) { fpts.unshift(pts[pts.length - 1]); }
      var all = pts.concat(fpts);
      if (!all.length) { return; }
      var W = 900, H = 260, Lm = 56, R = 12, T = 24, B = 28;
      var t0 = all[0].t.getTime(), t1 = all[all.length - 1].t.getTime();
      var vmax = Math.max.apply(null, all.map(function (p) { return p.v; })) * 1.1 || 1;
      var x = function (t) { return Lm + (t.getTime() - t0) / (t1 - t0 || 1) * (W - Lm - R); };
      var y = function (v) { return T + (1 - v / vmax) * (H - T - B); };
      var path = function (arr) { return arr.map(function (p, i) { return (i ? "L" : "M") + x(p.t).toFixed(1) + "," + y(p.v).toFixed(1); }).join(""); };
      var svg = ["<svg viewBox='0 0 " + W + " " + H + "' width='100%' role='img' aria-label='Daily water use chart'>"];
      for (var g = 0; g <= 4; g++) {
        var gv = vmax * g / 4, gy = y(gv);
        svg.push("<line x1='" + Lm + "' x2='" + (W - R) + "' y1='" + gy + "' y2='" + gy + "' stroke='#e5e5e5'/>");
        svg.push("<text x='" + (Lm - 6) + "' y='" + (gy + 4) + "' text-anchor='end'>" + gv.toFixed(0) + " kL</text>");
      }
      [0, Math.floor(all.length / 2), all.length - 1].forEach(function (i, k) {
        var p = all[i];
        svg.push("<text x='" + x(p.t) + "' y='" + (H - 8) + "' text-anchor='" + ["start", "middle", "end"][k] + "'>" +
          p.t.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) + "</text>");
      });
      svg.push("<path d='" + path(pts) + "' fill='none' stroke='#0a6ed1' stroke-width='2'/>");
      svg.push("<path d='" + path(fpts) + "' fill='none' stroke='#e9730c' stroke-width='2' stroke-dasharray='6 4'/>");
      svg.push("<text x='" + (Lm + 8) + "' y='14' style='fill:#0a6ed1'>— water used per day</text>");
      svg.push("<text x='" + (Lm + 170) + "' y='14' style='fill:#e9730c'>- - forecast (next 7 days)</text>");
      svg.push("</svg>");
      this.byId("chart").setContent("<div class='swChart'>" + svg.join("") + "</div>");
    },

    onLatest: function () { this.navTo("cBill", { billId: this.model("ch").getProperty("/latest/bill_id") }); },
    onBills: function () { this.navTo("cBills"); },
    onRequests: function () { this.navTo("cRequests"); },
    onReport: function () { this.navTo("cRequests", {}, { new: "problem" }); }
  });
});
