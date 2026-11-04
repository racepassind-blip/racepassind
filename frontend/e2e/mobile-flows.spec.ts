import { expect, test, type Page } from "@playwright/test";
import { installAuditData, registration, title } from "./mobile-audit.fixtures";

async function fits(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
}

for (const width of [320, 393, 844]) {
  test(`event editor all six steps at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 844 ? 390 : 844 });
    const missing = await installAuditData(page, "organizer");
    await page.goto("/organizer/events/audit/edit");
    for (const next of ["Schedule & rules", "Categories & tickets", "Registration form", "Add-ons", "Payment & review"]) {
      const button = page.getByRole("button", { name: `Next: ${next}`, exact: true });
      await expect(button).toBeVisible();
      await fits(page);
      await button.click();
    }
    await expect(page.getByRole("button", { name: "Save draft", exact: true })).toBeVisible();
    await fits(page);
    expect(missing).toEqual([]);
  });

  test(`guest checkout details and payment at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 844 ? 390 : 844 });
    const missing = await installAuditData(page, "guest");
    await page.route("**/api/v1/telemetry/page-view", route => route.fulfill({ status: 204 }));
    await page.route(/\/api\/v1\/registrations\/(batch|payment-reference)$/, route => route.fulfill({ json: {
      ...registration,
      confirmationToken: "audit-confirmation", registrations: [registration], amountPaise: 50000,
      status: "awaiting_payment", paymentCollectionMethod: "DIRECT_UPI",
      paymentSettings: { method: "UPI", upiId: "sports@example", payeeName: "Mysuru Community Sports Association", instructions: "Pay the exact amount.", qrDataUrl: "/placeholder.svg" },
    } }));
    await page.goto("/event/audit");
    await page.getByRole("button", { name: "Add one Standard entry with event kit", exact: true }).click();
    await page.getByRole("button", { name: width < 1024 ? "Continue" : "Continue to registration", exact: true }).click();
    await expect(page).toHaveURL(/\/checkout\/audit$/);
    await page.getByRole("button", { name: "Continue as guest", exact: true }).click();
    await fits(page);
    if (width < 640) {
      const action = page.locator(".checkout-details-action");
      await page.evaluate(() => window.scrollTo(0, 0));
      await expect(action).toBeInViewport();
      await action.getByRole("button", { name: /View price breakdown/ }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.getByRole("button", { name: "Close", exact: true }).click();
      await expect(page.getByRole("dialog")).not.toBeVisible();
    }
    // Legacy field labels currently have no associated IDs; select their adjacent input.
    await page.locator("div.space-y-2").filter({ has: page.locator("label", { hasText: /^Full name/ }) }).locator("input").fill("Alex Participant");
    await page.locator("input[type=email]").fill("alex.participant@example.com");
    await page.getByRole("checkbox", { name: "I have reviewed the event, organizer and refund details." }).check();
    await page.getByRole("button", { name: "Continue to payment", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Pay by UPI", exact: true })).toBeVisible();
    await fits(page);
    await expect(page.getByRole("button", { name: "Submit reference & continue" })).toBeVisible();
    await page.getByPlaceholder("Enter your UTR / transaction reference").fill("123456789012");
    await page.getByRole("button", { name: "Submit reference & continue" }).click();
    await expect(page).toHaveURL(/\/confirmation$/);
    await expect(page.getByText(registration.registrationReference, { exact: true }).first()).toBeVisible();
    await fits(page);
    expect(missing).toEqual([]);
  });
}

test("signed-in participant can resume an unpaid registration", async ({ page }) => {
  const missing = await installAuditData(page, "participant");
  const resumeResponse = {
    ...registration,
    confirmationToken: "resume-confirmation",
    status: "awaiting_payment",
    paymentStatus: "pending",
    paymentCollectionMethod: "DIRECT_UPI",
    paymentSettings: { method: "UPI", upiId: "sports@example", payeeName: "Mysuru Community Sports Association", instructions: "Pay the exact amount.", qrImageUrl: null, qrDataUrl: "/placeholder.svg", currency: "INR", amountPaise: 50000 },
    registrations: [{ ...registration, confirmationToken: "resume-confirmation", status: "awaiting_payment", paymentStatus: "pending" }],
  };
  await page.route(/\/api\/v1\/registrations\/me$/, route => route.fulfill({ json: [resumeResponse] }));
  await page.route(/\/api\/v1\/registrations\/registration\/resume$/, route => route.fulfill({ json: resumeResponse }));
  await page.route(/\/api\/v1\/registrations\/cashfree\/status$/, route => route.fulfill({ json: { status: "awaiting_payment" } }));
  await page.setViewportSize({ width: 393, height: 844 });
  await page.goto("/dashboard");
  await page.getByRole("button", { name: "Resume booking / check payment", exact: true }).click();
  await expect(page).toHaveURL(/\/checkout\/audit\?.*cashfree_return=1$/);
  await expect(page.getByRole("heading", { name: "Pay by UPI", exact: true })).toBeVisible();
  expect(missing).toEqual([]);
});

test("signed-in participant can download a confirmed ticket PDF", async ({ page }) => {
  const missing = await installAuditData(page, "participant");
  const confirmed = {
    ...registration,
    status: "confirmed",
    paymentStatus: "approved",
    ticket: { version: 1, format: "opaque-qr", qrDataUrl: "/placeholder.svg" },
  };
  await page.route(/\/api\/v1\/registrations\/me$/, route => route.fulfill({ json: [confirmed] }));
  await page.route(/\/api\/v1\/registrations\/registration\/ticket\.pdf$/, route => route.fulfill({
    status: 200,
    contentType: "application/pdf",
    headers: { "Content-Disposition": 'attachment; filename="sportpass-ticket-SP-2026-000123.pdf"' },
    body: "%PDF-1.4 participant-ticket",
  }));
  await page.setViewportSize({ width: 393, height: 844 });
  await page.goto("/dashboard");
  await expect(page.getByRole("button", { name: "Download ticket PDF", exact: true })).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download ticket PDF", exact: true }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("sportpass-ticket-SP-2026-000123.pdf");
  expect(missing).toEqual([]);
});

test("guest can sign in and open upcoming events", async ({ page }) => {
  const missing = await installAuditData(page, "guest");
  await page.route(/\/api\/v1\/auth\/login$/, route => route.fulfill({ json: {
    user: { id: "user", name: "Alex Participant", email: "alex.participant@example.com", role: "participant", mfaEnabled: false, mfaRequired: false },
  } }));
  await page.setViewportSize({ width: 393, height: 844 });
  await page.goto("/login");
  await page.getByLabel("Email address").fill("alex.participant@example.com");
  await page.getByRole("textbox", { name: "Password" }).fill("correct-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await page.route(/\/api\/v1\/auth\/me$/, route => route.fulfill({ json: {
    user: { id: "user", name: "Alex Participant", email: "alex.participant@example.com", role: "participant", mfaEnabled: false, mfaRequired: false },
  } }));
  await page.goto("/dashboard/upcoming");
  await expect(page.getByRole("heading", { name: "Upcoming Events", exact: true })).toBeVisible();
  await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
  expect(missing).toEqual([]);
});
