// Run from this directory. No real contact page, mail server or network traffic.
process.env.PRELOOP_DISABLE_TELEMETRY = "true";
const { chromium } = require("playwright");
const fs = require("node:fs");
const { createHash } = require("node:crypto");
const assert = require("node:assert/strict");
const html = fs.readFileSync("contact.html");
const build = createHash("sha256").update(html).digest("hex");
const dir = process.argv[2] || "evidence";
fs.mkdirSync(dir);
const root = "https://fixture.invalid/";
const message = "Synthetic delivery check";

async function journey(browser, width, variant, retry) {
  const name = variant + "-" + width + (retry ? "-retry" : "-direct");
  const context = await browser.newContext({
    viewport: { width, height: 800 },
    serviceWorkers: "block",
  });
  const inbox = [];
  let attempts = 0;
  const url = root + "?" + variant;
  await context.route("**/*", (route) => {
    const req = route.request();
    if (req.url() === url)
      return route.fulfill({ contentType: "text/html", body: html });
    if (req.url() !== root + "inbox" || req.method() !== "POST")
      return route.abort();
    if (++attempts === 1 && retry)
      return route.fulfill({ status: 503, body: "Unavailable" });
    inbox.push(req.postData());
    return route.fulfill({ status: 201, body: "Received" });
  });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  await context.tracing.start({ screenshots: true, snapshots: true });
  const states = [];
  async function capture(state) {
    const file = name + "-" + state + ".png";
    await page.screenshot({ path: dir + "/" + file, fullPage: true });
    const result = await page.evaluate(async () => {
      const { violations, incomplete } = await window.axe.run();
      return {
        violations: violations.map((v) => ({
          id: v.id,
          targets: v.nodes.map((n) => n.target),
        })),
        incomplete: incomplete.map((v) => v.id),
        overflow: document.documentElement.scrollWidth > innerWidth,
      };
    });
    states.push({ state, file, attempts, delivered: inbox.length, ...result });
  }
  try {
    await page.goto(url);
    await page.addScriptTag({ path: require.resolve("axe-core/axe.min.js") });
    const button = page.getByRole("button");
    const text = page.getByRole("textbox");
    await button.click();
    assert.equal(await text.evaluate((el) => el.validity.valueMissing), true);
    await capture("invalid");
    assert.equal(attempts, 0);
    await text.fill(message);
    if (retry) {
      await button.click();
      await page.getByRole("button", { name: "Retry" }).waitFor();
      await capture("failed");
      assert.equal(await text.inputValue(), message);
      assert.equal(attempts, 1);
      assert.equal(inbox.length, 0);
    }
    await button.click();
    await page.waitForFunction(
      () => document.querySelector("textarea").value === "",
    );
    await capture("sent");
    assert.deepEqual(inbox, [message]);
    assert.equal(attempts, retry ? 2 : 1);
    const feedback = await page.getByRole("status").innerText();
    assert.equal(feedback.includes("48 hours"), variant === "clear");
    return {
      variant,
      width,
      retry,
      states,
      delivery: "one matching message",
      feedback,
    };
  } finally {
    await context.tracing.stop({ path: dir + "/" + name + ".zip" });
    await context.close();
  }
}

(async () => {
  const report = {
    build,
    source: "synthetic browser fixture",
    browser: null,
    axe: require("axe-core").version,
    runs: [],
    blocked: [],
    human: [
      "Check actual screen reader announcements",
      "Check user understanding",
    ],
    outsideScope: ["Mail transport", "Native devices", "Released builds"],
  };
  let browser;
  try {
    browser = await chromium.launch();
    report.browser = browser.version();
    for (const width of [390, 1280]) {
      for (const variant of ["silent", "clear"]) {
        for (const retry of [false, true])
          report.runs.push(await journey(browser, width, variant, retry));
      }
    }
  } catch (error) {
    report.blocked.push(String(error));
    process.exitCode = 1;
  } finally {
    fs.writeFileSync(dir + "/report.json", JSON.stringify(report, null, 2));
    await browser?.close();
  }
})();
