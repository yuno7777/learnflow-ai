import { expect, test } from "@playwright/test";

test.skip(process.env.E2E_RUN !== "1" || process.env.E2E_DISPOSABLE !== "1", "Disposable demo only");

test("a scoped key can view totals but cannot read learner records", async ({ page }, info) => {
  test.setTimeout(120_000);
  await page.goto("/login");
  await page.getByLabel("Email").fill(process.env.E2E_EMAIL ?? "admin@learnflow.dev");
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD ?? "LearnFlow!2026");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await page.goto("/dashboard/api-keys");
  const create = page.getByRole("button", { name: "Create key" }).first();
  const access = page.getByLabel("Access", { exact: true });
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 850 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      await create.click();
      await expect(access).toHaveValue("");
      await access.selectOption("read,write");
      await expect(page.getByText(/change and delete/)).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath(`access-${width}-${theme}.png`), animations: "disabled" });
      await page.getByRole("button", { name: "Cancel" }).click();
    }
  }
  await create.click();
  const name = `Overview ${Date.now()}`;
  await page.getByLabel("Name", { exact: true }).fill(name);
  await access.selectOption("analytics:overview");
  const pending = page.waitForResponse(r => r.url().endsWith("/api/v1/api-keys") && r.request().method() === "POST");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  const response = await pending;
  expect(response.status()).toBe(201);
  const { key, scopes } = await response.json();
  await page.getByRole("button", { name: "Done" }).click();
  const headers = { "X-API-Key": key };
  const api = new URL(response.url()).origin + "/api/v1";
  try {
    expect(scopes).toEqual(["analytics:overview"]);
    expect((await page.request.get(api + "/analytics/overview", { headers })).status()).toBe(200);
    expect((await page.request.get(api + "/learners", { headers })).status()).toBe(403);
  } finally {
    page.once("dialog", dialog => dialog.accept());
    const row = page.getByRole("row").filter({ hasText: name });
    await row.getByRole("button", { name: "Revoke" }).click();
    await expect(row.getByRole("button", { name: "Revoke" })).toHaveCount(0);
  }
  expect((await page.request.get(api + "/analytics/overview", { headers })).status()).toBe(401);
});
