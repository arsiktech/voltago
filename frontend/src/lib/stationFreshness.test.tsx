import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ChargersResponse, Station } from '../types'
import { chargerListingQueryOptions, chargersQueryKey, chargersQueryOptions, stationDetailsQueryOptions, TransportError } from './api'
import { DEFAULT_FILTERS, finderPrice, hasLiveStatus, hasVerifiedPrice, isRouteReady, passesFilters, priceText, priceUnit, responseHasMixedLiveAuthority, statusTrustSummary, tariffNotes, tariffWindow, tariffWindowText } from './format'
import { mapPinPreview, stationPrice } from './stationPresentation'
import { ensureFreshnessTracker, isChargersResponseStale, isStationDetailsStale, maskStaleChargersResponse, maskStaleStation, resolveTrustBannerFlags } from './stationFreshness'
import { chargingEstimate, exampleVehicle } from './vehicles'
import { SourceProvenance } from '../components/SourceProvenance'
import { DecisionPill } from '../components/DecisionPill'
import { StationConditions } from '../components/StationConditions'
import StationDetails from '../components/StationDetails'

vi.mock('../components/VehicleEstimate', () => ({ VehicleEstimate: () => null }))

const BBOX = { south: 39.42, west: -0.42, north: 39.52, east: -0.32 }
const mkClient = () => new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000, gcTime: Infinity } } })
const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body })

const st = (extra: Partial<Station> = {}): Station => ({
  id: 'v1', detail_snapshot: 's1', name: 'Ayuntamiento Charger', city: 'Valencia',
  lat: 39.47, lon: -0.377, lead: false, status: 'AVAILABLE', available: 2, total_evse: 2,
  price_min: 0, current_price_min: 0, is_free: true, is_cheap: true,
  connectors: [{ label: 'Type 2', type: 'Type 2', power_kw: 22, count: 2 }],
  connector_summary: { available: 2, busy: 0, total: 2, max_power_kw: 22 },
  verification: { live_verified: true, price_verified: true, location_verified: true, level: 'live' },
  decision: { level: 'go', label: 'Go now', reason: 'Free charging (€0.00/kWh) and 2 bays open.' },
  access: { level: 'customer', label: 'Customer parking', note: 'Customers only.' },
  parking: { paid: true, label: 'Paid parking', cost_hint: '€2/hour' },
  charge_claim: { type: 'free', source: 'Portal', url: 'https://example.org/v/1', price_min: 0, summary: 'Free charging for the first two hours.' },
  tariff_details: {
    source_url: 'https://example.org/v/t', text: 'Free charging for the first two hours, then €0.35/kWh',
    hour_eur: 1.5, minimum_eur: 2, components: [{ type: 'FLAT', price: 0.5, unit: 'session' }],
    conditions: ['First hour free', '€0.35/kWh after grace', 'Customers only', 'Check onsite signs'],
  },
  price_evidence: [{
    kind: 'repsol_network_tariff', source: 'Repsol', label: 'Repsol published tariff · station may differ',
    text: 'Normal €0.36/kWh', source_url: 'https://example.org/r', source_updated_at: '2026-10-20',
    fetched_at: '2026-10-20T12:00:00Z', price_per_kwh: 0.36, currency: 'EUR',
    rates: [{ kind: 'energy', label: 'normal', min: 0.36, max: null, from: false, unit: 'kWh', after_minutes: null }],
  }],
  pricing: [{ price: 0, valid_from: '08:00', valid_until: '20:00', is_free: true, is_currently_valid: true }],
  price_window_status: { label: 'Free 08:00–20:00', is_currently_within_standard: true, current_price_min: 0 },
  sources: [{ name: 'Portal', url: 'https://example.org/v/1', attribution: 'Ajuntament de València' }],
  insight: 'Free charging reported by municipal portal.',
  corroboration: { independent_sources: 2, tier: 'corroborated', families: ['municipal', 'official'] },
  ...extra,
})

const live = (stations: Station[], extra: Partial<ChargersResponse> = {}): ChargersResponse => ({
  stations, leads: [], cache: { stale: false, fresh_live_authority: true },
  meta: { coverage: { mode: 'standard', live_route_ready: stations.length } }, ...extra,
})
const dir = (leads: Station[]): ChargersResponse => ({
  stations: [], leads, cache: { stale: false, live_supported: false, fresh_live_authority: false },
  meta: { coverage: { mode: 'directory', lead_count: leads.length } },
})

describe('upstream freshness fail-closed core', () => {
  afterEach(() => { vi.unstubAllGlobals() })

  it('keeps cached Free and €0.40 queries fail-closed during 503 with zero extra fetches', async () => {
    const c = mkClient(), t = ensureFreshnessTracker(c)
    const freeQ = chargersQueryOptions({ filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, bbox: BBOX, overview: false })
    const capQ = chargersQueryOptions({ filters: { ...DEFAULT_FILTERS, maxPrice: 0.4 }, bbox: BBOX, overview: false })
    const allQ = chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: false })
    let fail = false
    const fn = vi.fn(async () => fail ? { ok: false, status: 503 } : ok(live([st(), st({ id: 'v2', price_min: 0.35, current_price_min: 0.35, is_free: false })])))
    vi.stubGlobal('fetch', fn)

    expect(isChargersResponseStale(t.getSnapshot(), 'live', await c.fetchQuery(freeQ))).toBe(false)
    expect(isChargersResponseStale(t.getSnapshot(), 'live', await c.fetchQuery(capQ))).toBe(false)
    fail = true
    await expect(c.fetchQuery(allQ)).rejects.toBeInstanceOf(TransportError)
    const revFree = await c.ensureQueryData(freeQ), revCap = await c.ensureQueryData(capQ)
    expect(fn).toHaveBeenCalledTimes(3)
    expect([isChargersResponseStale(t.getSnapshot(), 'live', revFree), isChargersResponseStale(t.getSnapshot(), 'live', revCap)]).toEqual([true, true])

    const masked = maskStaleChargersResponse(revFree)
    expect(masked.stations.filter((r) => passesFilters(r, { ...DEFAULT_FILTERS, maxPrice: 0 }, ''))).toEqual([])
    expect(masked.stations.filter((r) => passesFilters(r, { ...DEFAULT_FILTERS, maxPrice: 0.4 }, ''))).toEqual([])
    expect(masked.stations.every((r) => !isRouteReady(r) && mapPinPreview(r) === null)).toBe(true)

    fail = false
    await c.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: true, compact: true }))
    expect(t.getSnapshot().modes.live.outageVersion).toBeGreaterThan(0)
    expect(statusTrustSummary({ overview: false, sourceBackedOnly: true, isFetching: false, stale: true, mixedLive: false, updated: 'just now', liveReady: 0, leadCount: 0 }).label).toBe('Cached chargers · not live')
    t.dispose(); c.clear()
  })

  it('invalidates chargers, overview, station-details, and saved-chargers caches upon recovery', async () => {
    const c = mkClient(), t = ensureFreshnessTracker(c)
    const freeKey = chargersQueryKey({ filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, bbox: BBOX, overview: false })
    const ovKey = ['overview', 'mainland'] as const, savedKey = ['saved-chargers', 'v1'] as const
    const detailQ = stationDetailsQueryOptions('v1', 's1')
    const allLive = chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: false })
    let phase: 'ok' | '503' | 'stale' | 'rec' = 'ok'
    vi.stubGlobal('fetch', vi.fn(async (u: string) =>
      u.includes('/api/station') ? ok({ station: st(), snapshot: 's1' })
        : phase === '503' ? { ok: false, status: 503 }
        : phase === 'stale' ? ok(live([st()], { cache: { stale: true, live_failed: true } }))
        : ok(live([st({ detail_snapshot: phase === 'rec' ? 's2' : 's1' })])),
    ))

    const preFree = await c.fetchQuery(chargersQueryOptions({ filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, bbox: BBOX, overview: false }))
    await c.fetchQuery(detailQ)
    c.setQueryData(ovKey, dir([st({ lead: true })]))
    c.setQueryData(savedKey, { chargers: [st()] })

    phase = '503'
    await expect(c.fetchQuery(allLive)).rejects.toBeInstanceOf(TransportError)
    phase = 'stale'
    expect(isChargersResponseStale(t.getSnapshot(), 'live', await c.fetchQuery({ ...allLive, staleTime: 0 }))).toBe(true)
    expect(c.getQueryState(savedKey)?.isInvalidated).toBe(false)

    phase = 'rec'
    await c.fetchQuery({ ...allLive, staleTime: 0 })
    expect(t.getSnapshot().modes.live.outageVersion).toBe(0)
    expect(isChargersResponseStale(t.getSnapshot(), 'live', c.getQueryData(allLive.queryKey))).toBe(false)
    expect(c.getQueryState(allLive.queryKey)?.isInvalidated).toBe(false)
    for (const k of [freeKey, ovKey, detailQ.queryKey, savedKey]) expect(c.getQueryState(k)?.isInvalidated).toBe(true)
    expect(isChargersResponseStale(t.getSnapshot(), 'live', preFree)).toBe(true)
    t.dispose(); c.clear()
  })

  it('fails closed on 409 rotation across finder and cached-200 StationDetails reopen until new snapshot', async () => {
    const c = mkClient(), t = ensureFreshnessTracker(c)
    const ovQ = chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: true, compact: true })
    const detA = stationDetailsQueryOptions('a', 's1'), detB = stationDetailsQueryOptions('b', 's1')
    const savedKey = ['saved-chargers', 'a'] as const
    const a = st({ id: 'a', lead: true }), b = st({ id: 'b', lead: true })
    let rotated = false
    vi.stubGlobal('fetch', vi.fn(async (u: string) =>
      u.includes('id=a') ? ok({ station: a, snapshot: 's1' })
        : u.includes('id=b') ? { ok: false, status: 409 }
        : ok(dir([a, b].map((r) => ({ ...r, detail_snapshot: rotated ? 's2' : 's1' })))),
    ))

    const init = await c.fetchQuery(ovQ), cachedA = await c.fetchQuery(detA)
    c.setQueryData(savedKey, { chargers: [a] })
    await expect(c.fetchQuery(detB)).rejects.toMatchObject({ kind: 'http', status: 409 })
    expect([isChargersResponseStale(t.getSnapshot(), 'overview', init), isChargersResponseStale(t.getSnapshot(), 'live', init)]).toEqual([true, true])
    expect(isStationDetailsStale(t.getSnapshot(), a, cachedA, 's1')).toEqual({ stale: true, rotated: true })

    const html = renderToStaticMarkup(<QueryClientProvider client={c}><StationDetails st={a} /></QueryClientProvider>)
    expect(html).toContain('The catalogue has changed. Refresh chargers to load current source details.')
    for (const h of ['Free charging for the first two hours.', 'First hour free', 'Minimum charge €2.00', '€0.36']) expect(html).not.toContain(h)
    expect(html).toContain('Customers only')
    expect(html).toContain('https://example.org/v/1')

    expect(isChargersResponseStale(t.getSnapshot(), 'overview', await c.fetchQuery({ ...ovQ, staleTime: 0 }))).toBe(true)
    rotated = true
    await c.fetchQuery({ ...ovQ, staleTime: 0 })
    expect(t.getSnapshot().rotation.active).toBe(false)
    expect(isChargersResponseStale(t.getSnapshot(), 'overview', c.getQueryData(ovQ.queryKey))).toBe(false)
    expect(c.getQueryState(detA.queryKey)?.isInvalidated).toBe(true)
    expect(c.getQueryState(savedKey)?.isInvalidated).toBe(true)
    t.dispose(); c.clear()
  })

  it('fails closed on cached-200 StationDetails reopen during 503 and handles structurally shared recovery', async () => {
    const c = mkClient(), t = ensureFreshnessTracker(c)
    const ovQ = chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: true, compact: true })
    const capQ = chargersQueryOptions({ filters: { ...DEFAULT_FILTERS, maxPrice: 0.4 }, bbox: BBOX, overview: true, compact: true })
    const detQ = stationDetailsQueryOptions('s503', 's503')
    const base = st({ id: 's503', lead: true, detail_snapshot: 's503' })
    let failCap = false
    vi.stubGlobal('fetch', vi.fn(async (u: string) =>
      u.includes('/api/station') ? ok({ station: base, snapshot: 's503' })
        : failCap && u.includes('max_price=0.40') ? { ok: false, status: 503 } : ok(dir([base])),
    ))

    await c.fetchQuery(ovQ)
    const cached = await c.fetchQuery(detQ)
    failCap = true
    await expect(c.fetchQuery(capQ)).rejects.toBeInstanceOf(TransportError)
    expect(isStationDetailsStale(t.getSnapshot(), base, cached, 's503')).toEqual({ stale: true, rotated: false })
    const html = renderToStaticMarkup(<QueryClientProvider client={c}><StationDetails st={base} /></QueryClientProvider>)
    expect(html).not.toContain('Free charging for the first two hours.')
    expect(html).not.toContain('First hour free')
    expect(html).toContain('Customers only')

    failCap = false
    const before = c.getQueryData<ChargersResponse>(ovQ.queryKey)
    await c.fetchQuery({ ...ovQ, staleTime: 0 })
    const after = c.getQueryData<ChargersResponse>(ovQ.queryKey)
    expect(after).toBe(before)
    expect(isChargersResponseStale(t.getSnapshot(), 'overview', after)).toBe(false)
    expect(c.getQueryState(detQ.queryKey)?.isInvalidated).toBe(true)
    t.dispose(); c.clear()
  })

  it('masks tariff/free claims across popup, Details, SourceProvenance, EV estimate while keeping access/links', () => {
    const masked = maskStaleStation(st())
    expect([finderPrice(masked), priceText(masked), priceUnit(masked), hasVerifiedPrice(masked), hasLiveStatus(masked), isRouteReady(masked), mapPinPreview(masked), tariffWindow(masked), tariffWindowText(masked)])
      .toEqual([null, '—', '', false, false, false, null, null, null])
    expect(chargingEstimate(exampleVehicle('2026-10-20T12:00:00Z'), 80, masked, Date.parse('2026-10-20T12:05:00Z')).cost).toBeNull()
    expect(tariffNotes(masked)).toEqual(['Customers only', 'Check onsite signs'])
    expect(stationPrice(masked)).toEqual({ label: 'Charging price', value: 'Unknown', notes: ['Customers only', 'Check onsite signs'] })

    for (const html of [renderToStaticMarkup(<SourceProvenance st={masked} />), renderToStaticMarkup(<StationDetails st={{ ...masked, detail_snapshot: undefined }} />)]) {
      for (const h of ['Free charging for the first two hours.', 'First hour free', '€0.35/kWh', '€0.36', 'Minimum charge €2.00', 'Session fee €0.50', 'Charging time €1.50/hour', 'agree on price &amp; location']) expect(html).not.toContain(h)
      for (const k of ['Cached charging tariff hidden while data is stale.', 'Cached charging price claim hidden while data is stale.', 'Customers only', 'Check onsite signs', 'https://example.org/v/t', 'https://example.org/v/1', 'Ajuntament de València']) expect(html).toContain(k)
    }
    const cond = renderToStaticMarkup(<StationConditions st={masked} />)
    expect(cond).not.toContain('First hour free')
    expect(cond).toContain('Customers only')
    expect(cond).toContain('Paid parking')
  })

  it('preserves HTTP 200 per-row cache_stale flat rate (cached-ten) and isolates Saved-only failures', async () => {
    const c10: Station = {
      id: 'cached-ten', name: 'cached-ten', lat: 40.42, lon: -3.7, lead: true, cache_stale: true, price_min: 0.1,
      verification: { location_verified: true, price_verified: true, live_verified: false },
      tariff_details: { minimum_eur: 2, conditions: ['First hour free', 'Customers only'] },
      charge_claim: { summary: 'Flat rate €0.10/kWh', source: 'QA', url: 'https://example.org/c10' },
    }
    expect([finderPrice(c10), passesFilters(c10, { ...DEFAULT_FILTERS, maxPrice: 0.18 }, ''), hasLiveStatus(c10), mapPinPreview(c10)]).toEqual([0.1, true, false, null])
    expect(tariffNotes(c10)).toEqual(['Minimum charge €2.00', 'First hour free', 'Customers only'])
    expect(renderToStaticMarkup(<SourceProvenance st={c10} />)).toContain('Flat rate €0.10/kWh')

    const c = mkClient(), t = ensureFreshnessTracker(c)
    const liveQ = chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: false })
    vi.stubGlobal('fetch', vi.fn(async (u: string) => u.includes('/api/charger-listing') ? { ok: false, status: 503 } : ok(live([st()]))))
    const healthy = await c.fetchQuery(liveQ)
    await expect(c.fetchQuery(chargerListingQueryOptions(['m1']))).rejects.toBeInstanceOf(TransportError)
    await expect(c.fetchQuery({ queryKey: ['saved-chargers', ['m1']], queryFn: async () => { throw new TransportError('http', 503) } })).rejects.toBeInstanceOf(TransportError)
    await expect(c.fetchQuery({ ...chargersQueryOptions({ filters: { ...DEFAULT_FILTERS, maxPrice: 0.25 }, overview: false }), queryFn: async () => { throw new TransportError('cancelled') } })).rejects.toMatchObject({ kind: 'cancelled' })
    expect(t.getSnapshot().modes.live.outageVersion).toBe(0)
    expect(isChargersResponseStale(t.getSnapshot(), 'live', healthy)).toBe(false)
    t.dispose(); c.clear()
  })

  it('masks Spanish currency/rate patterns, sources[].evidence, source_details.notes, and DecisionPill labels/tooltips when price_stale', () => {
    const staleWithRealClaims = maskStaleStation(st({
      decision: { level: 'check', label: 'Cheap later', reason: 'Cheap with listed connectors, but no currently available bay is confirmed.' },
      source_details: {
        source_name: 'Canarias te recarga',
        source_url: 'https://example.org/v/info',
        notes: ['Canarias te recarga tariff: First hour free, then €2.00/hour', 'Access via north garage gate'],
      },
      tariff_details: {
        source_url: 'https://example.org/v/t',
        text: '0,35 €/h después de 2 horas',
        conditions: [
          '0 € para clientes', 'Mínimo 2 €', '0,35 €/h después de 2 horas', '2€ por hora',
          'Subscription rate required', 'Customers only', 'Check onsite signs',
        ],
      },
      sources: [
        { name: 'Endolla', url: 'https://example.org/s1', evidence: '€0.22/kWh applies only to normal charging in a B:SM car park during 00:00–07:59 with an eligible EcoVehicles or professional membership subscription; parking fees are separate.', attribution: 'Ajuntament de Barcelona', source_last_updated: '2026-10-20' },
        { name: 'Badajoz', url: 'https://example.org/s2', evidence: 'BOP 129/2024 sets €0.25/kWh at connectors at or below 22 kW; higher-power connectors do not qualify.' },
        { name: 'OSM', url: 'https://example.org/s3', evidence: 'OSM fee=no; charge=None; access=yes; operator=Lidl; capacity=2; sockets=Type 2' },
        { name: 'Lidl', url: 'https://example.org/s4', evidence: 'Lidl official free-while-shopping policy + charging directories; not live telemetry.' },
        { name: 'Registry', url: 'https://example.org/s5', evidence: 'Official location, address, access, connector and power facts.' },
      ],
    }))
    expect(tariffNotes(staleWithRealClaims)).toEqual(['Customers only', 'Check onsite signs'])
    const provHtml = renderToStaticMarkup(<SourceProvenance st={staleWithRealClaims} />)
    for (const leaked of ['0 € para clientes', 'Mínimo 2 €', '0,35 €/h', '2€ por hora', 'Subscription rate', '€0.22/kWh', 'BOP 129/2024', 'OSM fee=no', 'free-while-shopping', 'Canarias te recarga tariff', 'Cheap later', 'Cheap with listed connectors']) {
      expect(provHtml).not.toContain(leaked)
    }
    for (const kept of ['Customers only', 'Check onsite signs', 'Access via north garage gate', 'Official location, address, access, connector and power facts.', 'Ajuntament de Barcelona', '2026-10-20', 'https://example.org/s1', 'https://example.org/s3']) {
      expect(provHtml).toContain(kept)
    }

    const cheapLaterPill = renderToStaticMarkup(<DecisionPill st={staleWithRealClaims} />)
    expect(cheapLaterPill).toContain('Check first')
    expect(cheapLaterPill).not.toContain('Cheap later')
    expect(cheapLaterPill).not.toContain('Cheap with listed connectors')

    const paidLead = maskStaleStation(st({
      lead: true,
      decision: { level: 'lead', label: 'Paid', reason: 'Charging costs €0.45/kWh, above the €0.30/kWh free/cheap standard; confirm the price in the operator app.' },
    }))
    const paidPill = renderToStaticMarkup(<DecisionPill st={paidLead} />)
    expect(paidPill).toContain('Verify first')
    expect(paidPill).not.toContain('>Paid<')
    expect(paidPill).not.toContain('€0.45/kWh')

    // Non-tariff access pill reason and HTTP 200 cache_stale Paid pill stay intact.
    const accessVerify = maskStaleStation(st({ decision: { level: 'verify', label: 'Verify first', reason: 'Customers only during opening hours.' } }))
    expect(renderToStaticMarkup(<DecisionPill st={accessVerify} />)).toContain('Customers only during opening hours.')
    const c10Paid: Station = {
      id: 'c10-paid', name: 'c10-paid', lat: 40.42, lon: -3.7, lead: false, cache_stale: true, price_min: 0.45,
      decision: { level: 'lead', label: 'Paid', reason: 'Charging costs €0.45/kWh, above the €0.30/kWh free/cheap standard.' },
    }
    const c10Pill = renderToStaticMarkup(<DecisionPill st={c10Paid} />)
    expect(c10Pill).toContain('>Paid<')
    expect(c10Pill).toContain('Charging costs €0.45/kWh')
  })

  it('keeps mixed-live status banner active when cache.stale and cache.mixed_live are both true', async () => {
    const c = mkClient(), t = ensureFreshnessTracker(c)
    const mixedRes = live(
      [st(), st({ id: 'v-stale', cache_stale: true, verification: { live_verified: false, price_verified: true, location_verified: true, level: 'stale' } })],
      { cache: { stale: true, fresh_live_authority: true, mixed_live: true, live_failed: false } },
    )
    vi.stubGlobal('fetch', vi.fn(async () => ok(mixedRes)))
    const loaded = await c.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, bbox: BBOX, overview: false }))
    const upstreamStale = isChargersResponseStale(t.getSnapshot(), 'live', loaded)
    expect(upstreamStale).toBe(false)
    const responseMixedLive = !upstreamStale && responseHasMixedLiveAuthority(loaded)
    expect(responseMixedLive).toBe(true)

    const healthyMixed = resolveTrustBannerFlags({
      effectiveData: loaded, responseMixedLive, noLiveMatches: false,
      upstreamStale, modeHasOutage: false, liveFailed: false, hasVisibleCacheStaleRow: true,
    })
    expect(healthyMixed.mixedLive).toBe(true)
    expect(statusTrustSummary({
      overview: false, sourceBackedOnly: false, isFetching: false,
      ...healthyMixed, updated: 'just now', liveReady: 1, leadCount: 0,
    })).toEqual({
      label: 'Live source + cached evidence · updated just now',
      badge: '1 live · cached fallback',
    })

    // Filtered to only stale rows, during an outage, or offline must still fail closed to Cached chargers · not live.
    for (const override of [
      { noLiveMatches: true },
      { upstreamStale: true, modeHasOutage: true },
      { effectiveData: { ...loaded, cache: { ...loaded.cache, offline: true } } },
    ]) {
      const flags = resolveTrustBannerFlags({
        effectiveData: loaded, responseMixedLive, noLiveMatches: false,
        upstreamStale: false, modeHasOutage: false, liveFailed: false, hasVisibleCacheStaleRow: true,
        ...override,
      })
      expect(flags.mixedLive).toBe(false)
      expect(statusTrustSummary({
        overview: false, sourceBackedOnly: true, isFetching: false,
        ...flags, updated: 'just now', liveReady: 0, leadCount: 0,
      })).toEqual({ label: 'Cached chargers · not live', badge: 'Not live' })
    }
    t.dispose(); c.clear()
  })
})
