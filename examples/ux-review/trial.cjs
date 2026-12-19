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

async function journey(browser, width, variant, scenario) {
  const name = [variant, width, scenario].join("-");
  const lost = scenario.startsWith("lost");
  const protectedRetry = lost && scenario !== "lost-unprotected";
  const edited = scenario.startsWith("lost-edit");
  const editRetry = scenario === "lost-edit-retry";
  const retry = scenario !== "direct";
  const context = await browser.newContext({
    viewport: { width, height: 800 },
    serviceWorkers: "block",
  });
  const inbox = [];
  const requests = [];
  const url = root + "?" + variant;
  await context.route("**/*", (route) => {
    const req = route.request();
    if (req.url() === url)
      return route.fulfill({ contentType: "text/html", body: html });
    if (req.url() !== root + "inbox" || req.method() !== "POST")
      return route.abort();
    const submission = {
      id: req.headers()["submission-id"],
      text: req.postData(),
    };
    requests.push(submission);
    if (
      (requests.length === 1 && scenario === "retry") ||
      (requests.length === 2 && editRetry)
    )
      return route.fulfill({ status: 503, body: "Unavailable" });
    // The protected inbox acknowledges a replay without delivering it again.
    const prior =
      protectedRetry && inbox.find((item) => item.id === submission.id);
    if (prior)
      return route.fulfill({
        status: prior.text === submission.text ? 200 : 409,
      });
    inbox.push(submission);
    if (requests.length === 1 && lost) return route.abort("connectionreset");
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
        focus: document.activeElement.tagName,
        status: document.querySelector("#status").textContent,
        overflow: document.documentElement.scrollWidth > innerWidth,
      };
    });
    states.push({
      state,
      file,
      attempts: requests.length,
      delivered: inbox.length,
      ...result,
    });
  }
  try {
    await page.goto(url);
    await page.addScriptTag({ path: require.resolve("axe-core/axe.min.js") });
    const button = page.getByRole("button");
    const text = page.getByRole("textbox");
    const key = page.keyboard;
    async function tabTo(control, reverse = false) {
      await key.press(reverse ? "Shift+Tab" : "Tab");
      assert.ok(await control.evaluate((el) => el === document.activeElement));
    }
    await tabTo(text);
    await tabTo(button);
    await key.press("Enter");
    assert.equal(
      await text.evaluate(
        (el) => el.validity.valueMissing && el === document.activeElement,
      ),
      true,
    );
    await capture("invalid");
    assert.equal(requests.length, 0);
    await key.type(message);
    await tabTo(button);
    await key.press("Enter");
    const suffix = " (updated)";
    if (retry) {
      await page.getByRole("button", { name: "Retry", exact: true }).waitFor();
      await capture(lost ? "uncertain" : "failed");
      assert.equal(await text.inputValue(), message);
      assert.equal(requests.length, 1);
      assert.equal(inbox.length, lost ? 1 : 0);
      assert.ok(await button.evaluate((el) => el === document.activeElement));
      if (lost)
        assert.match(
          await page.getByRole("status").innerText(),
          /may have arrived/,
        );
      if (edited) {
        await tabTo(text, true);
        await key.press("Control+End");
        await key.type(suffix);
        assert.equal(await button.innerText(), "Send as new message");
        assert.match(
          await page.getByRole("status").innerText(),
          /original may have arrived/,
        );
        await capture("edited");
        assert.equal(requests.length, 1);
        await tabTo(button);
      }
      await key.press("Enter");
    }
    if (editRetry) {
      await page.getByRole("button", { name: "Retry", exact: true }).waitFor();
      await capture("edit-failed");
      assert.equal(requests.length, 2);
      assert.equal(inbox.length, 1);
      assert.equal(await text.inputValue(), message + suffix);
      assert.match(
        await page.getByRole("status").innerText(),
        /original may have arrived/,
      );
      assert.ok(await button.evaluate((el) => el === document.activeElement));
      await key.press("Enter");
    }
    await page.waitForFunction(
      () => document.querySelector("textarea").value === "",
    );
    await capture("sent");
    assert.equal(requests.length, editRetry ? 3 : retry ? 2 : 1);
    if (editRetry) assert.deepEqual(requests[2], requests[1]);
    assert.ok(requests.every((item) => item.id));
    assert.equal(requests[0].text, message);
    assert.equal(requests.at(-1).text, edited ? message + suffix : message);
    if (retry) assert.equal(requests[0].id !== requests[1].id, edited);
    const expected = [message];
    if (edited) expected.push(message + suffix);
    if (scenario === "lost-unprotected") expected.push(message);
    assert.deepEqual(
      inbox.map((item) => item.text),
      expected,
    );
    const feedback = await page.getByRole("status").innerText();
    assert.equal(feedback.includes("48 hours"), variant === "clear");
    return {
      variant,
      width,
      scenario,
      retry,
      states,
      requests,
      inbox,
      delivery: edited
        ? "two distinct messages"
        : inbox.length === 2
          ? "duplicate delivery"
          : "one matching message",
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
    playwright: require("playwright/package.json").version,
    input: "keyboard",
    axe: require("axe-core").version,
    runs: [],
    blocked: [],
    human: [
      "Independent screenshot review",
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
        const scenarios = ["direct", "retry"];
        if (variant === "clear")
          scenarios.push(
            "lost-unprotected",
            "lost-protected",
            "lost-edit",
            "lost-edit-retry",
          );
        for (const scenario of scenarios)
          report.runs.push(await journey(browser, width, variant, scenario));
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
