import { expect, test } from "@playwright/test";

test.skip(process.env.E2E_RUN !== "1", "Requires the seeded demo stack");

test("learner resumes the unfinished lesson on every screen size", async ({ page }, testInfo) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(process.env.E2E_LEARNER_EMAIL ?? "ana.silva@acme.example.com");
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD ?? "LearnFlow!2026");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/learn$/);

  const main = page.getByRole("main");
  const start = main.getByRole("link", { name: "Resume lesson" });
  await expect(start).toBeVisible();
  await expect(main.getByRole("heading", { name: "Assessments" })).toBeVisible();
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      await expect(page.locator("html")).toHaveClass(theme === "dark" ? /\bdark\b/ : /^(?!.*\bdark\b)/);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ animations: "disabled", path: testInfo.outputPath(`learn-${width}-${theme}.png`), fullPage: true });
    }
  }
  await start.click();
  await expect(page).toHaveURL(/\/learn\/courses\/.+\?lesson=.+/);
  await expect(main.locator('button[aria-expanded="true"]')).toBeVisible();
  await page.reload();
  await expect(main.locator('button[aria-expanded="true"]')).toBeVisible();
});
