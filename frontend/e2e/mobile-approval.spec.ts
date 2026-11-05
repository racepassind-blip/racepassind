import { expect, test } from "@playwright/test";
import { installAuditData, publicEvent, registration } from "./mobile-audit.fixtures";

for (const width of [320, 393, 844]) {
  test(`free approval checkout at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await installAuditData(page, "guest");
    const event = { ...publicEvent, approvalRequired: true, tiers: publicEvent.tiers.map(t => ({ ...t, price: 0 })), categories: publicEvent.categories.map(c => ({ ...c, tickets: c.tickets.map(t => ({ ...t, pricePaise: 0 })) })) };
    const pending = { ...registration, event: { ...registration.event, approvalRequired: true }, status: "pending_approval", paymentStatus: "not_required", amountPaise: 0, ticket: null, paymentSettings: null, confirmationToken: "audit-confirmation" };
    await page.route("**/api/v1/events/audit", r => r.fulfill({ json: event }));
    await page.route("**/api/v1/registrations/batch", r => r.fulfill({ json: { ...pending, registrations: [pending] } }));
    await page.route("**/api/v1/registrations/confirmation", r => r.fulfill({ json: pending }));
    await page.goto("/event/audit");
    await expect(page.getByText("Approval required", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Add one Standard entry with event kit", exact: true }).click();
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await page.getByRole("button", { name: "Continue as guest", exact: true }).click();
    await expect(page.getByText("Your registration needs organizer approval", { exact: true })).toBeVisible();
    await page.locator("div.space-y-2").filter({ has: page.locator("label", { hasText: /^Full name/ }) }).locator("input").fill("Approval applicant");
    await page.locator("input[type=email]").fill("applicant@example.com");
    await page.getByRole("button", { name: "Submit for organizer approval", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Awaiting organizer approval" })).toBeVisible();
    await expect(page.getByText(/No payment has been taken/)).toBeVisible();
    await expect(page.getByRole("img", { name: "SportPass event ticket QR" })).toHaveCount(0);
    await expect(page.getByText("Manual UPI payment", { exact: true })).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
