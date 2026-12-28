#!/usr/bin/env node
"use strict";

// Hermetic MapLibre 6 upgrade contract against the production build. The basemap and
// charger responses are fixtures; the bundled map engine, worker, clustering, image
// resolver, theme replacement and attribution sanitizer are real. No provider is called.
// Usage: node scripts/qa_maplibre_runtime.js [baseUrl]
const { chromium } = require("playwright");
const { unexpectedBrowserErrors, isChromiumReadPixelsDiagnostic, setFilter } = require("./qa_browser_harness");

const baseUrl = (process.argv[2] || process.env.VOLTA_QA_BASE_URL || "http://127.0.0.1:8773").replace(/\/$/, "");
const origin = new URL(baseUrl).origin;
const chromePath = process.env.VOLTA_QA_CHROME
  || (process.platform === "darwin" ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : undefined);
const TIMEOUT = 20000;
const checks = [];
const logs = [];
const workers = [];
const externalRequests = [];

const leads = [0, 1, 2].map((index) => ({
  id: `map-qa-${index}`,
  name: `Map QA charger ${index + 1}`,
  lat: 40.4168 + index * 0.004,
  lon: -3.7038 + index * 0.004,
  city: "Madrid",
  lead: true,
  reliability: "official_directory",
  price_min: index === 0 ? 0 : 0.2,
  is_free: index === 0,
  verification: { location_verified: true, price_verified: true, live_verified: false },
  decision: { level: "verify", label: "Verify first" },
  connector_summary: { total: 2, max_power_kw: 22 },
  parking: { kind: "unknown", label: "Parking unknown", paid: null },
  primary_source: { name: "QA public source", kind: "directory", url: `https://example.org/charger/${index}`, action: "Verify at source" },
  source_url: `https://example.org/charger/${index}`,
  sources: [{ name: "QA public source", kind: "directory", url: `https://example.org/charger/${index}` }],
  charge_claim: { type: index === 0 ? "free" : "cheap", source: "QA public source", url: `https://example.org/charger/${index}`, summary: "Source-reported charging tariff; not live availability." },
  parking_claim: { kind: "unknown", source: "QA public source", url: `https://example.org/charger/${index}`, summary: "Parking cost is unknown." },
}));

// Deliberately distant island fixtures prove region selection scopes the list
// without depending on a rendered map or successful WebGL initialization.
leads.push(
  { ...leads[0], id: "map-qa-canary", name: "Canary QA charger", lat: 28.12, lon: -15.43 },
  { ...leads[0], id: "map-qa-balearic", name: "Balearic QA charger", lat: 39.57, lon: 2.65 },
);

const payload = {
  stations: [],
  leads,
  cache: { stale: false },
  meta: { mode: "overview", coverage: { mode: "overview", live_route_ready: 0, lead_count: leads.length } },
};
const style = {
  version: 8,
  sources: {
    "qa-road-shields": {
      type: "geojson",
      data: {
        type: "FeatureCollection",
        features: [{}, { ref_length: null }, { ref_length: "3" }, { ref_length: 3 }, { ref_length: 7 }, { ref_length: 3, network: "us-interstate" }, { ref_length: 3, network: "us-highway" }].map((properties, index) => ({
          type: "Feature",
          geometry: { type: "LineString", coordinates: [[-7 + index * 0.2, 41], [-6.95 + index * 0.2, 41.1]] },
          properties: { network: "es-road", ...properties, fixture_id: index },
        })),
      },
    },
    "qa-attribution": {
      type: "geojson",
      data: { type: "FeatureCollection", features: [] },
      // This string is local test data. If unsanitized, either the link or image can
      // increment the sentinel without contacting any external endpoint.
      attribution: '<a href="javascript:window.__qaAttributionExecuted++">QA attribution</a><img src="data:image/png;base64,broken" onerror="window.__qaAttributionExecuted++">',
    },
  },
  layers: [
    { id: "qa-attribution", type: "circle", source: "qa-attribution" },
    ...["highway-shield-non-us", "highway-shield-us-interstate", "road_shield_us"].map((id) => ({
      id, type: "line", source: "qa-road-shields",
      filter: ["all", ["<=", ["get", "ref_length"], 6], ["match", ["geometry-type"], ["LineString", "MultiLineString"], true, false],
        id === "highway-shield-non-us"
          ? ["match", ["get", "network"], ["us-highway", "us-interstate", "us-state"], false, true]
          : ["match", ["get", "network"], id === "road_shield_us" ? ["us-highway", "us-state"] : ["us-interstate"], true, false]],
    })),
  ],
};

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function fixtureRoutes(page, ready = Promise.resolve(), respondStyle, regionalCoverage = false) {
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === "tiles.openfreemap.org") {
      if (respondStyle) await respondStyle(route, url);
      else await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(style) });
    } else if (url.origin !== origin) {
      externalRequests.push(url.href);
      await route.abort();
    } else if (url.pathname === "/api/chargers") {
      await ready;
      // Simulate the national ranking cap omitting island rows. Regional queries
      // must request their own inventory rather than filtering the national sample.
      const rows = regionalCoverage && !url.searchParams.has("bbox")
        ? leads.filter((row) => row.id !== "map-qa-canary" && row.id !== "map-qa-balearic")
        : leads;
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...payload, leads: rows }) });
    } else if (url.pathname === "/api/geocode") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ results: [{ name: "Madrid", label: "Madrid, Spain", lat: 40.4168, lon: -3.7038 }] }) });
    } else {
      await route.continue();
    }
  });
}

function record(page, scenario) {
  page.on("console", (message) => logs.push(`${message.type()}: [${scenario}] ${message.text()}`));
  page.on("pageerror", (error) => logs.push(`pageerror: [${scenario}] ${error.stack || error.message}`));
  page.on("worker", (worker) => workers.push(worker.url()));
}

async function waitForClusters(page, theme) {
  await page.waitForFunction((expectedTheme) => {
    const map = window.__qaMap;
    if (!map?.isStyleLoaded() || !map.getLayer("clusters")) return false;
    return map.queryRenderedFeatures({ layers: ["clusters"] }).some((feature) => {
      const properties = feature.properties;
      const tone = properties.go > 0 ? "go" : properties.free > 0 ? "free" : "neutral";
      return properties.point_count === 3
        && map.hasImage(`cluster:${expectedTheme}:${tone}:${properties.point_count_abbreviated}`);
    });
  }, theme, { timeout: TIMEOUT });
}

async function waitForRoadShields(page) {
  await page.waitForFunction(() => [["highway-shield-non-us", 3], ["highway-shield-us-interstate", 5], ["road_shield_us", 6]].every(([id, expected]) => {
    const ids = new Set(window.__qaMap.queryRenderedFeatures({ layers: [id] }).map((feature) => feature.properties.fixture_id));
    return ids.size === 1 && ids.has(expected);
  }), null, { timeout: TIMEOUT });
}

async function captureMap(page, mapChunk) {
  await page.evaluate(async (chunk) => {
    const module = await import(new URL(chunk, location.origin).href);
    const MapClass = Object.values(module).find((value) => typeof value === "function"
      && typeof value.prototype?.getSource === "function" && typeof value.prototype?.getCanvas === "function");
    if (!MapClass) throw new Error("Production map chunk did not export the real Map class");
    const addSource = MapClass.prototype.addSource;
    MapClass.prototype.addSource = function (...args) {
      window.__qaMap = this;
      return addSource.apply(this, args);
    };
  }, mapChunk);
}

async function supportedMap(browser, mapChunk) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce", serviceWorkers: "block" });
  const page = await context.newPage();
  record(page, "supported");
  await page.addInitScript(() => {
    localStorage.setItem("volta-theme", "light");
    window.__qaAttributionExecuted = 0;
    Object.defineProperty(navigator, "geolocation", { configurable: true, value: {
      getCurrentPosition(success, error) {
        window.__qaResolveLocation = () => success({ coords: { latitude: 40.4168, longitude: -3.7038 } });
        window.__qaRejectLocation = () => error({ code: 1 });
      },
    } });
  });
  let releaseData;
  const ready = new Promise((resolve) => { releaseData = resolve; });
  await fixtureRoutes(page, ready);
  await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
  // Capture the actual map through a public method; no engine API or worker is mocked.
  // Holding API responses keeps App's map activation deferred until capture is ready.
  await captureMap(page, mapChunk);
  releaseData();
  await page.locator("[data-station]").first().waitFor({ timeout: TIMEOUT });
  await waitForClusters(page, "light");
  assert(workers.some((url) => /\/assets\/maplibre-gl-worker-[^/]+\.js/.test(url)), "Bundled MapLibre worker never started");
  checks.push({ name: "real worker renders resolved cluster image", ok: true });

  const mainland = await page.evaluate(() => {
    const map = window.__qaMap;
    const canvas = map.getCanvas().getBoundingClientRect();
    const panel = document.querySelector("section").getBoundingClientRect();
    return { center: map.getCenter().toArray(), canvas: { left: canvas.left, right: canvas.right, top: canvas.top }, panelRight: panel.right, viewport: innerWidth };
  });
  assert(mainland.canvas.left >= mainland.panelRight, "Map camera includes area hidden beneath the desktop list");
  assert(mainland.canvas.right <= mainland.viewport, "Map extends beyond the viewport");
  assert(mainland.center[1] > 35 && mainland.center[1] < 45, "Initial map camera is not centered on mainland Spain");
  const regions = page.getByRole("navigation", { name: "Explore a region" });
  const regionCameras = {};
  for (const [name, latitude, longitude] of [["Canary Islands", 28.5, -15.8], ["Balearic Islands", 39.4, 2.75], ["Mainland", 39.9, -3.1]]) {
    const region = regions.getByRole("button", { name, exact: true });
    await region.click();
    await page.waitForFunction(({ latitude, longitude }) => {
      const map = window.__qaMap;
      const center = map.getCenter();
      return !map.isMoving() && Math.abs(center.lat - latitude) < 1 && Math.abs(center.lng - longitude) < 1;
    }, { latitude, longitude }, { timeout: TIMEOUT });
    assert(await region.getAttribute("aria-pressed") === "true", `${name} region did not become the active camera`);
    assert(await regions.locator('button[aria-pressed="true"]').count() === 1, "Region controls show multiple active cameras");
    regionCameras[name] = await page.evaluate(() => ({ center: window.__qaMap.getCenter().toArray(), zoom: window.__qaMap.getZoom() }));
  }
  async function selectSettledRegion(name) {
    await regions.getByRole("button", { name, exact: true }).click();
    // React may not have started the region's camera effect when click resolves.
    // A stationary previous camera is not proof that the requested region settled.
    await page.waitForFunction(({ center, zoom }) => {
      const map = window.__qaMap;
      const actual = map.getCenter();
      return !map.isMoving() && Math.abs(actual.lng - center[0]) < 0.001
        && Math.abs(actual.lat - center[1]) < 0.001 && Math.abs(map.getZoom() - zoom) < 0.001;
    }, regionCameras[name], { timeout: TIMEOUT });
  }
  await waitForClusters(page, "light");
  checks.push({ name: "separate map canvas fits mainland and both island regions", ok: true });

  await waitForRoadShields(page);
  assert(!logs.some((line) => /Expected value to be of type number/.test(line)), "Basemap shield guard still evaluates missing or invalid reference lengths");
  checks.push({ name: "road shield guards preserve valid labels and skip unknown lengths without warnings", ok: true });

  const sanitizer = await page.evaluate(() => {
    const attribution = document.querySelector(".maplibregl-ctrl-attrib-inner");
    const unsafe = attribution && [...attribution.querySelectorAll("*")].some((element) =>
      [...element.attributes].some((attribute) => /^on/i.test(attribute.name)
        || ((attribute.name === "href" || attribute.name === "src") && /^javascript:/i.test(attribute.value))));
    [...(attribution?.querySelectorAll("a") || [])].find((link) => link.textContent === "QA attribution")?.click();
    return { text: attribution?.textContent || "", unsafe, executed: window.__qaAttributionExecuted };
  });
  assert(sanitizer.text.includes("QA attribution"), "Fixture source attribution was not presented");
  assert(!sanitizer.unsafe && sanitizer.executed === 0, "MapLibre attribution left executable fixture content");
  checks.push({ name: "source attribution sanitizer removes executable attributes", ok: true });

  await page.getByRole("button", { name: "Switch to dark mode", exact: true }).click();
  await waitForClusters(page, "dark");
  await waitForRoadShields(page);
  checks.push({ name: "theme replacement regenerates dark cluster image", ok: true });

  const cluster = await page.evaluate(() => {
    const map = window.__qaMap;
    const feature = map.queryRenderedFeatures({ layers: ["clusters"] })[0];
    const point = map.project(feature.geometry.coordinates);
    const rect = map.getCanvas().getBoundingClientRect();
    return { x: rect.left + point.x, y: rect.top + point.y, zoom: map.getZoom() };
  });
  await page.mouse.click(cluster.x, cluster.y);
  await page.waitForFunction((before) => window.__qaMap.getZoom() > before + 1, cluster.zoom, { timeout: TIMEOUT });
  await page.waitForFunction(() => window.__qaMap.isStyleLoaded()
    && window.__qaMap.queryRenderedFeatures({ layers: ["station-price"] }).length > 0, null, { timeout: TIMEOUT });
  checks.push({ name: "cluster click expands to real station price pins", ok: true });

  const point = await page.evaluate(() => {
    const map = window.__qaMap;
    const feature = map.queryRenderedFeatures({ layers: ["station-dot"] })[0];
    const projected = map.project(feature.geometry.coordinates);
    const rect = map.getCanvas().getBoundingClientRect();
    return { x: rect.left + projected.x, y: rect.top + projected.y, id: feature.properties.id };
  });
  await page.mouse.click(point.x, point.y);
  await page.locator(".volta-popup").waitFor({ timeout: TIMEOUT });
  await page.getByRole("button", { name: "Switch to light mode", exact: true }).click();
  await page.waitForFunction((selected) => {
    const map = window.__qaMap;
    return map.isStyleLoaded() && map.getLayer("station-selected")
      && JSON.stringify(map.getFilter("station-selected")).includes(selected)
      && map.queryRenderedFeatures({ layers: ["station-price"] }).length > 0
      && document.querySelector(".volta-popup")?.textContent.includes("Not live. Confirm price and access before driving.");
  }, point.id, { timeout: TIMEOUT });
  assert(await page.locator(`[data-station="${point.id}"]`).count() > 0, "Selected map station is missing from the accessible list");
  assert(await page.locator(".pill-go").count() === 0, "Source-backed fixture was promoted to Go now");
  // Normal-motion camera travel must not let a pending auto-area timer win over
  // the driver's newer region choice. Reduced-motion-only checks miss this race.
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await selectSettledRegion("Mainland");
  await page.evaluate(() => window.__qaMap.jumpTo({ center: [-3.7038, 40.4168], zoom: 10 }));
  const canvas = await page.locator(".maplibregl-canvas").boundingBox();
  assert(canvas, "Map canvas is missing before pending-pan regression");
  const x = canvas.x + canvas.width / 2;
  const y = canvas.y + canvas.height / 2;
  const areaRequests = [];
  const recordAreaRequest = (request) => {
    const url = new URL(request.url());
    if (url.pathname === "/api/chargers" && url.searchParams.get("overview") !== "true") areaRequests.push(url.href);
  };
  page.on("request", recordAreaRequest);
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 65, y + 15, { steps: 12 });
  await page.mouse.up();
  await page.getByRole("button", { name: "Search this area", exact: true }).waitFor({ timeout: TIMEOUT });
  const canary = regions.getByRole("button", { name: "Canary Islands", exact: true });
  await canary.click();
  // Observe beyond the old 1000ms auto-area delay and the 800ms fly + 250ms emit.
  await page.waitForTimeout(1800);
  const finalRegion = await page.evaluate(() => ({ center: window.__qaMap.getCenter().toArray(), moving: window.__qaMap.isMoving() }));
  assert(!finalRegion.moving && Math.abs(finalRegion.center[0] + 15.8) < 1 && Math.abs(finalRegion.center[1] - 28.5) < 1, "Pending pan displaced the Canary camera");
  assert(await canary.getAttribute("aria-pressed") === "true", "Pending auto-area search overwrote the explicit region selection");
  assert(await page.getByText("Explore chargers", { exact: true }).isVisible(), "Pending pan changed the region overview into a live area search");
  assert(areaRequests.length === 0, "Pending pan issued a stale live query after the region choice");
  assert(await page.locator('[data-station="map-qa-canary"]').count() === 1 && await page.locator("[data-station]").count() === 1, "Region choice did not retain the Canary list scope");
  page.off("request", recordAreaRequest);
  checks.push({ name: "explicit region cancels pending pan search with normal motion", ok: true });

  // Click Locate at the real moveend event, before MapView's 250ms viewport
  // debounce, then repeat after that report but before App's auto-area timer.
  for (const timing of ["before viewport report", "after viewport report"]) {
    await selectSettledRegion("Mainland");
    await page.evaluate(() => {
      window.__qaMap.jumpTo({ center: [-3.7038, 40.4168], zoom: 10 });
      window.__qaResolveLocation = null;
    });
    const liveRequests = [];
    const recordLive = request => {
      const url = new URL(request.url());
      if (url.pathname === "/api/chargers" && url.searchParams.get("overview") !== "true") liveRequests.push(url.href);
    };
    page.on("request", recordLive);
    if (timing === "before viewport report") {
      await page.evaluate(() => window.__qaMap.once("moveend", () => {
        document.querySelector('button[aria-label="Use my location"]').click();
      }));
    }
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + 65, y + 15, { steps: 12 });
    await page.mouse.up();
    if (timing === "after viewport report") {
      await page.getByRole("button", { name: "Search this area", exact: true }).waitFor({ timeout: TIMEOUT });
      await page.getByRole("button", { name: "Use my location", exact: true }).click();
    }
    await page.waitForFunction(() => typeof window.__qaResolveLocation === "function", null, { timeout: TIMEOUT });
    await page.waitForTimeout(1400); // Beyond both pending map/area callbacks.
    assert(liveRequests.length === 0, `An older pan started a query after Locate (${timing})`);
    await page.evaluate(() => window.__qaResolveLocation());
    await page.getByText("Near you", { exact: true }).waitFor({ timeout: TIMEOUT });
    assert(liveRequests.every(href => {
      const params = new URL(href).searchParams;
      return Number(params.get("lat")) === 40.4168 && Number(params.get("lon")) === -3.7038;
    }), `An older pan displaced the newer GPS origin (${timing})`);
    page.off("request", recordLive);
    checks.push({ name: `newer location request owns origin ${timing}`, ok: true });
  }

  // Pending/denied GPS must retain a manually explored island scope; Mainland
  // is not a valid fallback merely because an automatic map search was cancelled.
  await selectSettledRegion("Canary Islands");
  await page.evaluate(() => window.__qaMap.jumpTo({ center: [-15.43, 28.12], zoom: 10 }));
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 30, y + 10, { steps: 8 });
  await page.mouse.up();
  await page.getByRole("button", { name: "Search this area", exact: true }).waitFor({ timeout: TIMEOUT });
  const visibleIds = () => page.locator("[data-station]").evaluateAll(rows => rows.map(row => row.dataset.station));
  const islandIds = await visibleIds();
  assert(islandIds.length === 1 && islandIds[0] === "map-qa-canary", "Manual island scope fixture is missing");
  await page.getByRole("button", { name: "Use my location", exact: true }).click();
  await page.waitForTimeout(1400);
  assert(JSON.stringify(await visibleIds()) === JSON.stringify(islandIds), "Pending GPS discarded the manually explored island list");
  await page.evaluate(() => window.__qaRejectLocation());
  await page.getByText("Location is unavailable", { exact: true }).waitFor({ timeout: TIMEOUT });
  assert(JSON.stringify(await visibleIds()) === JSON.stringify(islandIds), "Denied GPS discarded the manually explored island list");
  checks.push({ name: "pending and denied GPS preserve the manually explored island list", ok: true });

  // Reverse the order: a newer real drag must cancel pending GPS immediately,
  // before the first moveend viewport debounce has a chance to report it.
  await page.getByRole("button", { name: "Use my location", exact: true }).click();
  await page.evaluate(() => window.__qaMap.once("dragstart", () => window.__qaResolveLocation()));
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 30, y + 10, { steps: 8 });
  await page.mouse.up();
  assert(!(await page.getByText("Near you", { exact: true }).count()), "Older GPS overrode the newer drag before its viewport report");
  await page.getByRole("button", { name: "Search this area", exact: true }).waitFor({ timeout: TIMEOUT });
  await page.getByText("Near map center", { exact: true }).waitFor({ timeout: TIMEOUT });
  assert(JSON.stringify(await visibleIds()) === JSON.stringify(islandIds), "Older GPS displaced the newer island drag");
  checks.push({ name: "newer map gesture cancels GPS before the viewport debounce", ok: true });

  const version = await page.evaluate(() => window.__qaMap.version);
  checks.push({ name: "theme replacement preserves selection and source-backed authority", ok: true });
  await context.close();
  return version;
}

async function pendingThemeRecovery(browser, mapChunk) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce", serviceWorkers: "block" });
  const page = await context.newPage();
  record(page, "pending-theme");
  await page.addInitScript(() => localStorage.setItem("volta-theme", "light"));
  let releaseData, releaseLight, sawLight, sawDark;
  const ready = new Promise((resolve) => { releaseData = resolve; });
  const heldLight = new Promise((resolve) => { releaseLight = resolve; });
  const lightRequested = new Promise((resolve) => { sawLight = resolve; });
  const darkResponded = new Promise((resolve) => { sawDark = resolve; });
  await fixtureRoutes(page, ready, async (route, url) => {
    if (url.pathname.endsWith("/positron")) {
      sawLight();
      await heldLight;
      await route.fulfill({ status: 503, contentType: "text/plain", body: "Initial style unavailable" });
    } else {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
        ...style, layers: [{ id: "qa-dark-ready", type: "background" }, ...style.layers],
      }) });
      sawDark();
    }
  });
  await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
  await captureMap(page, mapChunk);
  releaseData();
  await lightRequested;
  await page.getByRole("button", { name: "Switch to dark mode", exact: true }).click();
  await darkResponded;
  releaseLight();
  await page.waitForFunction(() => window.__qaMap?.isStyleLoaded() && window.__qaMap.getLayer("qa-dark-ready"), null, { timeout: TIMEOUT });
  await waitForClusters(page, "dark");
  await waitForRoadShields(page);
  assert(await page.getByRole("button", { name: "Switch to light mode", exact: true }).isVisible(), "Late failed initial style changed the selected theme");
  checks.push({ name: "new theme replaces a pending initial style even when the old request fails", ok: true });
  await context.close();
}

async function unsupportedMap(browser) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: "reduce", serviceWorkers: "block" });
  const page = await context.newPage();
  record(page, "no-webgl2");
  await page.addInitScript(() => {
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (kind, ...args) {
      return kind === "webgl2" ? null : getContext.call(this, kind, ...args);
    };
  });
  let releaseData;
  const ready = new Promise((resolve) => { releaseData = resolve; });
  await fixtureRoutes(page, ready);
  await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
  const regions = page.getByRole("navigation", { name: "Explore a region" });
  assert(await page.locator(".maplibregl-canvas").count() === 0, "Map started before the held decision data arrived");
  await regions.getByRole("button", { name: "Canary Islands", exact: true }).click();
  releaseData();
  await page.locator('[data-station="map-qa-canary"]').waitFor({ timeout: TIMEOUT });
  assert(await page.locator("[data-station]").count() === 1, "Early Canary region choice retained unrelated mainland or Balearic results");
  await regions.getByRole("button", { name: "Balearic Islands", exact: true }).click();
  await page.locator('[data-station="map-qa-balearic"]').waitFor({ timeout: TIMEOUT });
  assert(await page.locator("[data-station]").count() === 1, "Balearic list scope depends on WebGL rather than the chosen region");
  await regions.getByRole("button", { name: "Mainland", exact: true }).click();
  await page.locator('[data-station="map-qa-0"]').waitFor({ timeout: TIMEOUT });
  assert(await page.locator("[data-station]").count() === 3, "Returning to Mainland failed to restore its three fixture rows");
  checks.push({ name: "early region choice and island list scopes work without WebGL", ok: true });
  const fallback = page.getByRole("status").filter({ hasText: "Map unavailable on this device" });
  await fallback.waitFor({ timeout: TIMEOUT });
  assert(await fallback.evaluate((element) => !element.closest('[aria-hidden="true"]')), "Map fallback notice is hidden from assistive technology");
  await page.locator("[data-station]").first().waitFor({ timeout: TIMEOUT });
  await setFilter(page, "Open now", true);
  await page.waitForFunction(() => document.querySelectorAll("[data-station]").length === 0, null, { timeout: TIMEOUT });
  await page.getByRole("button", { name: "Clear all filters", exact: true }).click();
  await page.locator("[data-station]").first().waitFor({ timeout: TIMEOUT });
  await page.getByRole("button", { name: "Source details for Map QA charger 1", exact: true }).click();
  const source = page.locator('[data-station] a[href="https://example.org/charger/0"]').first();
  await source.waitFor({ timeout: TIMEOUT });
  assert(await source.count() > 0, "Source verification handoff is missing without WebGL2");
  assert(await source.getAttribute("target") === "_blank", "Source handoff lost its external-navigation behavior");
  const search = page.getByRole("combobox");
  await search.fill("Madrid");
  await page.getByRole("option").first().waitFor({ timeout: TIMEOUT });
  await search.press("Enter");
  await page.locator("[data-station]").first().waitFor({ timeout: TIMEOUT });
  assert(await page.locator(".pill-go").count() === 0, "Map fallback promoted source-backed fixture to Go now");
  checks.push({ name: "no WebGL2 preserves announced fallback, filtering, source and city search", ok: true });
  await context.close();
}

async function regionalOverviewCoverage(browser) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce", serviceWorkers: "block" });
  const page = await context.newPage();
  record(page, "regional-coverage");
  const requests = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname === "/api/chargers") requests.push(url);
  });
  await fixtureRoutes(page, Promise.resolve(), undefined, true);
  await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
  await page.locator('[data-station="map-qa-0"]').waitFor({ timeout: TIMEOUT });
  const regions = page.getByRole("navigation", { name: "Explore a region" });
  await regions.getByRole("button", { name: "Canary Islands", exact: true }).click();
  await page.locator('[data-station="map-qa-canary"]').waitFor({ timeout: TIMEOUT });
  await Promise.all([
    page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname === "/api/chargers" && url.searchParams.get("max_price") === "0.00"
        && url.searchParams.get("bbox") === "27.5,-18.3,29.5,-13.3";
    }, { timeout: TIMEOUT }),
    page.getByRole("button", { name: "Free", exact: true }).click(),
  ]);
  await page.locator('[data-station="map-qa-canary"]').waitFor({ timeout: TIMEOUT });
  await regions.getByRole("button", { name: "Balearic Islands", exact: true }).click();
  await page.locator('[data-station="map-qa-balearic"]').waitFor({ timeout: TIMEOUT });
  assert(requests.some((url) => url.searchParams.get("bbox") === "38.5,1.1,40.2,4.4"), "Balearic overview did not request its region");
  assert(await page.locator('[data-station="map-qa-canary"]').count() === 0, "Region change retained the previous region's list");
  assert(await page.locator(".pill-go").count() === 0, "Regional inventory gained live authority");
  checks.push({ name: "region and free queries recover chargers omitted by the national cap", ok: true });
  await context.close();
}

async function savedMapFreshnessAndCityBoundary(browser, mapChunk) {
  const snap1 = "a".repeat(64);
  const snap2 = "b".repeat(64);
  // P1-2: Selected in-area Saved card -> popup + Details -> 409 -> 503 refresh failure ->
  // uncapped map drops station-price & updates popup to Unknown/unconfirmed; under Free cap
  // map drops station-dot, station-price, and popup to match "0 of 2 saved"; HTTP 200 recovers.
  {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce", serviceWorkers: "block" });
    const page = await context.newPage();
    record(page, "saved-map-freshness");
    const inAreaFree = {
      ...leads[0], id: "map-saved-free", name: "Map Saved Free", lat: 40.4168, lon: -3.7038,
      price_min: 0, current_price_min: 0, is_free: true, detail_snapshot: snap1,
      pricing: [{ price: 0, currency: "EUR", unit: "kWh", valid_from: "08:00", valid_until: "20:00", is_free: true, is_currently_valid: true }],
      price_window_status: { label: "Free · 08:00–20:00", current_price_min: 0, is_free: true, is_currently_within_standard: true },
    };
    const inAreaCheap = {
      ...inAreaFree, id: "map-saved-34", name: "Map Saved 34", lat: 40.422, lon: -3.698,
      price_min: 0.34, current_price_min: 0.34, is_free: false,
      pricing: [{ price: 0.34, currency: "EUR", unit: "kWh", valid_from: "08:00", valid_until: "20:00", is_free: false, is_currently_valid: true }],
      price_window_status: { label: "€0.34/kWh · 08:00–20:00", current_price_min: 0.34, is_free: false, is_currently_within_standard: true },
    };
    const recoveredFree = {
      ...inAreaFree, price_min: 0.2, current_price_min: 0.2, is_free: false, detail_snapshot: snap2,
      pricing: [{ price: 0.2, currency: "EUR", unit: "kWh", valid_from: "08:00", valid_until: "20:00", is_free: false, is_currently_valid: true }],
      price_window_status: { label: "€0.20/kWh · 08:00–20:00", current_price_min: 0.2, is_free: false, is_currently_within_standard: true },
    };
    const recoveredCheap = { ...inAreaCheap, detail_snapshot: snap2 };
    let releaseInitial;
    const ready = new Promise(resolve => { releaseInitial = resolve; });
    let phase = "initial"; // 'initial' | '503' | 'recovered'
    let fail503Count = 0;
    await page.addInitScript(() => {
      localStorage.setItem("volta-theme", "light");
      localStorage.setItem("volta.savedChargers.signedIn", "1");
      localStorage.setItem("volta.savedChargers", JSON.stringify([
        { id: "map-saved-free", name: "Map Saved Free", city: "Madrid" },
        { id: "map-saved-34", name: "Map Saved 34", city: "Madrid" },
      ]));
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: {
        getCurrentPosition(_ok, err) { err({ code: 1 }); },
      } });
    });
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.hostname === "tiles.openfreemap.org") {
        return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(style) });
      }
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/api/chargers") {
        await ready;
        if (phase === "503") {
          fail503Count += 1;
          return route.fulfill({ status: 503, json: { error: "unavailable" } });
        }
        const rows = phase === "recovered" ? [recoveredFree, recoveredCheap] : [inAreaFree, inAreaCheap];
        return route.fulfill({ json: { stations: [], leads: rows, cache: { stale: false }, meta: { mode: "overview" } } });
      }
      if (url.pathname === "/api/station") {
        if (phase !== "recovered") return route.fulfill({ status: 409, json: { error: "snapshot_changed" } });
        return route.fulfill({ json: { snapshot: snap2, station: { ...recoveredFree, source_details: { description: "Fresh map details." } } } });
      }
      return route.continue();
    });
    await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
    await captureMap(page, mapChunk);
    releaseInitial();
    await page.locator('[data-station="map-saved-free"]').waitFor({ timeout: TIMEOUT });
    await page.getByRole("button", { name: "Saved", exact: true }).click();
    const card = page.locator('[data-station="map-saved-free"]');
    await card.locator('article [role="button"]').click();
    await page.locator(".volta-popup").waitFor({ timeout: TIMEOUT });
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      if (!map?.isStyleLoaded() || !map.getLayer("station-price")) return false;
      return map.queryRenderedFeatures({ layers: ["station-price"] }).some(f => f.properties.id === "map-saved-free")
        && document.querySelector(".volta-popup")?.textContent?.includes("Current price window:");
    }, null, { timeout: TIMEOUT });

    // Trigger 409 then fail both overview refresh attempts with 503.
    phase = "503";
    await card.getByRole("button", { name: "Source details for Map Saved Free", exact: true }).click();
    await card.getByRole("button", { name: "Refresh chargers", exact: true }).waitFor({ timeout: TIMEOUT });
    await card.getByRole("button", { name: "Refresh chargers", exact: true }).click();
    await page.getByRole("button", { name: "Retry refresh", exact: true }).waitFor({ timeout: TIMEOUT });
    assert(fail503Count >= 2, `Expected both overview attempts to fail with 503, got ${fail503Count}`);

    // Uncapped: map must strip stale station-price and popup must show Unknown + Price window unconfirmed.
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      const prices = map?.isStyleLoaded() && map.getLayer("station-price")
        ? map.queryRenderedFeatures({ layers: ["station-price"] }) : [];
      const popup = document.querySelector(".volta-popup")?.textContent || "";
      return prices.length === 0
        && popup.includes("Unknown")
        && popup.includes("Price window unconfirmed:")
        && !popup.includes("Current price window:")
        && !/Charging price\s*Free|Source price\s*Free/.test(popup);
    }, null, { timeout: TIMEOUT });

    // Under Free filter: list shows 0 of 2 saved, map renders 0 dots & 0 prices, and popup closes.
    const quickFree = page.getByRole("group", { name: "Filters", exact: true }).getByRole("button", { name: "Free", exact: true });
    await quickFree.click();
    await page.getByText("No saved chargers match these filters.").waitFor({ timeout: TIMEOUT });
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      const dots = map?.isStyleLoaded() && map.getLayer("station-dot")
        ? map.queryRenderedFeatures({ layers: ["station-dot"] }) : [];
      const prices = map?.isStyleLoaded() && map.getLayer("station-price")
        ? map.queryRenderedFeatures({ layers: ["station-price"] }) : [];
      return dots.length === 0 && prices.length === 0 && !document.querySelector(".volta-popup");
    }, null, { timeout: TIMEOUT });

    // Clear Free filter and recover with HTTP 200 -> map pin, €0.20 price pill, and popup recover cleanly.
    await quickFree.click();
    await card.waitFor({ timeout: TIMEOUT });
    await page.waitForFunction(() => {
      const btn = [...document.querySelectorAll("button")].find(el => el.textContent?.trim() === "Retry refresh");
      return Boolean(btn && !btn.disabled);
    }, null, { timeout: TIMEOUT });
    phase = "recovered";
    await page.getByRole("button", { name: "Retry refresh", exact: true }).click();
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      if (!map?.isStyleLoaded() || !map.getLayer("station-price")) return false;
      return map.queryRenderedFeatures({ layers: ["station-price"] }).some(f => f.properties.id === "map-saved-free" && Number(f.properties.priceVal) === 0.2);
    }, null, { timeout: TIMEOUT });
    await card.locator('article [role="button"]').click();
    await page.waitForFunction(() => {
      const popup = document.querySelector(".volta-popup")?.textContent || "";
      return popup.includes("€0.20") && popup.includes("Current price window: €0.20/kWh");
    }, null, { timeout: TIMEOUT });
    checks.push({ name: "saved map pins and popups fail closed on 409/503 and recover on 200", ok: true });
    await context.close();
  }

  // P1-3: Narrowing an overlapping live city search from east=2.30 to east=2.25 while delaying
  // new responses must immediately drop the outside-area charger at 41.38,2.27 from MapLibre features.
  {
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce", serviceWorkers: "block" });
    const page = await context.newPage();
    record(page, "overlapping-city-boundary");
    const eastLive = {
      ...leads[0], id: "map-bcn-east", name: "Barcelona East Live", city: "Barcelona",
      lat: 41.38, lon: 2.27, lead: false, available: 2, total_evse: 2, status: "AVAILABLE",
      price_min: 0.29, current_price_min: 0.29, is_free: false,
      connector_summary: { available: 2, total: 2, max_power_kw: 50 },
      verification: { location_verified: true, price_verified: true, live_verified: true, level: "live" },
      decision: { level: "go", label: "Go now", reason: "Two bays open" },
    };
    let releaseInitial;
    const initialReady = new Promise(resolve => { releaseInitial = resolve; });
    let holdNarrow = false;
    let releaseNarrow;
    const narrowHeld = new Promise(resolve => { releaseNarrow = resolve; });
    await page.addInitScript(() => {
      localStorage.setItem("volta-theme", "light");
      localStorage.setItem("volta.savedChargers.signedIn", "1");
      localStorage.setItem("volta.savedChargers", JSON.stringify([
        { id: "map-bcn-east", name: "Barcelona East Live", city: "Barcelona" },
      ]));
      Object.defineProperty(navigator, "geolocation", { configurable: true, value: {
        getCurrentPosition(_ok, err) { err({ code: 1 }); },
      } });
    });
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.hostname === "tiles.openfreemap.org") {
        return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(style) });
      }
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/api/geocode") {
        const q = (url.searchParams.get("q") || "").toLowerCase();
        if (q.includes("narrow")) {
          return route.fulfill({ json: { results: [{
            name: "Barcelona Narrow", label: "Barcelona Narrow, Spain", lat: 41.38, lon: 2.15,
            bbox: { latitude_sw: 41.3, latitude_ne: 41.5, longitude_sw: 2.05, longitude_ne: 2.25 },
          }] } });
        }
        return route.fulfill({ json: { results: [{
          name: "Barcelona Wide", label: "Barcelona Wide, Spain", lat: 41.38, lon: 2.18,
          bbox: { latitude_sw: 41.3, latitude_ne: 41.5, longitude_sw: 2.05, longitude_ne: 2.30 },
        }] } });
      }
      if (url.pathname === "/api/chargers") {
        await initialReady;
        const bbox = url.searchParams.get("bbox") || "";
        if (holdNarrow && bbox.endsWith(",2.25")) {
          await narrowHeld;
          return route.fulfill({ json: { stations: [], leads: [], cache: { stale: false } } });
        }
        const isLive = url.searchParams.get("overview") !== "true";
        return route.fulfill({ json: isLive
          ? { stations: [eastLive], leads: [], cache: { stale: false, fresh_live_authority: true } }
          : { stations: [], leads: [{ ...eastLive, lead: true }], cache: { stale: false } } });
      }
      return route.continue();
    });
    await page.goto(`${baseUrl}/`, { waitUntil: "domcontentloaded", timeout: TIMEOUT });
    await captureMap(page, mapChunk);
    releaseInitial();
    const search = page.getByRole("combobox");
    await search.fill("Barcelona Wide");
    await page.getByRole("option").first().waitFor({ timeout: TIMEOUT });
    await search.press("ArrowDown");
    await search.press("Enter");
    await page.getByRole("button", { name: "Saved", exact: true }).click();
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      if (!map?.isStyleLoaded() || !map.getLayer("station-dot")) return false;
      const dots = map.queryRenderedFeatures({ layers: ["station-dot"] });
      return dots.some(f => f.properties.id === "map-bcn-east" && f.properties.level === "go" && f.properties.lead === 0);
    }, null, { timeout: TIMEOUT });

    // Narrow eastern bound to 2.25 and delay responses: card turns Outside/Unknown/Not live AND map drops the Go pin.
    holdNarrow = true;
    await search.fill("Barcelona Narrow");
    await page.getByRole("option").first().waitFor({ timeout: TIMEOUT });
    await search.press("ArrowDown");
    await search.press("Enter");
    const eastCard = page.locator('[data-station="map-bcn-east"]');
    await eastCard.getByText("Outside current search area", { exact: true }).waitFor({ timeout: TIMEOUT });
    const cardText = await eastCard.innerText();
    assert(cardText.includes("Unknown") && cardText.includes("Not live"), `Expected Unknown and Not live on outside-area card, got: ${cardText}`);
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      if (!map?.isStyleLoaded()) return false;
      const layers = ["station-dot", "station-price"].filter(id => Boolean(map.getLayer(id)));
      return !map.queryRenderedFeatures({ layers }).some(f => f.properties.id === "map-bcn-east");
    }, null, { timeout: TIMEOUT });
    await setFilter(page, "Open now", true);
    await page.waitForFunction(() => {
      const map = window.__qaMap;
      const layers = ["station-dot", "station-price"].filter(id => Boolean(map.getLayer(id)));
      return !map.queryRenderedFeatures({ layers }).some(f => f.properties.id === "map-bcn-east");
    }, null, { timeout: TIMEOUT });
    releaseNarrow();
    checks.push({ name: "overlapping narrowed city search drops outside-area live Go pins immediately", ok: true });
    await context.close();
  }
}

async function main() {
  const browser = await chromium.launch({ headless: true, ...(chromePath ? { executablePath: chromePath } : {}) });
  let mapVersion;
  let failure;
  try {
    const request = await browser.newContext();
    const response = await request.request.get(`${baseUrl}/.vite/manifest.json`);
    assert(response.ok(), "Production Vite manifest is unavailable");
    const manifest = await response.json();
    const mapChunk = Object.values(manifest).map((entry) => entry.file)
      .find((file) => /^assets\/maplibre-(?!gl-worker-)[^/]+\.js$/.test(file));
    assert(mapChunk, "Production manifest is missing the map engine chunk");
    await request.close();
    mapVersion = await supportedMap(browser, `/${mapChunk}`);
    await pendingThemeRecovery(browser, `/${mapChunk}`);
    await unsupportedMap(browser);
    await regionalOverviewCoverage(browser);
    await savedMapFreshnessAndCityBoundary(browser, `/${mapChunk}`);
    // Chromium reports synchronous GPU readback as this exact native performance
    // diagnostic on some CI renderers. Keep it in the receipt; app/style warnings,
    // other GPU diagnostics and every rendering assertion remain fatal.
    const unexpected = unexpectedBrowserErrors(
      logs.filter((line) => !isChromiumReadPixelsDiagnostic(line)
        && !/^error: \[saved-map-freshness\] Failed to load resource: the server responded with a status of (?:409|503)\b/.test(line)),
      { includeWarnings: true, allowServiceWorkerRegistrationBlocked: true },
    );
    assert(unexpected.length === 0, `Unexpected browser errors: ${unexpected.join(" | ")}`);
    assert(externalRequests.length === 0, `Fixture attempted external requests: ${externalRequests.join(" | ")}`);
  } catch (error) {
    failure = error.stack || String(error);
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify({ ok: !failure, baseUrl, mapVersion, checks, workers, externalRequests, logs, driverPerformanceDiagnostics: logs.filter(isChromiumReadPixelsDiagnostic), ...(failure ? { failure } : {}) }, null, 2));
  if (failure) process.exitCode = 1;
}

const guard = setTimeout(() => { console.error("MapLibre runtime contract exceeded 110 seconds"); process.exit(1); }, 110000);
guard.unref();
main().catch((error) => { console.error(error); process.exitCode = 1; });
