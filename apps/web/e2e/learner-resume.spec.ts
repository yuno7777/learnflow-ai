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

test("completing a course unlocks a printable certificate that expires on reopening", async ({ page }, testInfo) => {
  test.skip(process.env.E2E_DISPOSABLE !== "1", "Only change progress on an isolated demo database");
  await page.goto("/login");
  await page.getByLabel("Email").fill("ana.silva@acme.example.com");
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD ?? "LearnFlow!2026");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("link", { name: "Resume lesson", exact: true }).click();
  const main = page.getByRole("main");
  const lessons = main.getByRole("checkbox");
  await expect(lessons.first()).toBeChecked();
  const remaining = [];
  for (let i = 0; i < await lessons.count(); i++) {
    if (!(await lessons.nth(i).isChecked())) remaining.push(i);
  }
  expect(remaining.length).toBeGreaterThan(0);
  const course = page.url();
  const certificate = main.getByRole("link", { name: "View certificate" });
  await expect(certificate).toHaveCount(0);
  for (const index of remaining) {
    await lessons.nth(index).click();
    await expect(lessons.nth(index)).toBeChecked();
  }
  await certificate.click();
  await expect(main.getByRole("button", { name: "Print or save PDF" })).toBeVisible();
  const url = page.url();
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 960 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`certificate-${width}-${theme}.png`), fullPage: true, animations: "disabled" });
    }
  }
  await page.pdf({ path: testInfo.outputPath("certificate.pdf"), format: "A4" });
  await page.goto(course);
  for (const index of remaining) {
    await expect(lessons.nth(index)).toBeChecked();
    await lessons.nth(index).click();
    await expect(lessons.nth(index)).not.toBeChecked();
  }
  await page.goto(url);
  await expect(main.getByText("Certificate unavailable")).toBeVisible();
});
