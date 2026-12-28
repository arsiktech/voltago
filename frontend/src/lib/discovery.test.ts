import { afterEach, expect, it, vi } from 'vitest'
import { discoveryRows, filterMapRows, readFinderView, saveFinderView, stationHitId } from './discovery'
import { DEFAULT_FILTERS, inViewport } from './format'
import { mapPinPreview } from './stationPresentation'
import type { Station } from '../types'
import app from '../App.tsx?raw'
import mapView from '../components/MapView.tsx?raw'
import presentation from './stationPresentation.ts?raw'

// Structural regression for the App scheduler; not a browser timing proof.
it('does not gate the latest viewport debounce on an older network request', () => {
  const scheduler = app.slice(app.indexOf('  const areaSearchDelay'), app.indexOf('  const placeLabel'))
  expect(scheduler).toContain('window.setTimeout')
  expect(scheduler).toContain('window.clearTimeout')
  expect(scheduler).not.toContain('query.isFetching')
})

it('keeps a selected map result in the accessible panel and hides unverified map prices', () => {
  expect(app).toContain('const panelRows')
  expect(app).toContain('[selectedRow, ...listRows]')
  expect(app).not.toContain('aria-hidden={Boolean(selectedId)}')
  expect(presentation).toContain('if (!hasVerifiedPrice(st)) return null')
  expect(mapView).toContain('const preview = mapPinPreview(s)')
  expect(mapView).toContain("Cached, not live. Check source before driving.")
})

it('retains static out-of-city inventory, but live rows win stable IDs', () => {
  const lead: Station = { id: 'dgt:1', name: 'Registry', lat: 40, lon: -3, lead: true, price_min: null }
  const live = { ...lead, lead: false, name: 'Current' }
  expect(discoveryRows([lead], [])).toEqual([lead])
  expect(discoveryRows([lead], [live])).toEqual([live])
  expect(discoveryRows([{ ...lead, lead: false }], [])).toEqual([])
})

afterEach(() => vi.unstubAllGlobals())

it('gives a direct hit on a dot priority over a lingering price label from another pin', () => {
  const price = { layer: { id: 'station-price' }, properties: { id: 'garden' } }
  const marker = { layer: { id: 'station-dot' }, properties: { id: 'market' } }
  expect(stationHitId([price, marker])).toBe('market')
  expect(stationHitId([marker, price])).toBe('market')
  expect(stationHitId([price])).toBe('garden')
  expect(stationHitId([])).toBeNull()
})

it('restores only known filter fields and rejects invalid stored values', () => {
  const filters = { ...DEFAULT_FILTERS, fast: true, maxPrice: 0 }
  const setItem = vi.fn()
  vi.stubGlobal('sessionStorage', { setItem, getItem: () => setItem.mock.lastCall?.[1] })
  saveFinderView(filters, true, 'Canaries')
  expect(readFinderView()).toEqual({ filters, fullList: true, region: 'Canaries' })
  setItem('volta.finderView', JSON.stringify({
    filters: { fast: 'false', maxPrice: -1, available: true, address: 'Market' }, region: [0, 0], fullList: 1,
  }))
  expect(readFinderView()).toEqual({ filters: { ...DEFAULT_FILTERS, available: true }, fullList: false, region: null })
})

it('still works if the browser blocks storage', () => {
  const denied = () => { throw new Error('Storage disabled') }
  vi.stubGlobal('sessionStorage', { getItem: denied, setItem: denied })
  saveFinderView(DEFAULT_FILTERS, true, 'Mainland')
  expect(readFinderView()).toEqual({ filters: DEFAULT_FILTERS, fullList: false, region: null })
})

it('suppresses stale map pins and price caps after 409/503 refresh failure and recovers on fresh snapshot', () => {
  const snap1 = '1'.repeat(64)
  const snap2 = '2'.repeat(64)
  const freeRow: Station = {
    id: 'saved-free', name: 'Harbor Free', lat: 40.42, lon: -3.7, lead: true,
    reliability: 'official-free', price_min: 0, current_price_min: 0, is_free: true,
    verification: { location_verified: true, price_verified: true, live_verified: false },
    detail_snapshot: snap1,
  }
  const cheapRow: Station = {
    ...freeRow, id: 'saved-cheap', name: 'Plaza 34', price_min: 0.34, current_price_min: 0.34, is_free: false,
  }
  const savedIds = new Set([freeRow.id, cheapRow.id])
  const staleSnap = (st: Station) => st.detail_snapshot === snap1

  // Under Free or €0.40 cap, rotated/failed rows are excluded from map features just like the Saved list.
  for (const maxPrice of [0, 0.4]) {
    expect(filterMapRows({
      inventory: [freeRow, cheapRow], current: [freeRow, cheapRow],
      inventoryStale: true, currentStale: true, isSnapshotStale: staleSnap,
      inArea: () => true, filters: { ...DEFAULT_FILTERS, maxPrice },
      showSaved: true, signedIn: true, savedIds,
    })).toEqual([])
  }

  // Uncapped: stale pins lose verified map price pills until HTTP 200 returns a fresh snapshot.
  const uncappedStale = filterMapRows({
    inventory: [freeRow], current: [freeRow],
    inventoryStale: false, currentStale: false, isSnapshotStale: staleSnap,
    inArea: () => true, filters: DEFAULT_FILTERS,
    showSaved: true, signedIn: true, savedIds,
  })
  expect(uncappedStale).toHaveLength(1)
  expect(uncappedStale[0].cache_stale).toBe(true)
  expect(mapPinPreview(uncappedStale[0])).toBeNull()

  const recovered: Station = { ...freeRow, price_min: 0.2, current_price_min: 0.2, is_free: false, detail_snapshot: snap2 }
  const freshPins = filterMapRows({
    inventory: [recovered], current: [recovered],
    inventoryStale: false, currentStale: false, isSnapshotStale: staleSnap,
    inArea: () => true, filters: { ...DEFAULT_FILTERS, maxPrice: 0.4 },
    showSaved: true, signedIn: true, savedIds,
  })
  expect(freshPins).toHaveLength(1)
  expect(freshPins[0].cache_stale).toBeUndefined()
  expect(mapPinPreview(freshPins[0])?.price).toBe('€0.20')
})

it('excludes outside-area live chargers from map pins during overlapping narrowed city searches', () => {
  const eastLive: Station = {
    id: 'bcn-east', name: 'Diagonal East', lat: 41.38, lon: 2.27, lead: false,
    price_min: 0.29, current_price_min: 0.29, available: 2, total_evse: 2,
    verification: { location_verified: true, price_verified: true, live_verified: true, level: 'live' },
    decision: { level: 'go', label: 'Go now', reason: 'Two bays open' },
  }
  const insideLive: Station = { ...eastLive, id: 'bcn-inside', name: 'Eixample', lon: 2.18 }
  const wide = { south: 41.3, west: 2.05, north: 41.5, east: 2.30 }
  const narrow = { south: 41.3, west: 2.05, north: 41.5, east: 2.25 }
  const savedIds = new Set([eastLive.id, insideLive.id])

  // Wide city bbox includes the east charger as live/Go.
  expect(filterMapRows({
    inventory: [], current: [eastLive, insideLive],
    inventoryStale: false, currentStale: false, isSnapshotStale: () => false,
    inArea: st => inViewport(st, wide), filters: { ...DEFAULT_FILTERS, available: true },
    showSaved: true, signedIn: true, savedIds,
  }).map(st => st.id)).toEqual(['bcn-east', 'bcn-inside'])

  // Narrowed bbox immediately removes the outside-area charger even while delayed placeholder data still holds it.
  for (const available of [false, true]) {
    const narrowed = filterMapRows({
      inventory: [eastLive], current: [eastLive, insideLive],
      inventoryStale: false, currentStale: true, isSnapshotStale: () => false,
      inArea: st => inViewport(st, narrow), filters: { ...DEFAULT_FILTERS, available },
      showSaved: true, signedIn: true, savedIds,
    })
    expect(narrowed.map(st => st.id)).not.toContain('bcn-east')
  }
})
