// Walk through the screens with a fake workspace and save a screenshot of each one.
// Fails when the page logs a JavaScript error or a CSP violation.
// Usage: node tests/ui/screens.js <base url> <output folder> <chromium path>
const { chromium } = require("playwright");
const path = require("path");

(async () => {
  const [base, out, exe] = process.argv.slice(2);
  const browser = await chromium.launch({ executablePath: exe });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
  await page.setExtraHTTPHeaders({ "X-Forwarded-Email": "admin@example.com", "X-Forwarded-Access-Token": "good-token" });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });
  const shot = async (name) => { await page.waitForTimeout(400); await page.screenshot({ path: path.join(out, name + ".png"), fullPage: true }); };
  const click = async (text) => { await page.getByRole("button", { name: text, exact: true }).first().click(); };

  await page.goto(base + "/#/setup");
  await page.waitForSelector("h1");
  await shot("01-setup-start");
  await click("Save and continue");                 // storage
  await page.waitForSelector("text=Storage is saved.");
  await click("Save and continue");                 // compute
  await page.waitForSelector("text=Compute is saved.");
  await click("Save and continue");                 // warehouse
  await page.waitForSelector("text=Warehouse and time zone is saved.");
  await shot("02-setup-done");
  // The user panel: colours and text size. Then the collapsed menu.
  await page.click("#me");
  await page.waitForSelector("#pop");
  await page.getByRole("button", { name: "Ocean", exact: true }).click();
  await page.waitForSelector("#pop");
  if (await page.evaluate(() => document.documentElement.dataset.theme) !== "ocean") errors.push("theme did not change");
  await shot("11-user-panel");
  await page.getByRole("button", { name: "Teal", exact: true }).click();
  await page.keyboard.press("Escape");
  await page.click("#pin");
  if (!(await page.evaluate(() => document.getElementById("app").classList.contains("collapsed")))) errors.push("menu did not collapse");
  await page.mouse.move(900, 500);
  await page.waitForTimeout(300);
  const rail = await page.evaluate(() => document.getElementById("menu").getBoundingClientRect().width);
  if (rail > 80) errors.push("collapsed menu stays open after a click: " + rail);
  await shot("12-menu-collapsed");
  await page.hover("#menu");
  await page.click("#pin");

  await page.goto(base + "/#/new");
  await page.waitForSelector("text=Choose the landing folders");
  await page.fill("input[placeholder=hr_payroll]", "agency_x");
  await page.selectOption("select >> nth=0", "agency");
  await page.waitForTimeout(300);
  await page.selectOption("select >> nth=1", "landing");
  await page.waitForTimeout(300);
  await page.selectOption("select >> nth=2", "files");
  await page.waitForSelector(".prow");
  // Tick agency_x, open it, and untick hr_system: the scan then takes finance and ops.
  await page.getByRole("checkbox", { name: "Select agency_x" }).check();
  await page.waitForSelector("text=Scan 1 folder");
  await page.locator(".prow", { hasText: "agency_x/" }).click();
  await page.waitForSelector(".col >> nth=1");
  await page.getByRole("checkbox", { name: "Select hr_system" }).uncheck();
  await page.locator(".prow", { hasText: "ops/" }).click();
  await page.waitForSelector(".col >> nth=2");
  const partial = await page.getByRole("checkbox", { name: "Select agency_x" }).evaluate((n) => n.indeterminate);
  if (!partial) errors.push("agency_x is not shown as partly ticked");
  await page.waitForSelector("text=Scan 2 folders");
  await shot("03-source");
  await page.locator(".top .btn.go").click();
  await page.waitForSelector("text=in your folder", { timeout: 20000 });
  await shot("04-discover");
  await click("Continue to Map");
  await page.waitForSelector("text=Name your tables");
  await shot("05-map");
  // Open the accounts lane and confirm its item.
  if (!(await page.locator(".lane.excluded", { hasText: "hr_system/" }).count())) errors.push("hr_system tables are not left out");
  if (!(await page.getByText(/tables? to confirm/).count())) errors.push("no reason next to Continue to Review");
  await page.locator(".lane", { hasText: "finance/gl/accounts/" }).click();
  await page.waitForSelector("table.mini");
  await shot("06-map-open");
  await page.locator(".lane", { hasText: "ops/stations/" }).click();
  await page.waitForSelector("text=First lines of the file");
  await page.waitForSelector("table.mini");
  await shot("13-map-xml");
  await page.locator(".lane", { hasText: "finance/claims/" }).click();
  await page.waitForSelector("text=Bad rows");
  await page.locator(".lane.open select").filter({ hasText: "Keep in bronze" }).selectOption("drop");
  await page.waitForTimeout(400);
  const lanes = await page.locator(".lane").count();
  for (let i = 0; i < 20; i++) {
    const box = page.locator("label.confirm:not(.ok) input").first();
    if (await box.count() === 0) {
      const lane = page.locator(".lane.check").first();
      if (await lane.count() === 0) break;
      await lane.click();
      await page.waitForTimeout(250);
      continue;
    }
    await box.check();
    await page.waitForTimeout(250);
  }
  if (lanes < 5) errors.push("too few lanes on Map: " + lanes);
  await click("Continue to Review");
  await page.waitForSelector("text=Checks");
  await shot("07-review");
  if (await page.locator("text=Time (").isVisible()) errors.push("time shows without a schedule");
  await click("Load to bronze");
  await page.waitForSelector("text=into bronze");
  await page.waitForSelector("text=The load is complete.", { timeout: 20000 });
  if (!(await page.getByRole("link", { name: "Open the job run" }).count())) errors.push("no link to the job run");
  await shot("08-run");
  await page.goto(base + "/#/monitor/agency_x");
  await page.waitForSelector("text=Run 1");
  await page.locator(".runrow").first().click();
  await page.waitForSelector(".rundetail");
  await shot("09-monitor");
  await page.goto(base + "/#/specs");
  await page.waitForSelector("text=DataflowSpec table");
  await shot("10-specs");
  await browser.close();
  if (errors.length) { console.error(errors.join("\n")); process.exit(1); }
  console.log("Screens OK");
})().catch((e) => { console.error(e); process.exit(1); });
