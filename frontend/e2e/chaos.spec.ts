import { expect, test, type Page } from "@playwright/test";

import { expectFitsWidth, expectNoA11yViolations, signIn } from "./helpers";

/** Collects uncaught page errors, console errors and failed API responses (by path, since
 *  Chrome's own "Failed to load resource" console line does not say which). Tests that break
 *  the network on purpose pass the failures they expect. */
function watchConsole(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    // Chrome's line for any 4xx/5xx; the response listener below names the path, so only
    // resources it cannot see (favicons, workers) are recorded from here.
    if (text.startsWith("Failed to load resource")) {
      const url = message.location().url;
      if (!url.includes("/api/") && !url.includes("/health")) errors.push(`console: ${text} ${url}`);
      return;
    }
    errors.push(`console: ${text}`);
  });
  page.on("response", (response) => {
    if (response.status() >= 400) errors.push(`http ${response.status()} ${new URL(response.url()).pathname}`);
  });
  page.on("requestfailed", (request) => {
    // Requests cancelled by a navigation or an unmounted query are not errors.
    if (request.failure()?.errorText === "net::ERR_ABORTED") return;
    errors.push(`failed ${request.failure()?.errorText ?? "?"} ${new URL(request.url()).pathname}`);
  });
  page.on("dialog", (dialog) => {
    errors.push(`dialog: ${dialog.message()}`);
    void dialog.dismiss();
  });
  return {
    expectClean(allowed: RegExp[] = []) {
      // Signed out, the app asks who is signed in and the answer is 401: that is how the
      // sign-in page learns it is needed, not a failure.
      const expected = [/^http 401 \/api\/v1\/auth\/me$/, ...allowed];
      expect(errors.filter((e) => !expected.some((pattern) => pattern.test(e)))).toEqual([]);
    },
  };
}

async function submitBrief(page: Page, topic: string, question = "Which tools support point-in-time recovery?") {
  await page.getByRole("link", { name: "New brief", exact: true }).first().click();
  await page.getByLabel("Topic").fill(topic);
  await page.getByLabel("Intended audience").fill("Platform team");
  await page.getByLabel("Research question 1").fill(question);
  await page.getByRole("button", { name: "Submit brief" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}$/);
}

test("the run inspector explains a caught figure: fidelity, diff, trace, critic and budgets", async ({ page }) => {
  const console = watchConsole(page);
  await signIn(page, "Alice Analyst");
  await submitBrief(page, "Backup tooling options (demo: unsupported claim) inspector");
  await page.getByRole("button", { name: "Approve plan v1" }).click();
  await expect(page.getByTestId("run-state")).toHaveText("Awaiting report approval");

  await page.getByRole("tab", { name: "Inspector" }).click();
  const inspector = page.getByTestId("run-inspector");
  await expect(inspector.getByTestId("fidelity-v1")).toContainText("Version 1");
  await expect(inspector.getByTestId("fidelity-v2")).toContainText("100/100");
  const v1 = Number((await inspector.getByTestId("fidelity-v1").locator(".badge").innerText()).split("/")[0]);
  expect(v1).toBeLessThan(100);
  await expect(inspector.getByTestId("anchor-summary")).toContainText("every removal was asked for");
  const diff = inspector.getByRole("table", { name: "Changes from version 1 to 2" });
  await expect(diff.locator("tr.diff-changed, tr.diff-removed").first()).toContainText("[planted]");

  await inspector.getByRole("tab", { name: "Execution trace" }).click();
  await expect(inspector.getByText("Time in each state")).toBeVisible();
  await expect(inspector.getByTestId("no-retries")).toBeVisible();

  await inspector.getByRole("tab", { name: "Critic" }).click();
  await expect(inspector.getByText(/The figure\(s\) .*37/)).toBeVisible();
  await expect(inspector.getByText("No findings.")).toBeVisible();

  await inspector.getByRole("tab", { name: "Budgets" }).click();
  await expect(inspector.getByRole("meter", { name: "Automatic review rounds" })).toHaveAttribute("aria-valuenow", "2");
  await expect(inspector.getByText(/2 of 2 rounds · limit reached/)).toBeVisible();
  await inspector.getByRole("tab", { name: "Fidelity" }).click();
  await expectNoA11yViolations(page, "run inspector");

  await page.setViewportSize({ width: 360, height: 800 });
  await inspector.getByRole("tab", { name: "Fidelity" }).click();
  await expectFitsWidth(page, "inspector at 360 px");
  console.expectClean();
});

test("offline: the page says so, actions fail with a message instead of spinning, and it recovers", async ({
  page,
  context,
}) => {
  const console = watchConsole(page);
  await signIn(page, "Alice Analyst");
  await submitBrief(page, "A brief approved after the network returns", "Does the app recover after going offline?");
  await expect(page.getByTestId("run-state")).toHaveText("Awaiting plan approval");

  await context.setOffline(true);
  await expect(page.getByTestId("offline-banner")).toContainText("You are offline");
  await page.getByRole("button", { name: "Approve plan v1" }).click();
  await expect(page.getByText("Could not reach the server.").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve plan v1" })).toBeEnabled(); // not stuck pending

  await context.setOffline(false);
  await expect(page.getByTestId("offline-banner")).toHaveCount(0);
  await page.getByRole("button", { name: "Approve plan v1" }).click();
  await expect(page.getByTestId("run-state")).toHaveText("Awaiting report approval");
  console.expectClean([/^failed net::ERR_INTERNET_DISCONNECTED /]);
});

test("a sleeping or degraded server is explained and the page recovers on its own", async ({ page }) => {
  const console = watchConsole(page);
  await signIn(page, "Alice Analyst");
  await submitBrief(page, "A brief whose inspector meets a gateway error");

  // The platform's proxy answers with an HTML 502 page while the service wakes up.
  await page.route("**/api/v1/runs/*/inspector", (route) =>
    route.fulfill({ status: 502, contentType: "text/html", body: "<html><body>Service waking up</body></html>" }),
  );
  await page.getByRole("tab", { name: "Inspector" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Could not load the inspector" })).toContainText(
    "starting up or temporarily unavailable",
  );
  await page.unroute("**/api/v1/runs/*/inspector");
  await page.getByRole("tab", { name: "Plan" }).click();
  await page.getByRole("tab", { name: "Inspector" }).click();
  await expect(page.getByTestId("run-inspector")).toBeVisible();

  // The database goes away: every page shows why, and the banner clears when it is back.
  await page.route("**/api/v1/status", (route) =>
    route.fulfill({
      json: {
        status: "degraded",
        version: "1.0.0",
        commit: null,
        database: { ok: false, reason: "dns_unresolved", hint: "The database host name does not resolve." },
      },
    }),
  );
  await page.reload();
  await expect(page.getByTestId("degraded-banner")).toContainText("dns_unresolved");
  await page.unroute("**/api/v1/status");
  await expect(page.getByTestId("degraded-banner")).toHaveCount(0, { timeout: 15_000 });
  console.expectClean([/^http 502 \/api\/v1\/runs\/[0-9a-f-]+\/inspector$/]);
});

test("empty and hostile input: inline validation, script text rendered inert, one run per double click", async ({
  page,
}) => {
  const console = watchConsole(page);
  await signIn(page, "Alice Analyst");
  await page.getByRole("link", { name: "New brief", exact: true }).first().click();

  const topic = page.getByLabel("Topic");
  await topic.fill("     ");
  await topic.blur();
  await expect(page.getByText("Enter at least 5 characters (spaces don't count).")).toBeVisible();
  await expect(topic).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("button", { name: "Submit brief" })).toBeDisabled();

  const hostile = `<img src=x onerror=alert(1)> "quoted" ${Date.now()} 数据 🚀`;
  await topic.fill(hostile);
  await page.getByLabel("Intended audience").fill("<script>alert(2)</script>");
  await page.getByLabel("Research question 1").fill("Is markup shown as text?");
  await page.getByRole("button", { name: "Submit brief" }).dblclick();
  await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(hostile);
  await expect(page.locator("img[src='x']")).toHaveCount(0);

  await page.getByRole("link", { name: "← All runs" }).click();
  await expect(page.getByText(hostile, { exact: true })).toHaveCount(1); // the double click made one run
  console.expectClean();
});

test("unknown runs and routes are clean 'not found' pages", async ({ page }) => {
  const console = watchConsole(page);
  await signIn(page, "Alice Analyst");
  await page.goto("/runs/00000000-0000-0000-0000-000000000000");
  await expect(page.getByRole("alert")).toContainText("Could not load this run");
  await expect(page.getByRole("alert")).not.toContainText("Traceback");
  await page.goto("/runs/not-a-uuid");
  await expect(page.getByRole("alert")).toContainText("Could not load this run");
  await page.goto("/definitely/not/a/page");
  await expect(page.getByRole("heading", { name: /not found/i })).toBeVisible();
  console.expectClean([/^http 404 \/api\/v1\/runs\/0{8}-/, /^http 422 \/api\/v1\/runs\/not-a-uuid/]);
});
