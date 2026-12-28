import { expect, test } from "@playwright/test";

test("organization login binds the callback to this tab and consumes it once", async ({ page, baseURL }, info) => {
  const state = "s".repeat(43);
  const verifier = "v".repeat(64);
  const callback = "/auth/callback?code=temporary&state=" + state;
  const url = "https://identity.example.com/authorize?state=" + state;
  const exchanges: unknown[] = [];
  await page.route("**/api/v1/auth/oidc/config", route => route.fulfill({ json: { enabled: true } }));
  await page.route("**/api/v1/auth/oidc/start", route => route.fulfill({ json: { url, state, verifier } }));
  await page.route(url, route => route.fulfill({ status: 302, headers: { location: baseURL + callback } }));
  await page.route("**/api/v1/auth/oidc/callback", route => {
    exchanges.push(route.request().postDataJSON());
    return route.fulfill({ json: { access_token: "fixture", refresh_token: "refresh", organization_id: "org", role: "learner" } });
  });
  await page.route("**/learn", route => route.fulfill({ contentType: "text/html", body: "Portal" }));
  const button = page.getByRole("button", { name: "Continue with single sign-on" });
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await page.goto("/login");
      await expect(button).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath(`login-${width}-${colorScheme}.png`), animations: "disabled" });
    }
  }
  await button.click();
  await expect(page).toHaveURL(/\/learn$/);
  expect(await page.evaluate(() => localStorage.getItem("learnflow.access"))).toBe("fixture");
  await page.goto(callback);
  await expect(page.getByRole("link", { name: "Return to sign in" })).toBeVisible();
  await expect(page).toHaveURL(/\/auth\/callback$/);
  expect(exchanges).toEqual([{ code: "temporary", state, verifier }]);
});

test("managed learners see who controls verification", async ({ page }, info) => {
  await page.route("**/api/v1/auth/me", route => route.fulfill({
    json: { role: "learner", user: { email: "learner@example.com" } },
  }));
  await page.route("**/api/v1/auth/mfa", route => route.fulfill({
    json: { enabled: false, available: false, managed: true },
  }));
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await page.goto("/account/security");
      await expect(page.getByText(/Your organization manages/)).toBeVisible();
      await expect(page.locator("form")).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath(`managed-${width}-${colorScheme}.png`), animations: "disabled" });
    }
  }
});
