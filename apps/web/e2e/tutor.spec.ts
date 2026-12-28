import { expect, test } from "@playwright/test";

test.skip(process.env.E2E_RUN !== "1", "Requires a seeded demo");

test("tutor streams and restores a private conversation", async ({ page }, testInfo) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(process.env.E2E_LEARNER_EMAIL ?? "ana.silva@acme.example.com");
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD ?? "LearnFlow!2026");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/learn$/);
  await page.goto("/learn/assistant");
  const history = page.getByLabel("Recent conversations");
  const input = page.getByLabel("Question", { exact: true });
  const question = "What is the approval code for a remote work request?";
  await input.fill(question);
  const stream = page.waitForResponse(response =>
    response.url().endsWith("/assistant/ask/stream") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  expect((await stream).headers()["content-type"]).toContain("application/x-ndjson");
  await expect(page.getByText("Where this came from")).toBeVisible();
  await expect(page.getByText(/From remote-work-policy\.md/)).toContainText("RW-2291");
  await expect(history).not.toHaveValue("");
  const id = await history.inputValue();
  await page.reload();
  await history.selectOption(id);
  await expect(page.getByRole("heading", { name: question })).toBeVisible();
  await input.fill("Explain that in one sentence.");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Explain that in one sentence." })).toBeVisible();
  await expect(input).toHaveValue("");
  await expect(history).toHaveValue(id);
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 960 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`tutor-${width}-${theme}.png`), animations: "disabled" });
    }
  }
  await history.selectOption("");
  await expect(page.getByRole("heading", { name: question })).toHaveCount(0);
});

test("practice repeats a mistake after the next question", async ({ page }, testInfo) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("ana.silva@acme.example.com");
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD ?? "LearnFlow!2026");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/learn$/);
  await page.goto("/learn/results");
  await page.getByRole("button", { name: "Start practice" }).first().click();
  const session = page.getByRole("region", { name: "Ungraded practice" }).first();
  const answer = async (name: RegExp) => {
    await session.getByRole("radio", { name }).check();
    await session.getByRole("button", { name: "Check answer" }).click();
  };
  await answer(/^One$/i);
  await expect(session.getByText(/Try this again/)).toBeVisible();
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 960 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      await session.scrollIntoViewIfNeeded();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`practice-${width}-${theme}.png`), animations: "disabled" });
    }
  }
  await session.getByText("Next question").click();
  await answer(/^False$/i);
  await session.getByText("Next question").click();
  await answer(/^Three$/i);
  await expect(session.getByText(/Practice complete/)).toBeVisible();
});
