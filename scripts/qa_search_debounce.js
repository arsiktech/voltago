#!/usr/bin/env node
/* Exercise real search input timing and selection without contacting a geocoder. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { installDeterministicBasemap } = require('./qa_browser_harness');

const baseUrl = (process.argv[2] || 'http://127.0.0.1:8773').replace(/\/$/, '');
const chromePath = process.env.VOLTA_QA_CHROME;

(async () => {
  const browser = await chromium.launch({ headless: true, ...(chromePath ? { executablePath: chromePath } : {}) });
  try {
    const context = await browser.newContext({
      viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', serviceWorkers: 'block',
    });
    const page = await context.newPage();
    const searches = [];
    const chargerRequests = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await installDeterministicBasemap(page);
    await page.route('**/api/chargers?**', route => {
      chargerRequests.push(route.request().url());
      return route.fulfill({ json: { stations: [], leads: [], meta: { mode: 'overview' } } });
    });
    await page.route('**/api/geocode?**', route => {
      const query = new URL(route.request().url()).searchParams.get('q');
      searches.push(query);
      if (query === 'Luma') {
        return route.fulfill({ json: { results: Array.from({ length: 8 }, (_, i) =>
          ({ name: `Luma ${i}`, label: `District ${i}`, lat: 40 + i / 100, lon: -3 })) } });
      }
      return route.fulfill({ json: { results: [{ name: query, label: `${query}, Spain`, lat: 39.47, lon: -0.377 }] } });
    });
    await page.goto(baseUrl, { waitUntil: 'networkidle' });
    // Input actions must not race the CI runner's load or animation scheduling.
    await page.clock.install();
    const pauseClock = async () => page.clock.pauseAt(new Date(await page.evaluate(() => Date.now()) + 100));
    await pauseClock();
    const input = page.getByRole('combobox', { name: 'Enter home address or city' });
    await input.pressSequentially('Valencia');
    await page.clock.runFor(249);
    assert.deepEqual(searches, [], 'typing must not send partial city names');
    await page.clock.runFor(1);
    // Let query notifications and entrance animations complete after the boundary.
    await page.clock.resume();
    await page.getByRole('option', { name: 'Valencia Valencia, Spain' }).waitFor({ state: 'attached' });
    assert.deepEqual(searches, ['Valencia'], 'a settled city needs one request');

    await pauseClock();
    await input.press('Escape');
    assert.equal(await input.getAttribute('aria-expanded'), 'false');
    assert.equal(await page.getByRole('option').count(), 0, 'dismissed suggestions must leave the DOM immediately');
    await input.press('ArrowDown');
    await page.getByRole('option', { name: 'Valencia Valencia, Spain' }).waitFor();
    await page.clock.resume();

    await pauseClock();
    const requestsBeforeChange = chargerRequests.length;
    await input.fill('Madrid');
    assert.equal(await page.getByRole('option').count(), 0, 'old suggestions must disappear immediately');
    await input.press('Enter');
    assert.equal(chargerRequests.length, requestsBeforeChange, 'Enter during debounce must not select the previous city');
    await page.clock.resume();
    await page.getByRole('option', { name: 'Madrid Madrid, Spain' }).waitFor({ state: 'attached' });
    assert.deepEqual(searches, ['Valencia', 'Madrid']);

    await pauseClock();
    await input.fill('Bogota');
    await input.fill('');
    await page.clock.runFor(350);
    assert.deepEqual(searches, ['Valencia', 'Madrid'], 'clearing cancels a pending lookup');
    assert.equal(await page.getByRole('option').count(), 0);
    await page.clock.resume();
    await input.fill('Luma');
    const last = page.getByRole('option', { name: 'Luma 7 District 7' });
    await last.waitFor();
    await input.press('ArrowUp');
    assert.equal(await input.getAttribute('aria-activedescendant'), await last.getAttribute('id'));
    assert(await last.evaluate(el => {
      const rect = el.getBoundingClientRect();
      const list = el.parentElement.getBoundingClientRect();
      return rect.top >= list.top && rect.bottom <= Math.min(innerHeight, list.bottom);
    }), 'keyboard selection must scroll into view');
    await page.getByRole('button', { name: 'Clear search' }).click();
    assert(await input.evaluate(el => el === document.activeElement));

    let coverageRequests = 0;
    await page.route('**/api/location-sources?**', route => {
      coverageRequests++;
      return route.fulfill({ json: { columns: [], locations: [], truncated: false } });
    });
    await page.goto(`${baseUrl}/matrix`);
    const address = page.getByRole('combobox', { name: 'Address or place' });
    await address.fill('Luma');
    await last.waitFor();
    await address.fill('Different place');
    await address.press('Enter');
    assert.equal(await address.inputValue(), 'Different place', 'never pick a previous place during debounce');
    assert.equal(coverageRequests, 0);
    await address.fill('Luma');
    await last.waitFor();
    await address.press('ArrowDown');
    await address.press('Enter');
    await page.getByText(/No charging locations are known/).waitFor();
    assert.equal(await address.inputValue(), 'District 1');
    assert.equal(coverageRequests, 1);
    await page.route('**/api/location-sources?**', route => route.fulfill({ json: {
      columns: [{ id: 'grid', label: 'Luma Grid' }],
      locations: Array.from({ length: 20 }, (_, i) => ({
        id: String(i), name: `Quay ${i}`, cells: { grid: { state: 'listed', entries: [{ url: 'https://example.org/details' }] } },
      })),
    } }));
    await page.getByLabel('Search radius').selectOption('5');
    const cell = page.getByRole('button', { name: 'Luma Grid: Listed at Quay 0', exact: true });
    await cell.click();
    const evidence = page.getByRole('region', { name: 'Luma Grid · Quay 0' });
    await evidence.waitFor();
    assert(await evidence.getByRole('heading').evaluate(el => el.getBoundingClientRect().bottom <= innerHeight));
    await evidence.getByRole('link').press('Escape');
    assert(await cell.evaluate(el => el === document.activeElement));
    assert.equal(await cell.getAttribute('aria-pressed'), 'false');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ ok: true, typedCity: 'Valencia', rapidTypingRequests: 1, staleSelectionBlocked: true, clearCancelsLookup: true }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
