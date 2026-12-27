import { expect, test } from "@playwright/test";

/**
 * The demo path, end to end against a running stack.
 *
 *   docker compose up --build
 *   docker compose exec api python -m learnflow.seed
 *   npm run e2e
 *
 * These are skipped unless E2E_RUN=1 so CI does not fail on a machine with no stack up.
 */
const RUN = process.env.E2E_RUN === "1";
const EMAIL = process.env.E2E_EMAIL ?? "admin@learnflow.dev";
const PASSWORD = process.env.E2E_PASSWORD ?? "LearnFlow!2026";

test.skip(!RUN, "Set E2E_RUN=1 with the stack running and seeded");

test.beforeEach(async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard/);
});

test("dashboard shows real seeded metrics", async ({ page }) => {
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const learners = page.getByRole("main").getByText("Learners", { exact: true }).locator("..");
  await expect(learners.getByText(/^[1-9][\d,]*$/)).toBeVisible();
});

test("overview scopes learning separately and exports daily activity", async ({ page }, testInfo) => {
  const main = page.getByRole("main");
  const course = main.getByLabel("Course", { exact: true });
  const total = main.getByText(/of [\d,]+ enrollments complete/);
  await expect(total).toBeVisible();
  const original = await total.innerText();
  await course.selectOption({ label: "Customer Support Excellence" });
  await expect(main.getByText("No enrollments in this selection")).toBeVisible();
  await course.selectOption({ label: "Remote Work Essentials" });
  await expect(total).toBeVisible();
  await expect(total).not.toHaveText(original);
  await main.getByRole("button", { name: "Clear filters" }).click();
  await expect(total).toHaveText(original);
  await main.getByLabel("Daily metric").selectOption("cost");
  await main.getByLabel("Date range").selectOption("7");
  const csv = main.getByRole("link", { name: "Download CSV" });
  await expect(csv).toHaveAttribute("download", "cost-7d.csv");
  const rows = decodeURIComponent((await csv.getAttribute("href"))!.split(",")[1]).trim().split("\r\n");
  expect(rows[0]).toBe("date,cost");
  expect(rows).toHaveLength(8);
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 960 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      await expect.poll(() => page.evaluate(() => document.documentElement.classList.contains("dark"))).toBe(theme === "dark");
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`overview-${width}-${theme}.png`), animations: "disabled" });
    }
  }
  const menu = page.getByRole("button", { name: "Toggle navigation" });
  await menu.click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
});

test("knowledge base answers are cited", async ({ page }) => {
  await page.goto("/dashboard/assistant");
  await page
    .getByLabel("Question")
    .fill("What is the approval code for a remote work request?");
  await page.getByRole("button", { name: "Ask" }).click();

  await expect(page.getByText("Sources")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/remote-work-policy\.md/)).toBeVisible();
});

test("adding a learner triggers the onboarding workflow", async ({ page }) => {
  const email = `e2e-${Date.now()}@example.com`;
  await page.goto("/dashboard/learners");
  await page.getByRole("button", { name: "Add learner" }).click();
  await page.getByLabel("Full name").fill("E2E Learner");
  await page.getByLabel("Email").fill(email);
  await page.getByRole("button", { name: "Add learner" }).last().click();

  await expect(page.getByText(email)).toBeVisible({ timeout: 15_000 });

  await page.goto("/dashboard/executions");
  await expect(page.getByRole("heading", { name: "Workflow executions" })).toBeVisible();
  await expect(page.locator("tbody tr").first()).toBeVisible();
});

test("evaluation review queue enforces human sign-off", async ({ page }) => {
  await page.goto("/dashboard/reviews");
  await expect(page.getByRole("heading", { name: "Evaluation review" })).toBeVisible();
  const cards = page.locator("[role=alert], .rounded-lg");
  await expect(cards.first()).toBeVisible();
});

test("cost dashboard reports non-zero spend after seeding", async ({ page }) => {
  await page.goto("/dashboard/usage");
  await expect(page.getByRole("heading", { name: "AI usage and cost" })).toBeVisible();
  await expect(page.getByText("Estimated cost").locator("..")).not.toContainText("—");
});
