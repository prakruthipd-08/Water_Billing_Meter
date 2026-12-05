// End-to-end UI test: drives the SAP UI5 app in headless Chrome through the
// DevTools protocol with real mouse/keyboard input, then checks results via the API.
//   node scripts/ui_smoke_test.mjs [baseUrl]      (server must be running; Chrome installed)
// NOTE: it changes the demo database (corrects one held bill, sorts one complaint,
// files and answers one bill question, and runs one test incident to closure).
// Run `make replay` afterwards for a clean database.
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const BASE = process.argv[2] || "http://127.0.0.1:8000";
const H = (k) => ({ "X-API-Key": k, "Content-Type": "application/json" });
const ADMIN = H("admin-demo-key");
const api = async (path, opts = {}) => (await fetch(BASE + path, { headers: ADMIN, ...opts })).json();
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const chrome = spawn(CHROME,
  ["--headless=new", "--disable-gpu", "--remote-debugging-port=9333", "--window-size=1440,1000",
   `--user-data-dir=${mkdtempSync(join(tmpdir(), "sw-ui-"))}`, "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, id = 0; const pending = new Map(); const errors = []; const results = [];

async function connect() {
  for (let i = 0; i < 40; i++) {
    try {
      const t = await (await fetch("http://127.0.0.1:9333/json")).json();
      const page = t.find((x) => x.type === "page");
      if (page) { ws = new WebSocket(page.webSocketDebuggerUrl); break; }
    } catch {}
    await sleep(250);
  }
  await new Promise((r) => ws.addEventListener("open", r));
  ws.addEventListener("message", (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
    if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error")
      errors.push(d.params.args.map((a) => a.value ?? a.description).join(" "));
    if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description);
  });
}
const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const evaluate = async (expr) => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;
async function clickAt(rect) {
  if (!rect) return false;
  const x = rect.x + rect.w / 2, y = rect.y + rect.h / 2;
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
  await sleep(400);
  return true;
}
const rectOf = (js) => evaluate(`(() => { const e = ${js}; if (!e) return null; e.scrollIntoView({block:'center'}); const r = e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; })()`);
// Visible element whose own text matches exactly (buttons, list items, links).
const visible = (sel, text) => `[...document.querySelectorAll(${JSON.stringify(sel)})].filter(e => e.offsetParent && e.getBoundingClientRect().width).find(e => e.textContent.trim() === ${JSON.stringify(text)})`;
const visibleIncl = (sel, text) => `[...document.querySelectorAll(${JSON.stringify(sel)})].filter(e => e.offsetParent && e.getBoundingClientRect().width).find(e => e.textContent.includes(${JSON.stringify(text)}))`;
const clickButton = async (text) => clickAt(await rectOf(visible(".sapMBtn", text)));
const clickText = async (sel, text) => clickAt(await rectOf(visibleIncl(sel, text)));
const typeInto = async (js, text) => {
  const ok = await evaluate(`(() => { const e = ${js}; if (!e) return false; e.scrollIntoView({block:'center'}); e.focus(); return document.activeElement === e; })()`);
  if (ok) await send("Input.insertText", { text });
  await sleep(200);
  return ok;
};
const waitFor = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await evaluate(expr)) return true; await sleep(300); } return false; };
const bodyHas = (t) => `document.body.innerText.includes(${JSON.stringify(t)})`;
const go = async (hash) => { await send("Page.navigate", { url: `${BASE}/ui/index.html${hash}` }); await sleep(600); };
const shotDir = mkdtempSync(join(tmpdir(), "sw-ui-fail-"));
async function check(name, ok, extra = "") {
  results.push(ok);
  let where = "";
  if (!ok) {   // keep a screenshot of the failing screen
    const shot = await send("Page.captureScreenshot", { format: "png" });
    where = join(shotDir, `fail-${results.length}.png`);
    writeFileSync(where, Buffer.from(shot.result.data, "base64"));
  }
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  – " + extra : ""}${where ? "  (screenshot: " + where + ")" : ""}`);
}

try {
  await connect();
  await send("Runtime.enable");

  // 1. Start page -> sign in as Billing team -> Home
  await go("");
  await check("start page shows roles", await waitFor(bodyHas("Who are you?")));
  await clickButton("Continue as Billing team");
  await check("billing home shows to-do cards", await waitFor(bodyHas("Bills held because they look wrong")));
  await check("billing menu hides incidents", !(await evaluate(bodyHas("Incidents:"))));

  // 2. Fix a held bill via Home -> Review bill alerts -> first "Review"
  await clickButton("Review bill alerts");
  await waitFor(`!!(${visible(".sapMBtn", "Review")})`);
  await clickButton("Review");
  await waitFor(bodyHas("3. Your decision"));
  const caseId = parseInt((await evaluate(`location.hash.split('/').pop()`)) || "0", 10);
  await clickText(".sapMLIB", "Correct the bill and send it");
  await typeInto(`document.querySelector('[id$="reasonInput-inner"]')`, "Recomputed from trusted meter readings (UI test)");
  await clickText(".sapMBtn", "Submit: Correct the bill");
  await check("alert decision saved in UI", await waitFor(bodyHas("Decision made: Bill corrected")));
  const c = await api(`/risks/${caseId}`);
  await check("API: case resolved and bill corrected", c.status === "resolved" && c.bill?.status === "corrected",
        `case ${caseId}, bill ${c.bill_id} → ₹${c.bill?.payload?.draft_amount_inr}`);
  const billCustomer = c.customer_id, billId = c.bill_id;

  // 3. Switch user -> Support team -> sort a complaint that needs a person
  await clickButton("Switch user");
  await waitFor(bodyHas("Who are you?"));
  await clickButton("Continue as Support team");
  await waitFor(bodyHas("Complaints that need sorting"));
  await clickButton("Sort complaints");
  await check("complaints list opened from Home", await waitFor(`location.hash.includes("complaints")`));
  const firstRow = `[...document.querySelectorAll('tr.sapMLIB.sapMListTblRow')].find(e => e.offsetParent && e.getBoundingClientRect().width)`;
  await waitFor(`!!(${firstRow})`);
  const ticket = await evaluate(`(${firstRow}).querySelector('.sapMObjectIdentifierTitle')?.innerText.trim()`);
  await clickAt(await rectOf(firstRow));
  await waitFor(bodyHas("What do you want to do?"));
  await typeInto(`document.querySelector('[id$="ticketReason-inner"]')`, "Supply outage – field crew (UI test)");
  await clickButton("Save");
  await waitFor(`!document.body.innerText.includes("Waiting for a person")`);
  const t = await api(`/complaints/${ticket}`);
  await check("API: complaint sorted to a team", t.needs_manual_triage === 0, `${ticket} → ${t.team}`);
  await clickButton("Close window");

  // 4. Customer: open the corrected bill, ask a question about it
  await go(`#/customer/${billCustomer}/bills`);
  await check("customer bills list", await waitFor(bodyHas(billId)));
  await clickText(".sapMListTblRow", billId);
  await check("bill breakdown shown", await waitFor(bodyHas("How this bill was calculated")));
  await check("corrected-bill note shown", await evaluate(bodyHas("We found and fixed a mistake")));
  await clickButton("Ask a question about this bill");
  await waitFor(bodyHas("1. What is it about?"));
  await typeInto(`document.querySelector('[id$="askDetails-inner"]')`, "Please confirm the corrected amount. (UI test)");
  await clickButton("Send");
  await check("question sent", await waitFor(bodyHas("Your request number is")));
  const qid = (await evaluate(`document.body.innerText.match(/request number is (WEB\\d+)/)?.[1]`)) || "";
  const q = await api(`/complaints/${qid}`);
  await check("API: question linked to the bill and routed", q.bill_id === billId && q.team === "Billing", `${qid} → ${q.team}`);
  await clickButton("Close");

  // 5. Billing team answers it; the customer sees the reply
  await go("");
  await waitFor(bodyHas("Who are you?"));
  await clickButton("Continue as Billing team");
  await waitFor(bodyHas("Customer questions about bills"));
  await clickButton("Answer questions");
  await waitFor(bodyHas(qid));
  await clickText(".sapMListTblRow", qid);
  await waitFor(bodyHas("What do you want to do?"));
  await clickAt(await rectOf(`document.querySelector('[id$="ticketAction"]')`));
  await clickText(".sapMSelectList li", "Reply to the customer and close");
  await typeInto(`document.querySelector('[id$="ticketReason-inner"]')`, "Yes – the corrected amount is right. (UI test)");
  await clickButton("Save");
  await sleep(1000);
  await check("API: question closed with reply", (await api(`/complaints/${qid}`)).status === "closed");
  await clickButton("Close window");
  await go(`#/customer/${billCustomer}/requests`);
  await check("customer sees our reply", await waitFor(bodyHas("Our reply: Yes – the corrected amount is right.")));

  // 6. Incident: 5 similar portal tickets -> candidate incident -> all 5 steps in the UI
  for (let i = 0; i < 5; i++) {
    await api("/complaints", { method: "POST", body: JSON.stringify({
      complaint_id: `UIT${Date.now()}${i}`, customer_id: `C00${i + 1}`,
      complaint_text: ["Download invoice gives an error", "Unable to download my invoice", "The portal will not load my bill",
                       "Download invoice gives an error Please check.", "Unable to download my invoice Thank you."][i],
      created_at_ist: `2025-12-14 1${i}:00:00` }) });
  }
  const inc = (await api("/incidents?status=candidate"))[0];
  await check("incident suggested from 5 similar tickets", !!inc, inc?.incident_id);
  await go("");
  await waitFor(bodyHas("Who are you?"));
  await clickButton("Continue as Support team");
  await waitFor(bodyHas("Incidents: many complaints"));
  await go(`#/staff/incidents/${inc.incident_id}`);
  for (const [label, note] of [["Yes – confirm the incident"], ["Start investigating"],
    ["Mark as fixed", "Invoice service restarted (UI test)"], ["Yes – the fix works"], ["Close the incident and all its tickets"]]) {
    await waitFor(`!!(${visible(".sapMBtn", label)})`);
    if (note) await typeInto(`document.querySelector('[id$="incNote-inner"]')`, note);
    await clickButton(label);
    await sleep(900);
  }
  await check("incident closed in UI", await waitFor(bodyHas("Done. This incident is closed")));
  const done = await api(`/incidents/${inc.incident_id}`);
  await check("API: incident closed, all tickets closed", done.status === "closed" && done.tickets.every((x) => x.status === "closed"),
        `${done.tickets.length} tickets`);

  // 7. Customer overview renders the usage chart
  await go("#/customer/C004");
  await check("customer usage chart", await waitFor(`!!document.querySelector('.swChart svg path')`));

  await check("no browser console errors", !errors.length, errors.join(" | ").slice(0, 300));
  const ok = results.every(Boolean);
  console.log(ok ? "UI SMOKE TEST PASSED" : "UI SMOKE TEST FAILED");
  process.exitCode = ok ? 0 : 1;
} catch (e) {
  console.error(e);
  process.exitCode = 1;
} finally {
  chrome.kill();
  process.exit(process.exitCode ?? 0);
}
