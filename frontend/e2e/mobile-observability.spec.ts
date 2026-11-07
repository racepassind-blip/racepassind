import { expect, test } from '@playwright/test';

for (const width of [393, 1440]) {
  test(`security investigation, refresh and export at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    let edgeRequests = 0;
    const searches: string[] = [];
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      const path = url.pathname.replace('/api/v1', '');
      let body: unknown = {};
      if (path === '/auth/me') body = { user: { id: 'admin', name: 'Admin', email: 'admin@example.test', role: 'admin', mfaEnabled: true }, csrfToken: 'test' };
      else if (path === '/auth/csrf') body = { csrfToken: 'test' };
      else if (path === '/admin/observability') body = { alerts: [], sourceReliable: true, generatedAt: '2026-11-07T10:00:00Z', period: { label: 'Last 24 hours' }, metrics: { uniqueVisitors: 1, pageViews: 1, botRequests: 1, suspiciousEvents: 1, rateLimitedRequests: 0, authFailures: 0 }, daily: [], topThreatPaths: [], recentEvents: [], privacyNote: 'Masked data' };
      else if (path === '/admin/observability/edge') { edgeRequests++; body = { status: 'connected', checkedAt: '2026-11-07T10:00:00Z', message: 'Sampled feed', events: [] }; }
      else if (path === '/admin/observability/health') body = { checkedAt: '2026-11-07T10:00:00Z', deploymentVersion: null, checks: [{ key: 'proxy', label: 'Visitor attribution', status: 'configured_unverified', detail: 'Verify ingress' }] };
      else if (path === '/admin/observability/events') {
        searches.push(url.search);
        body = { events: [{ id: 'one', requestId: 'a0fd187b-e5bb-4980-bc46-9d28764d934c', createdAt: '2026-11-07T10:00:00Z', method: 'GET', path: '/.env', statusCode: 404, signal: 'suspicious_probe', source: 'Source aaaa', responseTimeMs: 3, reason: 'Recorded signal' }], hasMore: url.searchParams.get('offset') === '0', offset: Number(url.searchParams.get('offset')), limit: 50, before: '2026-11-07T11:00:00Z' };
      }
      await route.fulfill({ json: body });
    });
    await page.goto('/admin/observability');
    await expect(page.getByText('configured unverified', { exact: true })).toBeVisible();
    await page.getByLabel('Route or path').fill('.env');
    await page.getByRole('button', { name: 'Search events' }).click();
    await expect.poll(() => searches.some(s => s.includes('path=.env'))).toBe(true);
    await page.getByRole('button', { name: 'Next', exact: true }).click();
    await expect(page.getByText('Page 2', { exact: true })).toBeVisible();
    expect(searches.some(s => s.includes('offset=50') && s.includes('before='))).toBe(true);
    await page.getByRole('button', { name: /Details/ }).click();
    await expect(page.getByRole('dialog')).toContainText('a0fd187b-e5bb-4980-bc46-9d28764d934c');
    await page.getByRole('button', { name: 'Show related source events' }).click();
    await expect.poll(() => searches.some(s => s.includes('source=Source+aaaa'))).toBe(true);
    const downloaded = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Download diagnostic report' }).click();
    const stream = await (await downloaded).createReadStream();
    let contents = ''; for await (const chunk of stream!) contents += chunk.toString();
    const report = JSON.parse(contents);
    expect(report.events[0].requestId).toBe('a0fd187b-e5bb-4980-bc46-9d28764d934c');
    expect(report.events[0]).not.toHaveProperty('path');
    const previous = edgeRequests;
    await page.getByRole('button', { name: 'Refresh', exact: true }).click();
    await expect.poll(() => edgeRequests).toBeGreaterThan(previous);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}

test('unavailable health and history do not look like an all-clear', async ({ page }) => {
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1', '');
    if (path === '/auth/me') return route.fulfill({ json: { user: { id: 'admin', name: 'Admin', email: 'admin@example.test', role: 'admin', mfaEnabled: true }, csrfToken: 'test' } });
    if (path === '/admin/observability') return route.fulfill({ json: { alerts: [], sourceReliable: false, generatedAt: '2026-11-07T10:00:00Z', period: { label: 'Last 24 hours' }, metrics: { uniqueVisitors: 0, pageViews: 0, botRequests: 0, suspiciousEvents: 0, rateLimitedRequests: 0, authFailures: 0 }, daily: [], topThreatPaths: [], recentEvents: [], privacyNote: 'Masked data' } });
    if (path.startsWith('/admin/observability/')) return route.fulfill({ status: 503, json: { detail: 'Unavailable' } });
    return route.fulfill({ json: {} });
  });
  await page.goto('/admin/observability');
  await expect(page.getByText('Security health unavailable. Refresh to retry.')).toBeVisible();
  await expect(page.getByText('Could not load events. Check the request ID and filters, then retry.')).toBeVisible();
  await expect(page.getByText('Edge feed unavailable. Refresh to retry.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Download diagnostic report' })).toHaveCount(0);
});
