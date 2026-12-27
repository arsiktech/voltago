import { afterEach, expect, it, vi } from 'vitest'
import { discoveryRows, readFinderView, saveFinderView, stationHitId } from './discovery'
import { DEFAULT_FILTERS } from './format'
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
