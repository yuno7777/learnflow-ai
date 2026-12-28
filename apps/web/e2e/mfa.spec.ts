import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

test.skip(
  process.env.E2E_DISPOSABLE !== "1" || !process.env.E2E_MFA_PYTHON,
  "Requires a disposable MFA-enabled API and Python with PyOTP",
);
test.use({ screenshot: "off", trace: "off", video: "off" });

test.describe("before hydration", () => {
  test.use({ javaScriptEnabled: false });
  test("credential forms cannot submit through the address bar", async ({ page }) => {
    for (const path of ["/login", "/register"]) {
      await page.goto(path);
      await expect(page.locator("form")).toHaveAttribute("method", "post");
      await expect(page.locator("#password")).toBeDisabled();
      await expect(page.locator("button[type=submit]")).toBeDisabled();
    }
  });
});

test("enroll an authenticator and recover access with single-use codes", async ({ page }, info) => {
  test.setTimeout(120_000);
  const email = `mfa-${randomUUID()}@example.com`;
  const password = randomUUID() + "A1!";
  await page.goto("/register");
  await page.locator("#full_name").fill("MFA Tester");
  await page.locator("#organization_name").fill("Temporary workspace");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(password);
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page).toHaveURL(/\/dashboard$/, { timeout: 30000 });
  await page.getByRole("link", { name: "Account security" }).first().click();
  await page.getByLabel("Current password").fill(password);
  await page.getByRole("button", { name: "Set up authenticator" }).click();
  const key = page.locator("code");
  const qr = page.getByAltText("Authenticator setup QR code");
  await expect(qr).toBeVisible();
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const theme of ["light", "dark"]) {
      const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
      if (await toggle.isVisible()) await toggle.click();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({
        path: info.outputPath(`mfa-${width}-${theme}.png`),
        animations: "disabled", mask: [qr, key], maskColor: "#76829a",
      });
    }
  }
  const otp = execFileSync(process.env.E2E_MFA_PYTHON!, [
    "-c", "import pyotp,sys; print(pyotp.TOTP(sys.stdin.read().strip()).now())",
  ], { input: await key.innerText(), encoding: "utf8" }).trim();
  await page.getByLabel("Six-digit code").fill(otp);
  await page.getByRole("button", { name: "Turn on verification" }).click();
  const list = page.getByRole("list", { name: "Recovery codes" }).getByRole("listitem");
  await expect(list).toHaveCount(8);
  const codes = await list.allTextContents();
  await page.getByRole("button", { name: /I saved my codes/ }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByLabel("Verification code").fill(codes[0]);
  await page.getByRole("button", { name: "Verify", exact: true }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await page.goto("/account/security");
  await page.getByLabel("Current password").fill(password);
  await page.getByLabel("Authenticator or recovery code").fill(codes[1]);
  await page.getByRole("button", { name: "Turn off verification" }).click();
  await expect(page).toHaveURL(/\/login$/);
});
