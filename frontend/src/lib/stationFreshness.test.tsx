import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup as render } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { Bbox, Station } from '../types'
import { chargersQueryKey, chargersQueryOptions, savedChargersQueryOptions, stationDetailsQueryOptions } from './api'
import { DEFAULT_FILTERS as DF, finderPrice, hasLiveStatus, hasVerifiedPrice, isRouteReady, passesFilters, priceText, priceUnit, tariffWindowText } from './format'
import { mapPinPreview, stationPrice } from './stationPresentation'
import { getFreshnessStore, isQueryInvalidatedByRotation, maskStaleStation, missingSavedLookupIds, projectFinderState } from './stationFreshness'
import { chargingEstimate, exampleVehicle } from './vehicles'
import { StationCard } from '../components/StationCard'
import { StationConditions } from '../components/StationConditions'
import StationDetails from '../components/StationDetails'

vi.mock('../components/VehicleEstimate', () => ({
  VehicleEstimate: ({ st }: { st: Station }) => {
    const c = chargingEstimate(exampleVehicle('2026-12-28T10:00:00Z'), 80, st, Date.parse('2026-12-28T10:00:00Z')).cost
    return <div>{c === null ? 'Charging cost: Unknown' : `Charging cost: ≈ €${c.toFixed(2)}`}</div>
  },
}))

const MAIN: Bbox = { south: 35.8, west: -9.6, north: 43.9, east: 3.4 }, BAL: Bbox = { south: 38.5, west: 1.1, north: 40.2, east: 4.4 }
const WIDE: Bbox = { south: 40.3, west: -3.85, north: 40.55, east: -3.55 }, NAR: Bbox = { south: 40.4, west: -3.74, north: 40.44, east: -3.68 }
const ver = (live: boolean) => ({ location_verified: true, price_verified: true, live_verified: live, level: live ? 'live' : 'official' })
const win = (p: number, label: string): Partial<Station> => ({
  price_min: p, current_price_min: p, is_free: p === 0,
  pricing: [{ price: p, valid_from: '08:00', valid_until: '22:00', is_currently_valid: true }],
  price_window_status: { label, is_currently_within_standard: true, current_price_min: p },
})
const flat = { pricing: undefined, price_window_status: undefined }
const mk = (x: Partial<Station> = {}): Station => ({
  id: 'st-1', name: 'Central', city: 'Madrid', lat: 40.417, lon: -3.704, lead: true, reliability: 'official',
  connectors: [{ type: 'Type 2', label: 'Type 2', power_kw: 22, count: 2 }], verification: ver(false),
  detail_snapshot: 'snap-1', ...win(0.34, '€0.34/kWh · 08:00–22:00'), ...x,
})
const mkL = (x: Partial<Station> = {}) => mk({ lead: false, available: 2, total_evse: 2, connector_summary: { available: 2, total: 2, max_power_kw: 22 }, verification: ver(true), decision: { level: 'go', label: 'Go now', reason: '2 bays' }, ...x })
const sv = (...xs: string[]) => xs.map((id) => ({ id, name: id, city: null })), ids = (rs: Station[]) => rs.map((r) => r.id)
const ok = (body: unknown) => ({ ok: true, json: async () => body }), flt = (x: Partial<typeof DF>) => ({ ...DF, ...x })
const has = (html: string, ...xs: string[]) => xs.map((s) => html.includes(s))

describe('stale masking', () => {
  it('suppresses all tariff shapes and keeps unconfirmed window copy', () => {
    const car = exampleVehicle('2026-12-28T10:00:00Z'), now = Date.parse('2026-12-28T10:00:00Z')
    const cases = [
      mk({ id: 'ff', price_min: 0, is_free: true, ...flat }), mk({ id: 'fp', price_min: 0.34, ...flat }), mk({ id: 'w' }),
      mk({ id: 'h', price_min: null, tariff_details: { hour_eur: 2, text: '€0.34/kWh' } }),
      mk({ id: 'p', price_min: null, tariff_details: { text: 'Free with a purchase' } }),
    ]
    for (const raw of cases) {
      const snap = JSON.stringify(raw), m = maskStaleStation(raw)
      expect([JSON.stringify(raw), finderPrice(m), priceText(m), priceUnit(m), hasVerifiedPrice(m), hasLiveStatus(m), isRouteReady(m), mapPinPreview(m), stationPrice(m).value, chargingEstimate(car, 80, m, now).cost]).toEqual([snap, null, '—', '', false, false, false, null, 'Unknown', null])
      expect([0, 0.4].map((maxPrice) => passesFilters(m, flt({ maxPrice }), '')).concat(passesFilters(m, flt({ available: true }), ''), passesFilters(m, DF, ''))).toEqual([false, false, false, true])
      expect(has(render(<StationCard st={m} animateIn={false} />), '>Unknown<', '>€0.34<', '>Free<')).toEqual([true, false, false])
    }
    const mw = maskStaleStation(cases[2]), exp = 'Price window unconfirmed: €0.34/kWh · 08:00–22:00'
    expect(tariffWindowText(mw)).toBe(exp)
    expect(render(<StationConditions st={mw} />)).toContain(exp)
  })

  it('preserves HTTP 200 cache_stale flat tariff without price_stale', () => {
    const c = mk({ id: 'c10', price_min: 0.1, cache_stale: true, ...flat })
    expect([finderPrice(c), passesFilters(c, flt({ maxPrice: 0.18 }), ''), hasVerifiedPrice(c), hasLiveStatus(c)]).toEqual([0.1, true, false, false])
  })
})

describe('upstream projection', () => {
  const freeIn = mkL({ id: 'm-f', ...win(0, 'Free · 00:00–23:59') }), paidIn = mk({ id: 'm-p', lat: 40.42, lon: -3.7 })
  const outer = mkL({ id: 'm-o', lat: 40.49, lon: -3.7, price_min: 0.25, current_price_min: 0.25 })
  const canary = mk({ id: 'c-f', city: 'Las Palmas', lat: 28.12, lon: -15.43, ...win(0, 'Free · 08:00–20:00') })
  const bal = mk({ id: 'b-1', city: 'Palma', lat: 39.57, lon: 2.65 })
  const base: Parameters<typeof projectFinderState>[0] = {
    effectiveData: { stations: [freeIn], leads: [paidIn] }, inventoryLeads: [paidIn], savedLookupStations: [canary],
    includeUnresolved: true, filters: DF, overview: false, originCoords: { lat: 40.417, lon: -3.704 },
    scope: { bbox: WIDE, excludeBalearics: false, balearicBbox: BAL }, showSaved: true, signedIn: true, newestFirst: true,
    globalStale: false, invalidatedSnapshots: new Set<string>(), saved: sv('c-f', 'm-f'),
  }
  const proj = (over: Partial<typeof base> = {}) => projectFinderState({ ...base, ...over })

  it('reuses in-area summaries and isolates outside-area Saved', () => {
    expect(missingSavedLookupIds({ signedIn: true, effectiveData: { stations: [freeIn], leads: [] }, inventoryLeads: [paidIn], scope: base.scope, saved: sv('m-f', 'm-p', 'c-f') })).toEqual(['c-f'])
    const s = proj({ savedLookupStations: [{ ...canary, lead: false, verification: ver(true) }] })
    expect([ids(s.saved.cards), s.saved.outsideAreaIds.has('c-f'), s.saved.outsideAreaIds.has('m-f'), s.saved.nonSelectableIds.has('c-f'), hasLiveStatus(s.saved.cards[0]), isRouteReady(s.saved.cards[0])]).toEqual([['c-f', 'm-f'], true, false, true, false, false])
    expect([ids(s.mapRows), ids(s.routeReadyRows), ids(s.listRows)]).toEqual([['m-f'], ['m-f'], ['m-f', 'm-p']])
    expect(ids(proj({ newestFirst: false, saved: sv('c-f', 'm-p', 'm-f') }).saved.cards)).toEqual(['m-f', 'm-p', 'c-f'])
  })

  it('keeps Mainland/Balearics exclusion and narrowed bbox scoping', () => {
    const b = proj({ overview: true, originCoords: null, scope: { bbox: MAIN, excludeBalearics: true, balearicBbox: BAL }, effectiveData: { stations: [], leads: [paidIn, bal] }, inventoryLeads: [paidIn, bal], savedLookupStations: [bal], saved: sv('b-1') })
    expect([ids(b.listRows), b.mapRows, b.saved.outsideAreaIds.has('b-1')]).toEqual([['m-p'], [], true])
    for (const available of [false, true]) {
      const n = proj({ showSaved: false, signedIn: false, saved: [], savedLookupStations: [], effectiveData: { stations: [outer], leads: [paidIn] }, inventoryLeads: [outer, paidIn], scope: { bbox: NAR, excludeBalearics: false, balearicBbox: BAL }, filters: flt({ available, maxPrice: 0.4 }) })
      const exp = available ? [] : ['m-p']
      expect([ids(n.listRows), ids(n.mapRows), n.routeReadyRows]).toEqual([exp, exp, []])
    }
  })

  it('fails closed uniformly on 503/409', () => {
    const u = proj({ globalStale: true })
    expect([u.isStale, u.routeReadyRows, u.mapRows.every((s) => mapPinPreview(s) === null && stationPrice(s).value === 'Unknown'), [...u.saved.cards, ...u.listRows].every((s) => stationPrice(s).value === 'Unknown')]).toEqual([true, [], true, true])
    for (const maxPrice of [0, 0.4]) {
      const c = proj({ globalStale: true, filters: flt({ maxPrice }) }), m = proj({ globalStale: true, showSaved: false, filters: flt({ maxPrice }) })
      expect([c.listRows, c.mapRows, c.routeReadyRows, c.saved.cards, c.saved.hasFilteredOut, m.listRows, m.mapRows, m.routeReadyRows]).toEqual([[], [], [], [], true, [], [], []])
    }
  })
})

describe('409 rotation & Details reopen', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('tracks 409 rotation until 200 recovery', async () => {
    let snap = 'snap-1', stStatus = 409
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const p = new URL(url, 'http://v.local').pathname
      if (p === '/api/chargers') return ok({ stations: [], leads: [mk({ detail_snapshot: snap })] })
      if (p === '/api/saved-chargers') return ok({ snapshot: snap, stations: [mk({ id: 'c1', detail_snapshot: snap })], leads: [] })
      return p === '/api/station' ? (stStatus === 409 ? { ok: false, status: 409 } : ok({ snapshot: snap, station: mk({ detail_snapshot: snap }) })) : { ok: false, status: 404 }
    }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), store = getFreshnessStore(client), off = store.subscribe(() => {})
    const q = { filters: DF, overview: true, compact: true, bbox: MAIN }, cO = chargersQueryOptions(q), sO = savedChargersQueryOptions(['c1'])
    const rot = (k: readonly unknown[]) => isQueryInvalidatedByRotation(client, store.getSnapshot(), k)
    await client.fetchQuery(cO); await client.fetchQuery(sO); expect(store.getSnapshot().invalidatedSnapshots.size).toBe(0)
    await expect(client.fetchQuery(stationDetailsQueryOptions('c1', 'snap-1'))).rejects.toMatchObject({ status: 409 })
    expect([store.getSnapshot().invalidatedSnapshots.has('snap-1'), rot(cO.queryKey), rot(sO.queryKey), rot(chargersQueryKey(q))]).toEqual([true, true, true, true])
    snap = 'snap-2'; stStatus = 200
    await client.refetchQueries({ queryKey: ['chargers'] }); await client.refetchQueries({ queryKey: ['saved-chargers'] })
    expect([rot(cO.queryKey), rot(sO.queryKey)]).toEqual([false, false])
    off(); client.clear()
  })

  it('refuses cached 200 Details on rotated snapshot or stale-masked station', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), st = mk({ id: 'r1', detail_snapshot: 's-rot', tariff_details: { text: '€0.34/kWh' } })
    client.setQueryData(['station-details', 'r1', 's-rot'], { ...st, charge_claim: { summary: 'Cached 200.' } })
    const off = getFreshnessStore(client).subscribe(() => {})
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409 })))
    await expect(client.fetchQuery(stationDetailsQueryOptions('other', 's-rot'))).rejects.toMatchObject({ status: 409 })
    const unk = 'Charging cost: Unknown', unc = 'Price window unconfirmed: €0.34/kWh · 08:00–22:00'
    expect(has(render(<QueryClientProvider client={client}><StationDetails st={st} /></QueryClientProvider>), unk, unc, 'Refresh chargers', 'Cached 200.')).toEqual([true, true, true, false])
    expect(has(render(<StationDetails st={maskStaleStation(mk({ id: 'r5', detail_snapshot: undefined, tariff_details: { text: '€0.34/kWh' } }))} />), unk, unc, '€0.34/kWh</p>')).toEqual([true, true, false])
    off(); client.clear()
  })
})
