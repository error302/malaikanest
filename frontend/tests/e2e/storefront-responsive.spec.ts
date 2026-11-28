import { test, expect, type Page } from '@playwright/test';

/**
 * Reusable storefront regression suite for the live Django storefront.
 *
 * Set E2E_BASE_URL to test a local or staging instance. The default is the
 * production origin; these tests only read pages and add items to the test
 * browser's own cart. They never submit checkout or contact a payment provider.
 */
const base = (process.env.E2E_BASE_URL || 'https://malaikanest.com').replace(/\/$/, '');

const routes = [
  '/',
  '/products/',
  '/products/?q=baby',
  '/categories/baby-essentials/',
  '/products/baby-hooded-bear-fleece-romper-onesie/',
  '/products/portable-baby-nest-sleeper-co-sleeping-lounger-pod/',
  '/products/soft-plush-baby-blanket-shawl/',
  '/cart/',
  '/saved/',
  '/checkout/',
  '/track/',
  '/contact/',
  '/delivery-returns/',
  '/account/signin/',
  '/account/signup/',
];

const widths = [320, 360, 768, 1440];

async function auditRoute(page: Page, width: number, route: string) {
    const pageErrors: string[] = [];
    const onPageError = (error: Error) => pageErrors.push(String(error));
    page.on('pageerror', onPageError);

    const response = await page.goto(`${base}${route}`, { waitUntil: 'domcontentloaded' });
    expect(response?.status(), `${route} HTTP status`).toBeLessThan(400);
    await page.waitForTimeout(250);

    const state = await page.evaluate(() => {
      const root = document.documentElement;
      const brokenImages = [...document.images]
        .filter((img) => img.complete && img.naturalWidth === 0 && Boolean(img.currentSrc || img.src))
        .map((img) => (img.currentSrc || img.src).slice(0, 160));
      return { overflow: root.scrollWidth > root.clientWidth + 1, brokenImages };
    });

    expect(state.overflow, `${route} must not overflow horizontally at ${width}px`).toBe(false);
    expect(state.brokenImages, `${route} broken images at ${width}px`).toEqual([]);
    expect(pageErrors, `${route} page errors at ${width}px`).toEqual([]);
    page.off('pageerror', onPageError);
}

for (const width of widths) {
  test(`storefront layout is clean at ${width}px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const context = await browser.newContext({ viewport: { width, height: 900 } });
    const page = await context.newPage();
    try {
      for (const route of routes) {
        await auditRoute(page, width, route);
      }
    } finally {
      await context.close();
    }
  });
}

test('search, add to cart and cart persistence work together', async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 360, height: 800 } });
  const page = await context.newPage();
  try {
    await page.goto(base, { waitUntil: 'domcontentloaded' });

    await page.locator('input[name="q"]').first().fill('romper');
    await page.locator('form[role="search"] button, form button[type="submit"]').first().click();
    await page.waitForLoadState('domcontentloaded');
    expect(page.url()).toContain('/products/');

    await page.goto(`${base}/products/baby-hooded-bear-fleece-romper-onesie/`, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /add to cart/i }).first().click();
    await expect(page.locator('a[href="/cart/"]').first()).toHaveAttribute('aria-label', /Cart, 1 items/);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('a[href="/cart/"]').first()).toHaveAttribute('aria-label', /Cart, 1 items/);

    await page.goto(`${base}/cart/`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('body')).toContainText(/Romper|Onesie/i);
  } finally {
    await context.close();
  }
});

test('related products render side by side with real images', async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 360, height: 800 } });
  const page = await context.newPage();
  try {
    await page.goto(`${base}/products/baby-hooded-bear-fleece-romper-onesie/`, { waitUntil: 'domcontentloaded' });
    const rail = page.locator('.pdp-related-rail');
    await expect(rail).toBeVisible();
    const cards = rail.locator('article');
    expect(await cards.count()).toBeGreaterThan(1);

    const geometry = await rail.evaluate((el) => {
      const rects = [...el.querySelectorAll('article')].map((card) => card.getBoundingClientRect());
      return { lefts: rects.map((r) => Math.round(r.left)), rights: rects.map((r) => Math.round(r.right)) };
    });
    // Two or more cards must share a row rather than stack vertically.
    expect(geometry.lefts.length).toBeGreaterThan(1);
    expect(geometry.lefts[1]).toBeGreaterThan(geometry.lefts[0]);

    const broken = await rail.evaluate((el) =>
      [...el.querySelectorAll('img')].filter((img) => img.complete && img.naturalWidth === 0).length,
    );
    expect(broken).toBe(0);
  } finally {
    await context.close();
  }
});
