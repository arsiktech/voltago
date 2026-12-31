#!/usr/bin/env node
/* Real browser contract: defer directory evidence without losing usable cards. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { filterUnexpectedBrowserEntries, installDeterministicBasemap, isExpectedInjectedHttpError, seedSaved, setMaxPrice, unexpectedBrowserErrors, windowedTariff } = require('./qa_browser_harness');
const baseUrl = (process.argv[2] || 'http://127.0.0.1:8773').replace(/\/$/, '');
const chromePath = process.env.VOLTA_QA_CHROME;
const snapshot = 'a'.repeat(64);
const nextSnapshot = 'b'.repeat(64);
const station = {
  id: 'qa:detail', name: 'Details fixture', lat: 39.47, lon: -0.377,
  lead: true, reliability: 'directory', price_min: 0.2, is_cheap: true,
  verification: { location_verified: true, live_verified: false, level: 'directory' },
  decision: { level: 'check', label: 'Check first', reason: 'Verify at the source before driving.' },
  source_url: 'https://example.com/source',
  primary_source: { name: 'QA directory', url: 'https://example.com/source', kind: 'station_page', quality: 'exact' },
  sources: [{ name: 'QA source', url: 'https://example.com/source', license: 'CC BY 4.0', attribution: 'QA attribution' }],
};

async function clickEnabled(loc) {
  await loc.waitFor({ state: 'visible' });
  const n = await loc.evaluate((el) => el.getAttribute('aria-label') || el.textContent?.trim() || '');
  await loc.page().waitForFunction((k) => [...document.querySelectorAll('button')].some((b) => (b.getAttribute('aria-label') === k || b.textContent?.trim() === k) && !b.disabled && b.isConnected), n);
  await loc.click();
}
const collect = (p, out, pageErrors, sc) => { p.on('console', (m) => out.push({ type: m.type(), scenario: sc(), text: m.text(), url: m.location()?.url || '' })); p.on('pageerror', (e) => pageErrors.push(`[${sc()}] ${e.message}`)); };
async function runReopen503And409CrossRegionSaved(browser, entries, pageErrors) {
  let sc = 'saved-fresh', snap = snapshot, cSt = 200, sSt = 200, dSt = 200;
  const savedReqs = [], ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', serviceWorkers: 'block' });
  const page = await ctx.newPage(); collect(page, entries, pageErrors, () => sc); await installDeterministicBasemap(page);
  const mk = (id, name, city, lat, lon, p, l) => ({ ...station, id, name, city, lat, lon, ...windowedTariff(p, l), connectors: [{ type: 'Type 2', label: 'Type 2', power_kw: 22, count: 2 }], verification: { location_verified: true, price_verified: true, live_verified: false, level: 'official' } });
  const inF = mk('qa:f', 'Val Free', 'Valencia', 39.47, -0.377, 0, 'Free · 08:00–22:00'), inP = mk('qa:p', 'Val Paid', 'Valencia', 39.472, -0.375, 0.34, '€0.34/kWh · 08:00–22:00');
  const outC = mk('qa:o', 'Can Out', 'Las Palmas', 28.12, -15.43, 0.25, '€0.25/kWh · 08:00–20:00'), byId = { 'qa:o': outC, 'qa:p': inP, 'qa:f': inF };
  await seedSaved(page, [outC, inP, inF].map(({ id, name, city }) => ({ id, name, city })));
  const err = (r, status) => r.fulfill({ status, json: { error: status === 409 ? 'snapshot_changed' : 'unavailable' } });
  await page.route('**/api/chargers?**', (r) => cSt !== 200 ? err(r, cSt) : r.fulfill({ json: { stations: [], leads: [inF, inP].map((x) => ({ ...x, detail_snapshot: snap })), cache: { stale: false }, meta: { mode: 'overview' } } }));
  await page.route('**/api/saved-chargers?**', (r) => { savedReqs.push(r.request().url()); return sSt !== 200 ? err(r, sSt) : r.fulfill({ json: { stations: [{ ...outC, detail_snapshot: snap }], leads: [], snapshot: snap } }); });
  await page.route('**/api/station?**', (r) => { const p = new URL(r.request().url()).searchParams; return dSt !== 200 ? err(r, dSt) : r.fulfill({ json: { station: { ...(byId[p.get('id')] || inF), detail_snapshot: p.get('snapshot'), charge_claim: { summary: `Det ${p.get('snapshot').slice(0, 6)}.` } }, snapshot: p.get('snapshot') } }); });

  await page.goto(baseUrl, { waitUntil: 'networkidle' });
  const btn = (n, root = page) => root.getByRole('button', { name: n, exact: true }), card = (id) => page.locator(`[data-station="${id}"]`);
  const waitCard = (id, inc, exc = '') => page.waitForFunction(([i, y, n]) => { const t = document.querySelector(`[data-station="${i}"]`)?.textContent || ''; return t.includes(y) && (!n || !t.includes(n)); }, [id, inc, exc]);
  await page.getByRole('button', { name: 'Your EV' }).click();
  const ev = page.getByRole('dialog', { name: 'Your EV' });
  await clickEnabled(btn('Explore an example', ev)); await clickEnabled(btn('Close your EV', ev));
  await page.locator('.discovery-panel:not([inert])').waitFor(); await btn('Show full charger list').click();
  const savedBtn = btn('Saved', page.locator('.results-heading')), refreshLeads = btn('Refresh known charger leads');
  const freeChip = btn('Free', page.getByRole('group', { name: 'Filters', exact: true }));
  const outCard = card('qa:o'), paidCard = card('qa:p'), freeCard = card('qa:f');
  const paidDet = paidCard.getByRole('button', { name: 'Source details for Val Paid' }), snapTxt = `Det ${snapshot.slice(0, 6)}.`;
  await clickEnabled(savedBtn); await outCard.waitFor(); await paidCard.waitFor();
  assert(savedReqs.length >= 1 && savedReqs.every((h) => { const u = new URL(h); return u.searchParams.get('ids') === 'qa:o' && !u.searchParams.has('lat') && !u.searchParams.has('lon') && !u.searchParams.has('bbox'); }));
  const oT = await outCard.innerText();
  assert(oT.includes('Outside current search area') && oT.includes('€0.25') && await btn('Remove Can Out', outCard).isVisible() && await outCard.locator('[role="button"][tabindex="0"]').count() === 0);
  await clickEnabled(paidDet); await paidCard.getByText(snapTxt).waitFor();
  const opT = await paidCard.innerText(); assert(opT.includes('Current price window: €0.34/kWh · 08:00–22:00') && /Charging cost\s*≈ €/.test(opT));
  await clickEnabled(paidDet); await paidCard.getByText(snapTxt).waitFor({ state: 'detached' });
  sc = 'reopen-503'; cSt = sSt = dSt = 503; await clickEnabled(refreshLeads);
  await waitCard('qa:p', 'Unknown'); assert((await outCard.innerText()).includes('Unknown'));
  await clickEnabled(paidDet); await btn('Retry details', paidCard).waitFor();
  const rT = await paidCard.innerText();
  assert(rT.includes('Price window unconfirmed: €0.34/kWh · 08:00–22:00') && /Charging cost\s*Unknown/.test(rT) && await paidCard.getByText(snapTxt).count() === 0);
  await clickEnabled(paidDet); await btn('Retry details', paidCard).waitFor({ state: 'detached' });

  sc = 'saved-fresh'; cSt = sSt = dSt = 200; await clickEnabled(refreshLeads);
  await waitCard('qa:p', '€0.34', 'Unknown'); await waitCard('qa:o', '€0.25', 'Unknown');
  await clickEnabled(freeChip); await freeCard.waitFor();
  sc = 'saved-409'; dSt = 409; await clickEnabled(freeCard.getByRole('button', { name: 'Source details for Val Free' }));
  await page.getByText('No saved chargers match these filters.', { exact: false }).waitFor();
  await clickEnabled(savedBtn);
  await page.waitForFunction(() => Number(document.querySelector('h1 span.tabular-nums')?.textContent?.trim()) === 0);
  assert.equal(await page.locator('[data-station]').count(), 0);
  await setMaxPrice(page, 0.4); await page.waitForTimeout(350); assert.equal(await page.locator('[data-station]').count(), 0);
  await setMaxPrice(page, null); await paidCard.waitFor();
  const pT = await paidCard.innerText(); assert(pT.includes('Unknown') && !pT.includes('€0.34'));
  sc = 'saved-fresh'; snap = nextSnapshot; dSt = 200; await clickEnabled(btn('Refresh now'));
  await waitCard('qa:p', '€0.34'); await clickEnabled(freeChip); await freeCard.waitFor();
  assert.equal(await page.locator('h1 span.tabular-nums').innerText(), '1');
  await ctx.close();
}

(async () => {
  const browser = await chromium.launch({ headless: true, ...(chromePath ? { executablePath: chromePath } : {}) });
  const entries = [], pageErrors = [];
  try {
    let scenario = 'details-core';
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', serviceWorkers: 'block' });
    const page = await context.newPage();
    collect(page, entries, pageErrors, () => scenario);
    await installDeterministicBasemap(page);
    let currentSnapshot = snapshot;
    let outcome = 'pending';
    let releaseResponse;
    const requests = [];
    await page.route('**/api/chargers?**', route => {
      assert.equal(new URL(route.request().url()).searchParams.get('summary'), 'true');
      return route.fulfill({ json: { stations: [], leads: [{ ...station, detail_snapshot: currentSnapshot }], meta: { mode: 'overview' } } });
    });
    await page.route('**/api/station?**', async route => {
      const params = new URL(route.request().url()).searchParams;
      assert.equal(params.get('id'), station.id);
      requests.push(params.get('snapshot'));
      if (outcome === 'pending') await new Promise(resolve => { releaseResponse = resolve; });
      if (outcome === 'changed') return route.fulfill({ status: 409, json: { error: 'snapshot_changed' } });
      if (outcome === 'failed') return route.fulfill({ status: 503, json: {} });
      return route.fulfill({ json: { station: { ...station, charge_claim: { summary: 'Full deferred evidence confirmed.' } }, snapshot: params.get('snapshot') } });
    });
    await page.goto(baseUrl, { waitUntil: 'networkidle' });
    const card = page.locator('article').filter({ has: page.getByRole('heading', { name: station.name, exact: true }) });
    await card.waitFor();
    assert.equal(requests.length, 0, 'closed cards must not fetch evidence');
    const details = card.getByRole('button', { name: `Source details for ${station.name}` });
    await details.click();
    await card.getByText('Loading source details…').waitFor();
    await page.waitForFunction(() => document.body.textContent.includes('QA attribution'));
    await card.getByRole('link', { name: `Open ${station.name} in Maps` }).waitFor();
    assert.deepEqual(requests, [snapshot]);
    outcome = 'success';
    releaseResponse();
    await card.getByText('Full deferred evidence confirmed.').waitFor();
    await details.click();
    await card.getByText('Full deferred evidence confirmed.').waitFor({ state: 'detached' });

    scenario = 'station-503'; outcome = 'failed';
    await details.click();
    await card.getByRole('button', { name: 'Retry details' }).waitFor();
    assert.equal(await card.getByText('Full deferred evidence confirmed.').count(), 0, 'failed refresh must not present cached full evidence');
    await card.getByRole('button', { name: 'Retry details' }).press('Escape');
    assert.equal(await details.getAttribute('aria-expanded'), 'false');
    assert(await details.evaluate(el => document.activeElement === el), 'Escape inside evidence restores its opener');
    await card.getByRole('button', { name: 'Retry details' }).waitFor({ state: 'detached' });
    await details.press('Enter');
    await card.getByRole('button', { name: 'Retry details' }).waitFor();
    scenario = 'details-core'; outcome = 'success';
    await clickEnabled(card.getByRole('button', { name: 'Retry details' }));
    await card.getByText('Full deferred evidence confirmed.').waitFor();
    await details.click();
    await card.getByText('Full deferred evidence confirmed.').waitFor({ state: 'detached' });

    scenario = 'station-409'; outcome = 'changed';
    await details.click();
    await card.getByRole('button', { name: 'Refresh chargers' }).waitFor();
    scenario = 'details-core'; outcome = 'success';
    currentSnapshot = nextSnapshot;
    await clickEnabled(card.getByRole('button', { name: 'Refresh chargers' }));
    await card.getByText('Full deferred evidence confirmed.').waitFor();
    assert.equal(requests.at(-1), nextSnapshot);
    await details.click();
    await card.getByText('Full deferred evidence confirmed.').waitFor({ state: 'detached' });

    const beforeOffline = requests.length;
    await context.setOffline(true);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await details.click();
    await card.getByText('Full source details are unavailable offline. Saved source links remain below.').waitFor();
    assert.equal(requests.length, beforeOffline);
    await card.getByText('Attribution: QA attribution').waitFor();
    assert.equal(await card.getByText('Full deferred evidence confirmed.').count(), 0);
    await context.close();

    await runReopen503And409CrossRegionSaved(browser, entries, pageErrors);

    const allowedHttpErrors = [
      ['station-503', 503, '/api/station'], ['station-409', 409, '/api/station'], ['reopen-503', 503, '/api/chargers'],
      ['reopen-503', 503, '/api/saved-chargers'], ['reopen-503', 503, '/api/station'], ['saved-409', 409, '/api/station'],
    ].map(([scenario, status, pathname]) => ({ scenario, status, pathname }));
    const v503 = { type: 'error', scenario: 'reopen-503', text: 'Failed to load resource: the server responded with a status of 503 (Service Unavailable)', url: `${baseUrl}/api/vehicles` };
    assert.equal(isExpectedInjectedHttpError(v503, allowedHttpErrors), false);
    assert.equal(filterUnexpectedBrowserEntries([v503], { allowedHttpErrors }).length, 1);
    const swPageErr = 'pageerror: Service Worker registration blocked by Playwright';
    assert.deepEqual(unexpectedBrowserErrors([swPageErr], { allowServiceWorkerRegistrationBlocked: true }), [swPageErr]);
    assert.equal(filterUnexpectedBrowserEntries([{ type: 'pageerror', scenario: 'reopen-503', text: 'Service Worker registration blocked by Playwright', url: '' }], { allowedHttpErrors, allowServiceWorkerRegistrationBlocked: true }).length, 1);
    // Uncaught pageerror exceptions remain strictly unwaived (matching main).
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(filterUnexpectedBrowserEntries(entries, { allowedHttpErrors, allowServiceWorkerRegistrationBlocked: true }), []);

    // A failed optional chunk must not replace the usable card with its outer error boundary.
    const blocked = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: 'block' });
    const blockedPage = await blocked.newPage();
    await installDeterministicBasemap(blockedPage);
    await blockedPage.route('**/api/chargers?**', route => route.fulfill({ json: { stations: [], leads: [station], meta: { mode: 'overview' } } }));
    await blockedPage.route('**/assets/StationDetails-*.js', route => route.abort());
    await blockedPage.goto(baseUrl, { waitUntil: 'networkidle' });
    await blockedPage.getByRole('button', { name: `Source details for ${station.name}` }).click();
    await blockedPage.getByText('Details could not load. Check your connection and reload the page, or use the source link above.').waitFor();
    await blockedPage.getByRole('link', { name: `Open ${station.name} in Maps` }).waitFor();
    await blocked.close();
    console.log(JSON.stringify({ ok: true, deferred: true, loading: true, retry: true, snapshotRefresh: true, offline: true, reopen503FailClosed: true, saved409FailClosed: true, inAreaReuse: true, vehicle503Fatal: true, chunkFailureKeepsCard: true }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
