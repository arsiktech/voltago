#!/usr/bin/env node
/* Real browser contract: defer directory evidence without losing usable cards. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { installDeterministicBasemap, openPriceFilters, closeFilters, setFilter } = require('./qa_browser_harness');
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
  tariff_details: {
    source_url: 'https://example.com/source',
    text: 'First hour free, then €0.20/kWh',
    minimum_eur: 2,
    conditions: ['First hour free', 'Customers only'],
  },
  charge_claim: {
    source: 'QA directory',
    url: 'https://example.com/source',
    summary: 'Free charging for the first two hours.',
  },
};

(async () => {
  const browser = await chromium.launch({ headless: true, ...(chromePath ? { executablePath: chromePath } : {}) });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', serviceWorkers: 'block' });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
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

    outcome = 'failed';
    await details.click();
    await card.getByRole('button', { name: 'Retry details' }).waitFor();
    assert.equal(await card.getByText('Full deferred evidence confirmed.').count(), 0, 'failed refresh must not present cached full evidence');
    await card.getByRole('button', { name: 'Retry details' }).press('Escape');
    assert.equal(await details.getAttribute('aria-expanded'), 'false');
    assert(await details.evaluate(el => document.activeElement === el), 'Escape inside evidence restores its opener');
    await card.getByRole('button', { name: 'Retry details' }).waitFor({ state: 'detached' });
    await details.press('Enter');
    await card.getByRole('button', { name: 'Retry details' }).waitFor();
    outcome = 'success';
    await card.getByRole('button', { name: 'Retry details' }).click();
    await card.getByText('Full deferred evidence confirmed.').waitFor();
    await details.click();
    await card.getByText('Full deferred evidence confirmed.').waitFor({ state: 'detached' });

    outcome = 'changed';
    await details.click();
    await card.getByRole('button', { name: 'Refresh chargers' }).waitFor();
    const rotatedCardText = await card.innerText();
    assert(rotatedCardText.includes('Unknown'), '409 snapshot rotation must mask card price to Unknown');
    assert(!rotatedCardText.includes('€0.20'), '409 snapshot rotation must hide cached card price');
    assert(!rotatedCardText.includes('Free charging for the first two hours.'), '409 snapshot rotation must hide charge_claim.summary');
    assert(!rotatedCardText.includes('First hour free'), '409 snapshot rotation must hide free-tier tariff notes');
    assert(!rotatedCardText.includes('Minimum charge €2.00'), '409 snapshot rotation must hide minimum fee notes');
    assert(rotatedCardText.includes('Customers only'), '409 snapshot rotation must preserve non-tariff access conditions');
    assert(rotatedCardText.includes('QA attribution'), '409 snapshot rotation must preserve source attribution');
    outcome = 'success';
    currentSnapshot = nextSnapshot;
    await card.getByRole('button', { name: 'Refresh chargers' }).click();
    await card.getByText('Full deferred evidence confirmed.').waitFor();
    assert((await card.innerText()).includes('€0.20'), 'Fresh snapshot refresh must restore verified price');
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
    assert.deepEqual(errors, []);
    await context.close();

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

    // Live 503 + cached Free/€0.40 0-fetch revisit + 409 Saved-OFF + Saved-only error isolation + recovery invalidation.
    const fCtx = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block' });
    const fPage = await fCtx.newPage();
    const fErrors = [];
    const unexpectedHttp = [];
    const expectedFaults = new WeakSet();
    fPage.on('pageerror', err => fErrors.push(err.message));
    fPage.on('response', res => { if (res.status() >= 400 && !expectedFaults.has(res.request())) unexpectedHttp.push({ s: res.status(), u: res.url() }); });
    await fPage.addInitScript(() => {
      localStorage.setItem('volta-theme', 'light');
      localStorage.setItem('volta.savedChargers.signedIn', '1');
      localStorage.setItem('volta.savedChargers', JSON.stringify([
        { id: 'qa:detail', name: 'Details fixture', city: 'Valencia' },
        { id: 'qa:other-city', name: 'Elsewhere charger', city: 'Bilbao' },
      ]));
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: { getCurrentPosition() {} } });
    });
    await installDeterministicBasemap(fPage);
    const liveFree = { ...station, lead: false, status: 'AVAILABLE', available: 2, total_evse: 2, price_min: 0, current_price_min: 0, is_free: true,
      connector_summary: { available: 2, busy: 0, total: 2, max_power_kw: 22 },
      verification: { live_verified: true, price_verified: true, location_verified: true, level: 'live' },
      decision: { level: 'go', label: 'Go now', reason: 'Free charging (€0.00/kWh).' } };
    const livePaid = { ...liveFree, id: 'qa:paid', name: 'Paid fixture', lat: 39.473, lon: -0.372, price_min: 0.35, current_price_min: 0.35, is_free: false };
    let fSnap = snapshot, failLive = false, rot409 = false, failListing = true, liveReqs = 0, freeReqs = 0;
    await fPage.route('**/api/**', async route => {
      const req = route.request(), u = new URL(req.url());
      if (u.pathname === '/api/geocode') return route.fulfill({ json: { results: [{ name: 'Valencia', label: 'Valencia, Spain', lat: 39.47, lon: -0.377, bbox: { latitude_sw: 39.465, longitude_sw: -0.382, latitude_ne: 39.476, longitude_ne: -0.368 } }] } });
      if (u.pathname === '/api/charger-listing' && failListing) { expectedFaults.add(req); return route.fulfill({ status: 503, json: { error: 'listing' } }); }
      if (u.pathname === '/api/station') {
        if (rot409) { expectedFaults.add(req); return route.fulfill({ status: 409, json: { error: 'snapshot_changed' } }); }
        const base = u.searchParams.get('id') === livePaid.id ? livePaid : liveFree;
        return route.fulfill({ json: { station: { ...base, detail_snapshot: fSnap }, snapshot: fSnap } });
      }
      if (u.pathname === '/api/chargers') {
        if (u.searchParams.get('overview') === 'true') {
          return route.fulfill({ json: { stations: [], leads: [{ ...station, detail_snapshot: fSnap }, { ...station, id: livePaid.id, name: livePaid.name, price_min: 0.35, detail_snapshot: fSnap }], cache: { stale: false, live_supported: false, fresh_live_authority: false }, meta: { coverage: { mode: 'directory', lead_count: 2 } } } });
        }
        liveReqs += 1;
        if (u.searchParams.get('max_price') === '0.00') freeReqs += 1;
        if (failLive) { expectedFaults.add(req); return route.fulfill({ status: 503, json: { error: 'outage' } }); }
        return route.fulfill({ json: { stations: [{ ...liveFree, detail_snapshot: fSnap }, { ...livePaid, detail_snapshot: fSnap }], leads: [], cache: { stale: false, fresh_live_authority: true }, meta: { coverage: { mode: 'standard', live_route_ready: 2 } } } });
      }
      return route.fulfill({ json: {} });
    });
    await fPage.goto(baseUrl, { waitUntil: 'domcontentloaded' });
    await fPage.locator('[data-station="qa:detail"]').waitFor();
    const search = fPage.getByRole('combobox');
    await search.fill('Valencia'); await fPage.getByRole('option').first().waitFor(); await search.press('ArrowDown'); await search.press('Enter');
    await fPage.getByText(/2 Go now options nearby/).waitFor();

    // Saved-only listing 503 stays isolated when toggling Saved OFF.
    const savedBtn = fPage.getByRole('button', { name: 'Saved', exact: true });
    await savedBtn.click(); await fPage.getByText('Elsewhere charger').waitFor(); await fPage.waitForTimeout(300);
    await savedBtn.click(); await fPage.getByText(/2 Go now options nearby/).waitFor();
    failListing = false;

    // Cache Free, €0.40, and cached-200 StationDetails for Paid fixture.
    const qFree = fPage.getByRole('group', { name: 'Filters', exact: true }).getByRole('button', { name: 'Free', exact: true });
    await qFree.click(); await fPage.waitForFunction(() => Number(document.querySelector('h1 span.tabular-nums')?.textContent?.trim()) === 1); await fPage.waitForTimeout(350);
    const d40 = await openPriceFilters(fPage); await d40.slider.focus(); for (let i = 0; i < 40; i += 1) await fPage.keyboard.press('ArrowRight'); await closeFilters(fPage);
    await fPage.waitForFunction(() => Number(document.querySelector('h1 span.tabular-nums')?.textContent?.trim()) === 2); await fPage.waitForTimeout(350);
    const paidCard = fPage.locator('[data-station="qa:paid"]'), detPaid = paidCard.getByRole('button', { name: 'Source details for Paid fixture' });
    await detPaid.click(); await paidCard.getByText('Free charging for the first two hours.').waitFor(); await detPaid.click();
    const dClr = await openPriceFilters(fPage); await dClr.dialog.getByRole('button', { name: 'No limit', exact: true }).click(); await closeFilters(fPage); await fPage.waitForTimeout(350);

    // Trigger live 503: cached Free revisit makes 0 fetches and stays fail-closed across list/route/status banner.
    failLive = true;
    await fPage.getByRole('button', { name: 'Refresh live data', exact: true }).click();
    await fPage.getByText('Live data unavailable', { exact: true }).waitFor();
    await fPage.waitForFunction(() => !document.querySelector('button[aria-label="Refresh live data"] .animate-spin'));
    const beforeCachedFree = liveReqs;
    await qFree.click(); await fPage.waitForTimeout(400);
    assert.equal(liveReqs, beforeCachedFree, 'Cached Free revisit must not issue extra fetch');
    assert.equal(await fPage.locator('[data-station]').count(), 0);
    assert.equal(await fPage.getByRole('link', { name: 'Open closest in Maps' }).count(), 0);
    assert(!(await fPage.locator('section').innerText()).includes('Live · updated'));

    // Clear price cap, verify Open now empty, then Open now OFF shows Unknown + masked cached-200 Details.
    await qFree.click(); await setFilter(fPage, 'Open now', true); assert.equal(await fPage.locator('[data-station]').count(), 0);
    await setFilter(fPage, 'Open now', false); await paidCard.waitFor();
    assert((await paidCard.innerText()).includes('Unknown') && !(await paidCard.innerText()).includes('€0.35'));
    await detPaid.click(); await paidCard.getByText('Cached charging price claim hidden while data is stale.', { exact: false }).waitFor();
    assert(!(await paidCard.innerText()).includes('Free charging for the first two hours.') && (await paidCard.innerText()).includes('Customers only'));
    await detPaid.click();

    // Recover -> invalidates pre-outage cached Free query, then verify 409 inside Saved followed by Saved OFF without refresh.
    failLive = false; fSnap = nextSnapshot;
    await fPage.getByRole('button', { name: 'Try live again', exact: true }).click();
    await fPage.getByText(/2 Go now options nearby/).waitFor();
    const beforePostFree = freeReqs;
    await qFree.click(); await fPage.waitForFunction(() => Number(document.querySelector('h1 span.tabular-nums')?.textContent?.trim()) === 1); await fPage.waitForTimeout(350);
    assert(freeReqs > beforePostFree, 'Recovery must invalidate pre-outage cached Free query');
    await qFree.click();

    await savedBtn.click();
    const savedFree = fPage.locator('[data-station="qa:detail"]');
    await savedFree.waitFor();
    rot409 = true;
    await savedFree.getByRole('button', { name: `Source details for ${station.name}` }).click();
    await savedFree.getByRole('button', { name: 'Refresh chargers' }).waitFor();
    await savedBtn.click(); // Toggle Saved OFF without refreshing!
    await paidCard.waitFor();
    assert((await paidCard.innerText()).includes('Unknown') && !(await paidCard.innerText()).includes('€0.35'));
    await detPaid.click(); await paidCard.getByText('The catalogue has changed. Refresh chargers to load current source details.').waitFor();
    assert.deepEqual(fErrors, []);
    assert.deepEqual(unexpectedHttp, []);
    await fCtx.close();

    console.log(JSON.stringify({ ok: true, deferred: true, loading: true, retry: true, snapshotRefresh: true, offline: true, chunkFailureKeepsCard: true, freshnessFailClosed: true }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
