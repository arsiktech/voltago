#!/usr/bin/env node
/* Real browser contract: defer directory evidence without losing usable cards. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { installDeterministicBasemap } = require('./qa_browser_harness');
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

async function savedAcrossRegions(browser) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true,
    hasTouch: true, reducedMotion: 'reduce', serviceWorkers: 'block' });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const freeIsland = {
    ...station, id: 'qa:cove', name: 'Mica Cove', lat: 39.58, lon: 2.55,
    price_min: 0, current_price_min: 0, is_free: true, is_cheap: true,
    verification: { price_verified: true, location_verified: true },
    connectors: [{ label: 'Type 2', count: 2, power_kw: 22 }],
    parking: { label: 'Paid parking', paid: true, cost_hint: '€2/hour' },
    pricing: [{ price: 0, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: true, is_currently_valid: true }],
    price_window_status: { label: 'Free · 08:00–20:00', current_price_min: 0, is_free: true, is_currently_within_standard: true },
    detail_snapshot: snapshot,
  };
  const rotatedIsland = {
    ...freeIsland,
    price_min: 0.2, current_price_min: 0.2, is_free: false,
    pricing: [{ price: 0.2, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: false, is_currently_valid: true }],
    price_window_status: { label: '€0.20/kWh · 08:00–20:00', current_price_min: 0.2, is_free: false, is_currently_within_standard: true },
    detail_snapshot: nextSnapshot,
  };
  const paidIsland = {
    ...station, id: 'qa:cove', name: 'Mica Cove', lat: 39.58, lon: 2.55,
    price_min: 0.47, current_price_min: 0.47, is_free: false,
    verification: { price_verified: true, location_verified: true },
    parking: { label: 'Paid parking', paid: true, cost_hint: '€2/hour' },
    detail_snapshot: snapshot,
  };
  const requests = [];
  let includeIsland = true;
  let allowLive = false;
  let overviewMode = 'free'; // 'free' | '503' | 'rotated'
  let overview503Count = 0;
  let detailMode = 'ok'; // 'ok' | '409' | 'rotated'
  let savedFail = true;
  await context.addInitScript(() => {
    localStorage.setItem('volta.vehicle.manual.v1', JSON.stringify({
      id: 'manual', make: 'QA', model: 'Test EV', year: 2026,
      batteryPercent: 50, rangeKm: 200, chargingState: 'not_charging', chargePowerKw: null,
      batteryCapacityKwh: 60, usableEnergyKwh: 30, maxAcKw: 11, maxDcKw: 150,
      connectors: ['CCS2', 'Type 2'], source: { provider: 'Manual', mode: 'manual' },
      observedAt: new Date().toISOString(),
    }));
    localStorage.setItem('volta.vehicle.target.v1', '80');
    Object.defineProperty(navigator, 'geolocation', { configurable: true, value: {
      getCurrentPosition(_success, error) { error({ code: 1 }); },
    } });
  });
  await installDeterministicBasemap(page);
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/chargers') {
      if (!allowLive) assert.equal(url.searchParams.get('overview'), 'true');
      if (overviewMode === '503') {
        overview503Count += 1;
        return route.fulfill({ status: 503, json: { error: 'unavailable' } });
      }
      const islandRow = overviewMode === 'rotated' ? rotatedIsland : freeIsland;
      return route.fulfill({ json: { stations: [], leads: includeIsland ? [station, islandRow] : [station] } });
    }
    if (url.pathname === '/api/saved-chargers') {
      requests.push([...url.searchParams]);
      return savedFail ? route.fulfill({ status: 503, json: {} })
        : route.fulfill({ json: { snapshot, stations: [paidIsland], leads: [] } });
    }
    if (url.pathname === '/api/station') {
      assert.equal(url.searchParams.get('id'), freeIsland.id);
      if (detailMode === '409') return route.fulfill({ status: 409, json: { error: 'snapshot_changed' } });
      if (detailMode === 'rotated') {
        assert.equal(url.searchParams.get('snapshot'), nextSnapshot);
        return route.fulfill({ json: { snapshot: nextSnapshot, station: { ...rotatedIsland,
          source_details: { description: 'Updated €0.20/kWh pier tariff.' } } } });
      }
      return route.fulfill({ json: { snapshot, station: { ...paidIsland,
        source_details: { description: 'Entrance beside the pier.' } } } });
    }
    if (url.pathname === '/api/geocode') {
      return route.fulfill({ json: { results: [{
        name: 'Barcelona', label: 'Barcelona, Spain', lat: 41.38, lon: 2.18,
        bbox: { latitude_sw: 41.3, latitude_ne: 41.5, longitude_sw: 2.05, longitude_ne: 2.25 },
      }] } });
    }
    return route.fulfill({ json: { chargers: {} } });
  });
  const button = name => page.getByRole('button', { name, exact: true });
  const card = page.locator('[data-station="qa:cove"]');
  await page.goto(baseUrl);
  await button('Balearic Islands').tap();
  await button('Show full charger list').tap();
  // Select the island card first so we can verify selection clears if a search moves it out of area.
  await card.locator('article [role="button"]').tap();
  await card.locator('article [role="button"][aria-current="true"]').waitFor();
  await card.locator('[data-save-charger]').tap();
  await card.locator('[data-save-charger][aria-pressed=true]').waitFor();
  await button('Show map and chargers').tap();
  await button('Mainland').tap();
  await page.locator('[data-station="qa:detail"]').waitFor();
  assert.equal(await card.count(), 0, 'Mainland finder must still exclude the island');
  await button('Show full charger list').tap();
  await button('Saved').tap();
  await card.getByText('Outside current search area', { exact: true }).waitFor();
  assert.deepEqual(requests, [], 'an available summary needs no extra lookup');
  assert.match(await card.innerText(), /\bFree\b/);
  assert.match(await card.innerText(), /€2\/hour/);
  const maps = card.getByRole('link', { name: 'Open Mica Cove in Maps' });
  assert.equal(new URL(await maps.getAttribute('href')).searchParams.get('query'), '39.58,2.55');
  const details = button('Source details for Mica Cove');
  await details.press('Enter');
  await card.getByText('Entrance beside the pier.').waitFor();
  assert.match(await card.innerText(), /Current price window: Free · 08:00–20:00/);
  assert.match(await card.innerText(), /€0\.00/);
  await details.press('Escape');
  await card.getByText('Entrance beside the pier.').waitFor({ state: 'detached' });

  // Exact P1 regression: snapshot rotates to €0.20/kWh (409) -> Refresh chargers -> both overview attempts 503.
  // Retained overview/catalogue row must fail closed: no Free label, excluded from Free filter,
  // window unconfirmed, and no €0.00 vehicle estimate. Then a healthy refresh recovers €0.20/kWh.
  detailMode = '409';
  overviewMode = '503';
  await details.press('Enter');
  await card.getByRole('button', { name: 'Refresh chargers', exact: true }).waitFor();
  await card.getByRole('button', { name: 'Refresh chargers', exact: true }).tap();
  await button('Retry refresh').waitFor();
  assert(overview503Count >= 2, `expected both overview attempts (initial + retry) to fail with 503, got ${overview503Count}`);
  const staleText = await card.innerText();
  assert.match(staleText, /Charging price\s+Unknown/);
  assert.doesNotMatch(staleText, /Charging price\s+Free/, 'failed refresh must not keep Free displayed');
  assert.match(staleText, /Price window unconfirmed:/, 'failed refresh must not call old window current');
  assert.doesNotMatch(staleText, /Current price window:/);
  assert.match(staleText, /Charging cost\s+Unknown/, 'failed refresh must withhold charging cost estimate');
  assert.doesNotMatch(staleText, /€0\.00/, 'failed refresh must not estimate €0.00');
  const quickFree = page.getByRole('group', { name: 'Filters', exact: true }).getByRole('button', { name: 'Free', exact: true });
  await quickFree.tap();
  await page.getByText('No saved chargers match these filters.').waitFor();
  assert.equal(await card.count(), 0, 'stale retained row must not pass the Free filter');
  await quickFree.tap();
  await card.waitFor();
  overviewMode = 'rotated';
  detailMode = 'rotated';
  await button('Retry refresh').tap();
  await page.waitForFunction(() => document.querySelector('[data-station="qa:cove"]')?.textContent?.includes('€0.20'));
  await details.press('Enter');
  await card.getByText('Updated €0.20/kWh pier tariff.').waitFor();
  const recoveredText = await card.innerText();
  assert.match(recoveredText, /€0\.20/);
  assert.match(recoveredText, /Current price window: €0\.20\/kWh · 08:00–20:00/);
  assert.match(recoveredText, /≈ €4\.00/);
  await details.press('Escape');
  await card.getByText('Updated €0.20/kWh pier tariff.').waitFor({ state: 'detached' });
  await quickFree.tap();
  assert.equal(await card.count(), 0, 'recovered €0.20/kWh row must stay excluded from Free filter');
  await quickFree.tap();
  await card.waitFor();

  // Selection hygiene: selecting an in-area Saved card and then searching a different city clears selectedId.
  detailMode = 'ok';
  overviewMode = 'free';
  allowLive = true;
  await button('Show map and chargers').tap();
  await button('Balearic Islands').tap();
  await button('Show full charger list').tap();
  await card.locator('article [role="button"]').tap();
  await card.locator('article [role="button"][aria-current="true"]').waitFor();
  await page.getByRole('combobox').fill('Barcelona');
  await page.getByRole('option').first().waitFor();
  await page.getByRole('combobox').press('ArrowDown');
  await page.getByRole('combobox').press('Enter');
  await card.getByText('Outside current search area', { exact: true }).waitFor();
  assert.equal(await card.locator('[aria-current="true"]').count(), 0, 'outside-area card must clear selectedId');
  const outsideBorder = await card.locator('article').evaluate(el => el.style.borderColor);
  assert.equal(outsideBorder, '', 'outside-area card must clear selected border highlight');

  // A capped overview can omit the saved ID entirely, including after reload.
  allowLive = false;
  includeIsland = false;
  await page.reload();
  await page.locator('[data-station="qa:detail"]').waitFor();
  assert.deepEqual(requests, []);
  await button('Saved').tap();
  await button('Retry saved chargers').waitFor();
  assert.equal(await card.count(), 0);
  savedFail = false;
  await button('Retry saved chargers').tap();
  await card.getByText('Outside current search area', { exact: true }).waitFor();
  assert.deepEqual(requests, [[['ids', freeIsland.id]], [['ids', freeIsland.id]]]);
  assert.match(await card.innerText(), /€0\.47/);
  assert.match(await card.innerText(), /Not live/);
  await maps.waitFor();
  await details.press('Enter');
  await card.getByText('Entrance beside the pier.').waitFor();
  await details.press('Escape');
  await button('Remove Mica Cove').tap();
  await page.getByText('No saved chargers', { exact: true }).waitFor();
  await context.close();

  // QuotaExceededError first-save recovery: storage failure on first save warns, then clears once storage recovers.
  const quotaContext = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true,
    hasTouch: true, reducedMotion: 'reduce', serviceWorkers: 'block' });
  await quotaContext.addInitScript(() => {
    window.__quotaFail = true;
    const origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (this === window.localStorage && window.__quotaFail && key.startsWith('volta.savedChargers')) {
        throw new DOMException('Quota exceeded', 'QuotaExceededError');
      }
      return origSetItem.call(this, key, value);
    };
    Object.defineProperty(navigator, 'geolocation', { configurable: true, value: {
      getCurrentPosition(_success, error) { error({ code: 1 }); },
    } });
  });
  const quotaPage = await quotaContext.newPage();
  quotaPage.setDefaultTimeout(7500);
  await installDeterministicBasemap(quotaPage);
  const second = { ...station, id: 'qa:second', name: 'Harbor Backup', lat: 39.48, lon: -0.38 };
  await quotaPage.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/chargers') return route.fulfill({ json: { stations: [], leads: [station, second] } });
    return route.fulfill({ json: { chargers: {} } });
  });
  await quotaPage.goto(baseUrl);
  await quotaPage.getByRole('button', { name: 'Show full charger list', exact: true }).tap();
  await quotaPage.locator('[data-station="qa:detail"] [data-save-charger]').tap();
  const storageWarning = quotaPage.getByText('Browser storage is unavailable. Changes to Saved may be lost on reload.', { exact: true });
  await storageWarning.waitFor();
  await quotaPage.locator('[data-station="qa:detail"] [data-save-charger][aria-pressed="true"]').waitFor();
  assert.equal(await quotaPage.evaluate(() => localStorage.getItem('volta.savedChargers.signedIn')), null);
  await quotaPage.evaluate(() => { window.__quotaFail = false; });
  await quotaPage.locator('[data-station="qa:second"] [data-save-charger]').tap();
  await quotaPage.locator('[data-station="qa:second"] [data-save-charger][aria-pressed="true"]').waitFor();
  await storageWarning.waitFor({ state: 'detached' });
  assert.equal(await quotaPage.evaluate(() => localStorage.getItem('volta.savedChargers.signedIn')), '1');
  await quotaPage.reload();
  await quotaPage.locator('[data-station="qa:detail"]').waitFor();
  await quotaPage.getByRole('button', { name: 'Saved', exact: true }).tap();
  await quotaPage.getByRole('heading', { name: /2\s+saved/ }).waitFor();
  await quotaPage.locator('[data-station="qa:second"]').waitFor();
  await quotaPage.locator('[data-station="qa:detail"]').waitFor();
  await quotaContext.close();
}

async function saved409PersistsAcrossCloseAnd503Reopen(browser) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true,
    hasTouch: true, reducedMotion: 'reduce', serviceWorkers: 'block' });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const inAreaFree = {
    ...station, id: 'qa:in-free', name: 'Mainland Free', lat: 40.42, lon: -3.7,
    price_min: 0, current_price_min: 0, is_free: true, is_cheap: true,
    verification: { price_verified: true, location_verified: true },
    connectors: [{ label: 'Type 2', count: 2, power_kw: 22 }],
    pricing: [{ price: 0, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: true, is_currently_valid: true }],
    price_window_status: { label: 'Free · 08:00–20:00', current_price_min: 0, is_free: true, is_currently_within_standard: true },
    detail_snapshot: snapshot,
  };
  const outsideCheap = {
    ...inAreaFree, id: 'qa:out-34', name: 'Palma 34', lat: 39.58, lon: 2.55,
    price_min: 0.34, current_price_min: 0.34, is_free: false,
    pricing: [{ price: 0.34, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: false, is_currently_valid: true }],
    price_window_status: { label: '€0.34/kWh · 08:00–20:00', current_price_min: 0.34, is_free: false, is_currently_within_standard: true },
  };
  const recoveredIn = {
    ...inAreaFree, price_min: 0.25, current_price_min: 0.25, is_free: false,
    pricing: [{ price: 0.25, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: false, is_currently_valid: true }],
    price_window_status: { label: '€0.25/kWh · 08:00–20:00', current_price_min: 0.25, is_free: false, is_currently_within_standard: true },
    detail_snapshot: nextSnapshot,
  };
  const recoveredOut = {
    ...outsideCheap, price_min: 0.29, current_price_min: 0.29,
    pricing: [{ price: 0.29, currency: 'EUR', unit: 'kWh', valid_from: '08:00', valid_until: '20:00', is_free: false, is_currently_valid: true }],
    price_window_status: { label: '€0.29/kWh · 08:00–20:00', current_price_min: 0.29, is_free: false, is_currently_within_standard: true },
    detail_snapshot: nextSnapshot,
  };
  let detailMode = '409'; // '409' | '503' | 'recovered'
  let overviewRecovered = false;
  await context.addInitScript(() => {
    localStorage.setItem('volta.savedChargers.signedIn', '1');
    localStorage.setItem('volta.savedChargers', JSON.stringify([
      { id: 'qa:in-free', name: 'Mainland Free', city: 'Madrid' },
      { id: 'qa:out-34', name: 'Palma 34', city: 'Palma' },
    ]));
    localStorage.setItem('volta.vehicle.manual.v1', JSON.stringify({
      id: 'manual', make: 'QA', model: 'Test EV', year: 2026,
      batteryPercent: 50, rangeKm: 200, chargingState: 'not_charging', chargePowerKw: null,
      batteryCapacityKwh: 60, usableEnergyKwh: 30, maxAcKw: 11, maxDcKw: 150,
      connectors: ['CCS2', 'Type 2'], source: { provider: 'Manual', mode: 'manual' },
      observedAt: new Date().toISOString(),
    }));
    localStorage.setItem('volta.vehicle.target.v1', '80');
    Object.defineProperty(navigator, 'geolocation', { configurable: true, value: {
      getCurrentPosition(_success, error) { error({ code: 1 }); },
    } });
  });
  await installDeterministicBasemap(page);
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/chargers') {
      const leads = overviewRecovered ? [recoveredIn, recoveredOut] : [inAreaFree, outsideCheap];
      return route.fulfill({ json: { stations: [], leads, cache: { stale: false } } });
    }
    if (url.pathname === '/api/station') {
      if (detailMode === '409') return route.fulfill({ status: 409, json: { error: 'snapshot_changed' } });
      if (detailMode === '503') return route.fulfill({ status: 503, json: { error: 'unavailable' } });
      const id = url.searchParams.get('id');
      assert.equal(url.searchParams.get('snapshot'), nextSnapshot);
      const st = id === recoveredIn.id ? recoveredIn : recoveredOut;
      return route.fulfill({ json: { snapshot: nextSnapshot, station: { ...st, source_details: { description: `Fresh ${st.name} details.` } } } });
    }
    return route.fulfill({ json: { chargers: {} } });
  });
  const button = name => page.getByRole('button', { name, exact: true });
  const inCard = page.locator('[data-station="qa:in-free"]');
  const outCard = page.locator('[data-station="qa:out-34"]');
  await page.goto(baseUrl);
  await button('Show full charger list').tap();
  await button('Saved').tap();
  await inCard.waitFor();
  await outCard.getByText('Outside current search area', { exact: true }).waitFor();
  assert.match(await inCard.innerText(), /Charging price\s+Free/);
  assert.match(await outCard.innerText(), /Charging price\s+€0\.34/);

  // Open Details on both -> HTTP 409 immediately invalidates the snapshot on BOTH cards (before clicking Refresh).
  const inDetails = button('Source details for Mainland Free');
  const outDetails = button('Source details for Palma 34');
  await inDetails.tap();
  await inCard.getByRole('button', { name: 'Refresh chargers', exact: true }).waitFor();
  await outDetails.tap();
  await outCard.getByRole('button', { name: 'Refresh chargers', exact: true }).waitFor();
  for (const [card, label] of [[inCard, 'in-area'], [outCard, 'outside-area']]) {
    const txt = await card.innerText();
    assert.match(txt, /Charging price\s+Unknown/, `${label} card must suppress price immediately on 409`);
    assert.doesNotMatch(txt, /Charging price\s+(?:Free|€0\.34)/, `${label} card must not advertise stale price on 409`);
    assert.match(txt, /Price window unconfirmed:/, `${label} must mark window unconfirmed on 409`);
    assert.match(txt, /Charging cost\s+Unknown/, `${label} must withhold EV cost on 409`);
    assert.doesNotMatch(txt, /€0\.00/, `${label} must not estimate €0.00 on 409`);
  }

  // Close BOTH Details disclosures without clicking Refresh.
  await inDetails.tap();
  await inCard.getByRole('button', { name: 'Refresh chargers', exact: true }).waitFor({ state: 'detached' });
  await outDetails.tap();
  await outCard.getByRole('button', { name: 'Refresh chargers', exact: true }).waitFor({ state: 'detached' });

  // Without refreshing, stale cards must NOT pass the Free filter.
  const quickFree = page.getByRole('group', { name: 'Filters', exact: true }).getByRole('button', { name: 'Free', exact: true });
  await quickFree.tap();
  await page.getByText('No saved chargers match these filters.').waitFor();
  assert.equal(await inCard.count(), 0, '409-invalidated in-area card must not pass Free filter');
  assert.equal(await outCard.count(), 0, '409-invalidated outside-area card must not pass Free filter');
  await quickFree.tap();
  await inCard.waitFor();
  await outCard.waitFor();

  // Reopen BOTH Details while /api/station returns HTTP 503 -> must STILL fail closed (no Current price window / €0.00).
  detailMode = '503';
  await inDetails.tap();
  await inCard.getByRole('button', { name: 'Retry details', exact: true }).waitFor();
  await outDetails.tap();
  await outCard.getByRole('button', { name: 'Retry details', exact: true }).waitFor();
  for (const [card, label] of [[inCard, 'in-area'], [outCard, 'outside-area']]) {
    const txt = await card.innerText();
    assert.match(txt, /Charging price\s+Unknown/, `${label} must keep price Unknown on 503 reopen`);
    assert.match(txt, /Price window unconfirmed:/, `${label} must keep window unconfirmed on 503 reopen`);
    assert.doesNotMatch(txt, /Current price window:/, `${label} must not restore Current price window on 503 reopen`);
    assert.match(txt, /Charging cost\s+Unknown/, `${label} must keep EV cost Unknown on 503 reopen`);
    assert.doesNotMatch(txt, /€0\.00/, `${label} must not restore €0.00 on 503 reopen`);
  }

  // Healthy HTTP 200 refresh with rotated snapshot recovers both cards cleanly.
  overviewRecovered = true;
  detailMode = 'recovered';
  await button('Refresh known charger leads').tap();
  await inCard.getByText('Fresh Mainland Free details.').waitFor();
  await outCard.getByText('Fresh Palma 34 details.').waitFor();
  await inCard.getByText('Unknown', { exact: true }).waitFor({ state: 'detached' });
  await outCard.getByText('Unknown', { exact: true }).waitFor({ state: 'detached' });
  assert.match(await inCard.innerText(), /Charging price\s+€0\.25/);
  assert.match(await inCard.innerText(), /Current price window: €0\.25\/kWh · 08:00–20:00/);
  assert.match(await inCard.innerText(), /≈ €5\.00/);
  assert.match(await outCard.innerText(), /Charging price\s+€0\.29/);
  assert.match(await outCard.innerText(), /≈ €5\.80/);
  await context.close();
}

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
    outcome = 'success';
    currentSnapshot = nextSnapshot;
    await card.getByRole('button', { name: 'Refresh chargers' }).click();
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
    await savedAcrossRegions(browser);
    await saved409PersistsAcrossCloseAnd503Reopen(browser);
    console.log(JSON.stringify({ ok: true, deferred: true, loading: true, retry: true, snapshotRefresh: true, offline: true, chunkFailureKeepsCard: true, savedAcrossRegions: true, saved409Persists: true }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
