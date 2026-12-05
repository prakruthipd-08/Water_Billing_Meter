sap.ui.define(["sw/portal/controller/BaseController"], function (BaseController) {
  "use strict";

  var T = {
    home: { title: "Start your day on Home", button: "Go to Home", route: "home",
      why: "Home shows how many things are waiting for you, in the order you should handle them.",
      steps: ["Click “Home – today's work” in the menu on the left.", "Each card shows a number of waiting items.",
              "Click the blue button on a card to open exactly those items."] },
    bills: { title: "Fix a bill that was held", button: "Open bill alerts", route: "alerts", query: { type: "billing" },
      why: "A held bill has NOT been sent to the customer. It waits until you decide.",
      steps: ["Open “Alerts to review” and choose “Wrong bills”.", "Click a row marked “To do”.",
              "Read “1. What the system found” and compare the amounts in “2. The numbers”.",
              "In “3. Your decision” pick “Correct the bill and send it” (the correct amount is filled in for you).",
              "Write a short reason, leave “Tell the customer” ticked, and press the blue Submit button.",
              "Press “Go to the next alert” to continue."] },
    usage: { title: "Check a possible leak", button: "Open usage alerts", route: "alerts", query: { type: "consumption" },
      why: "The meter shows far more water than normal for this customer. Bills are never changed automatically for this.",
      steps: ["Open “Alerts to review” and choose “Unusual water use”.", "Click a row and compare “Water used” with “Normal for that hour”.",
              "Pick “Ask for a meter inspection” if it looks real, or “False alarm – close it” if not.",
              "Press Submit. The customer gets a message only if “Tell the customer” is ticked."] },
    sort: { title: "Sort complaints the system wasn't sure about", button: "Open “Needs sorting”", route: "complaints", query: { view: "triage" },
      why: "Unclear or urgent complaints (e.g. “pipe burst”) wait for a person to pick the team.",
      steps: ["Open “Complaints” and choose “Needs sorting”.", "Click a ticket and read the customer's message.",
              "Under “What do you want to do?” choose “Send to a team” and pick the team.",
              "Write a short reason and press Save. The ticket leaves the “Needs sorting” list."] },
    answer: { title: "Answer a customer's question about a bill", button: "Open bill questions", route: "complaints", query: { view: "bills" },
      why: "Customers can click one of their bills and ask a question about it. Your reply appears in their portal.",
      steps: ["Open the complaints list and choose “Questions about a bill”.", "Click a ticket. You'll see which bill it is about.",
              "Choose “Reply to the customer and close”.", "Type your answer – the customer will read it – and press Save."] },
    incident: { title: "Resolve many complaints about one problem (incident)", button: "Open incidents", route: "incidents",
      why: "When 5 or more customers report the same thing within 24 hours, their tickets are grouped. Fix once, close all.",
      steps: ["Open “Incidents” and click an incident.", "The coloured bar at the top shows where you are (Suggested → … → Closed).",
              "The box under it tells you the one thing to do next, with a single blue button.",
              "Repeat until Step 5, then close the incident: every open ticket closes and every customer is told."] },
    test: { title: "Test a draft bill yourself", button: "Open Bills", route: "bills",
      why: "See how the system judges a bill. Nothing is saved.",
      steps: ["Open “Bills” and press “Test a draft bill” at the top right.", "Press “Load example: a wrong bill” (or type your own).",
              "Press “Check this bill” to see the result and every check that was made."] },
    record: { title: "See what happened", button: "Open the activity log", route: "activity",
      why: "Every decision is recorded with who made it and why.",
      steps: ["“Messages to customers” lists every approved message.", "“Activity log” lists every decision, newest first."] },
    cOverview: { title: "See your water use and this month's estimate", button: "Go to My overview", route: "cHome",
      why: "The estimate is a forecast to help you plan. It is not a bill.",
      steps: ["Click “My overview” in the menu on the left.", "The chart shows the last 60 days (blue) and the next 7 days forecast (orange, dashed).",
              "The “Estimated bill this month” box shows a likely amount and range."] },
    cBills: { title: "See your past bills", button: "Go to My bills", route: "cBills",
      why: "Every issued bill, with how it was calculated.",
      steps: ["Click “My bills”.", "Click any bill to see the meter readings, water used, price and total."] },
    cAsk: { title: "Ask a question about a bill", button: "Go to My bills", route: "cBills",
      why: "Your question goes straight to the Billing team, linked to that bill.",
      steps: ["Open “My bills” and click the bill.", "Press “Ask a question about this bill”.",
              "Choose what your question is about, add details if you like, and press Send.",
              "You'll get a request number. Follow it under “My questions & requests”."] },
    cFollow: { title: "Follow your questions and report other problems", button: "Go to My requests", route: "cRequests",
      why: "See the status of everything you've asked, and our replies.",
      steps: ["Click “My questions & requests”.", "Each request shows its status and, when answered, our reply.",
              "For a problem not about a bill (no water, leak, website), press “Report a problem”."] },
    cMessages: { title: "Read messages from us", button: "Go to Messages", route: "cMessages",
      why: "For example, when we corrected a bill before sending it, or fixed a problem you reported.",
      steps: ["Click “Messages from us”."] }
  };
  var BY_ROLE = {
    admin: ["home", "bills", "usage", "sort", "answer", "incident", "test", "record"],
    billing: ["home", "bills", "answer", "test", "record"],
    support: ["home", "usage", "sort", "incident", "record"],
    customer: ["cOverview", "cBills", "cAsk", "cFollow", "cMessages"]
  };

  return BaseController.extend("sw.portal.controller.Guide", {
    onInit: function () {
      this.model("g", {});
      this.onRoute("guide", this._fill);
      this.onRoute("cGuide", this._fill);
    },
    _fill: function () {
      var role = this.session().getProperty("/role"), name = this.session().getProperty("/displayName");
      this.model("g").setData({
        title: role === "customer" ? "Using your customer portal" : "Step-by-step guide for the " + name,
        intro: role === "customer"
          ? "Everything you can do here, step by step. Press a blue button to go straight to that page."
          : "These are the tasks you will do most often. Press a blue button to go straight to the right page – the steps tell you what to click there.",
        tasks: BY_ROLE[role].map(function (k, i) { return Object.assign({ n: i + 1 }, T[k]); })
      });
    },
    onGo: function (e) {
      var t = e.getSource().getBindingContext("g").getObject();
      this.navTo(t.route, {}, t.query);
    }
  });
});
