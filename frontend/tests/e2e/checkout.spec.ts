import { test, expect } from '@playwright/test';

/**
 * Safe checkout smoke test for the Django storefront. It verifies that a shopper
 * can reach checkout with an intact cart. It deliberately does NOT submit the
 * order or initiate any payment provider request.
 */
const base = (process.env.E2E_BASE_URL || 'https://malaikanest.com').replace(/\/$/, '');

test('cart reaches checkout and displays a payable total', async ({ browser }) => {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  try {
    await page.goto(`${base}/products/baby-hooded-bear-fleece-romper-onesie/`, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /add to cart/i }).first().click();
    await expect(page.locator('a[href="/cart/"]').first()).toHaveAttribute('aria-label', /Cart, 1 items/);

    await page.goto(`${base}/checkout/`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('body')).toContainText(/checkout|delivery|payment/i);
    await expect(page.locator('body')).toContainText(/KES\s*[\d,]+/);

    // No payment request may be triggered by simply viewing checkout.
    expect(page.url()).not.toMatch(/mpesa|paypal|callback/i);
  } finally {
    await context.close();
  }
});
