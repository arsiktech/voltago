import { renderToStaticMarkup } from 'react-dom/server'
import { CancelledError, QueryClient, QueryClientProvider, QueryObserver, onlineManager } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ChargersResponse, Station } from '../types'
import { chargersQueryKey, chargersQueryOptions, stationDetailsQueryOptions, TransportError } from './api'
import { DEFAULT_FILTERS, hasLiveStatus, hasVerifiedPrice, isParkingRisk, isRouteReady, passesFilters, privateAccess, statusTrustSummary } from './format'
import {
  createFreshnessStore,
  isCancelledQueryError,
  isFreshnessStaleForMode,
  isHealthyMixedLiveResponse,
  isQueryStaleForMode,
  isResponseGloballyStale,
  projectStationForStaleDisplay,
  projectStationRowForDisplay,
  STALE_FRESHNESS_MESSAGE,
} from './staleFreshness'
import { mapPinPreview, parkingText, stationPrice } from './stationPresentation'
import { chargingEstimate, exampleVehicle } from './vehicles'
import { StationCard } from '../components/StationCard'
import StationDetails from '../components/StationDetails'
import { StationConditions } from '../components/StationConditions'
import { SourceProvenance } from '../components/SourceProvenance'
import { DecisionPill } from '../components/DecisionPill'
import { VehicleEstimate } from '../components/VehicleEstimate'
import { VehicleContext } from '../hooks/useVehicleGarage'
import freeIntelligenceRaw from '../../../data/free_intelligence.json?raw'
import seedLeadsRaw from '../../../data/seed_leads.json?raw'

const FORBIDDEN_TARIFF_TOKEN_RE =
  /(?:€|£|\$|\beur\b|\/kwh|\/h\b|\bfree\b|\bgratis\b|gratu[iï]t|tarif|c[eè]ntim|\bpago\b|pagament|\bcheap\b|\bpaid\b|off-peak|m[ií]nimo|minimo|subscription|fee=no)/i

const HTML_ENTITIES: Record<string, string> = {
  '&amp;': '&',
  '&lt;': '<',
  '&gt;': '>',
  '&quot;': '"',
  '&#x27;': "'",
  '&#39;': "'",
}

function decodeEntities(text: string): string {
  return text.replace(/&(?:amp|lt|gt|quot|#x27|#39);/g, (entity) => HTML_ENTITIES[entity] ?? entity)
}

/** Extract visible text nodes plus every title and aria-label attribute from rendered markup. */
function extractVisibleAndAccessibleText(markup: string): {
  visibleText: string
  titles: string[]
  ariaLabels: string[]
} {
  const titles = [...markup.matchAll(/\btitle="([^"]*)"/g)].map((m) => decodeEntities(m[1]))
  const ariaLabels = [...markup.matchAll(/\baria-label="([^"]*)"/g)].map((m) => decodeEntities(m[1]))
  const visibleText = decodeEntities(
    markup
      .replace(/<svg\b[\s\S]*?<\/svg>/gi, ' ')
      .replace(/<[^>]+>/g, ' ')
      .replace(/\s+/g, ' ')
      .trim(),
  )
  return { visibleText, titles, ariaLabels }
}

function assertZeroTariffLeaks(markup: string, label: string): void {
  const { visibleText, titles, ariaLabels } = extractVisibleAndAccessibleText(markup)
  for (const [surface, content] of [
    ['visible text', visibleText],
    ...titles.map((t, i) => [`title[${i}]`, t] as const),
    ...ariaLabels.map((a, i) => [`aria-label[${i}]`, a] as const),
  ]) {
    const match = FORBIDDEN_TARIFF_TOKEN_RE.exec(content)
    expect(match, `${label} leaked ${match?.[0]} in ${surface}: "${content}"`).toBeNull()
  }
}

const freeIntelligence = JSON.parse(freeIntelligenceRaw) as { records: Station[] }
const seedLeads = JSON.parse(seedLeadsRaw) as Station[]
const ALL_REAL_STATIONS: Station[] = [...freeIntelligence.records, ...seedLeads]

describe('allowlist stale projection — all 167 real shipped stations', () => {
  it('loads all 167 real shipped stations from data/free_intelligence.json and data/seed_leads.json', () => {
    expect(freeIntelligence.records).toHaveLength(162)
    expect(seedLeads).toHaveLength(5)
    expect(ALL_REAL_STATIONS).toHaveLength(167)
  })

  it('leaks ZERO price/tariff/free-claim tokens across all 167 real stations in every rendered surface', () => {
    const client = new QueryClient()
    const vehicle = exampleVehicle('2026-10-20T10:00:00Z')
    const garageValue = {
      vehicle,
      target: 80,
      now: Date.parse('2026-10-20T10:00:00Z'),
      readingsUnavailable: false,
    } as unknown as React.ContextType<typeof VehicleContext>

    for (const rawStation of ALL_REAL_STATIONS) {
      const projected = projectStationForStaleDisplay(rawStation)
      const surfaces: Array<[string, string]> = [
        ['StationCard', renderToStaticMarkup(<StationCard st={projected} animateIn={false} signedIn saved={false} onSave={() => {}} />)],
        [
          'StationDetails',
          renderToStaticMarkup(
            <QueryClientProvider client={client}>
              <VehicleContext.Provider value={garageValue}>
                <StationDetails st={projected} />
              </VehicleContext.Provider>
            </QueryClientProvider>,
          ),
        ],
        ['StationConditions', renderToStaticMarkup(<StationConditions st={projected} />)],
        ['SourceProvenance', renderToStaticMarkup(<SourceProvenance st={projected} />)],
        ['DecisionPill', renderToStaticMarkup(<DecisionPill st={projected} />)],
        [
          'VehicleEstimate',
          renderToStaticMarkup(
            <VehicleContext.Provider value={garageValue}>
              <VehicleEstimate st={projected} />
            </VehicleContext.Provider>,
          ),
        ],
      ]

      for (const [component, markup] of surfaces) {
        assertZeroTariffLeaks(markup, `${rawStation.id} (${component})`)
      }

      // Every projected station displays neutral stale messaging and fails closed on price/live filters.
      expect(decodeEntities(surfaces[0][1])).toContain(STALE_FRESHNESS_MESSAGE)
      expect(surfaces[0][1]).toContain('Verify on site')
      expect(surfaces[0][1]).not.toContain('pill-go')
      expect(surfaces[4][1]).toContain('Verify on site')
      expect(surfaces[5][1]).toBe('')

      expect(hasLiveStatus(projected)).toBe(false)
      expect(isRouteReady(projected)).toBe(false)
      expect(hasVerifiedPrice(projected)).toBe(false)
      expect(mapPinPreview(projected)).toBeNull()
      expect(stationPrice(projected)).toEqual({ label: 'Charging price', value: 'Unavailable', notes: [] })
      expect(parkingText(projected)).toBe('Verify on site')
      // P1-3: Easy parking risk & private/customer access warnings remain identical online vs stale.
      expect(isParkingRisk(projected)).toBe(isParkingRisk(rawStation))
      expect(privateAccess(projected)).toEqual(privateAccess(rawStation))
      expect(passesFilters(projected, { ...DEFAULT_FILTERS, parking: true }, '')).toBe(
        passesFilters(rawStation, { ...DEFAULT_FILTERS, parking: true }, ''),
      )
      expect(passesFilters(projected, { ...DEFAULT_FILTERS, maxPrice: 0 }, '')).toBe(false)
      expect(passesFilters(projected, { ...DEFAULT_FILTERS, maxPrice: 0.5 }, '')).toBe(false)
      expect(passesFilters(projected, { ...DEFAULT_FILTERS, available: true }, '')).toBe(false)
      expect(chargingEstimate(vehicle, 80, projected, Date.parse('2026-10-20T10:00:00Z')).cost).toBeNull()
    }
    client.clear()
  })

  it('P1-3: preserves Easy parking exclusion on paid/metered stations and Customers only warning on retail/customer parking', () => {
    const estab = ALL_REAL_STATIONS.find((s) => s.parking?.kind === 'paid_or_metered' && /estabanell/i.test(s.name))
    const retail = ALL_REAL_STATIONS.find((s) => s.parking?.kind === 'retail_parking')
    const decathlon = ALL_REAL_STATIONS.find((s) => /decathlon/i.test(s.name) && /lleida/i.test(`${s.name} ${s.city || ''}`))
    expect(estab, 'expected Estabanell paid/metered record in shipped data').toBeDefined()
    expect(retail, 'expected retail_parking record in shipped data').toBeDefined()
    expect(decathlon, 'expected Decathlon Lleida record in shipped data').toBeDefined()

    const projectedEstab = projectStationForStaleDisplay(estab!)
    expect(isParkingRisk(projectedEstab)).toBe(true)
    expect(passesFilters(projectedEstab, { ...DEFAULT_FILTERS, parking: true }, '')).toBe(false)
    expect(projectedEstab.parking).toEqual({ kind: 'paid_or_metered', paid: true })
    expect(projectedEstab.parking?.note).toBeUndefined()
    expect(projectedEstab.parking_claim).toBeUndefined()

    const projectedRetail = projectStationForStaleDisplay(retail!)
    expect(privateAccess(projectedRetail)?.short).toBe('Customers only')
    const retailCardHtml = renderToStaticMarkup(<StationCard st={projectedRetail} animateIn={false} />)
    expect(retailCardHtml).toContain('Customers only')
    assertZeroTariffLeaks(retailCardHtml, 'retail_parking stale card')

    // Server enriches Decathlon Lleida with retail_parking at runtime; verify Customers only survives stale projection.
    const serverEnrichedDecathlon: Station = {
      ...decathlon!,
      parking: { kind: 'retail_parking', paid: false, label: 'Retail/customer parking', note: 'Free for shoppers' },
    }
    const projectedDecathlon = projectStationForStaleDisplay(serverEnrichedDecathlon)
    expect(privateAccess(projectedDecathlon)?.short).toBe('Customers only')
    const cardHtml = renderToStaticMarkup(<StationCard st={projectedDecathlon} animateIn={false} />)
    expect(cardHtml).toContain('Customers only')
    assertZeroTariffLeaks(cardHtml, 'Decathlon Lleida stale card')
  })

  it('P1-4: neutralizes adversarial embedded tariff/price/free/paid-parking claims in allowlisted fields', () => {
    const adversarial: Station = {
      id: 'adv:mercat',
      name: 'Mercat – Càrrega gratuïta',
      operator: 'Parking gratis 2 h',
      owner: { name: 'FreeCharge €0.10/kWh' },
      raw: { operator: 'Parking gratis 2 h' },
      city: 'Barcelona',
      address: 'Pl. del Mercat 1 (parking gratis)',
      lat: 41.39,
      lon: 2.17,
      lead: true,
      max_power_kw: 50,
      connector_labels: ['CCS2 €0.21/kWh', 'Free 22kW plug'],
      connectors: [
        {
          connector_id: 'free-port',
          label: 'CCS2 €0.21/kWh',
          type: 'CCS2 €0.21/kWh',
          power_kw: 50,
          count: 2,
          price: '€0.21/kWh',
        },
      ],
      source_url: 'https://example.com/station/mercat',
      primary_source: {
        name: 'Paid parking €3/h',
        url: 'https://example.com/station/mercat',
        kind: 'station_page',
        attribution: 'Paid parking €3/h',
      },
      sources: [
        {
          name: 'Paid parking €3/h',
          url: 'https://example.com/station/mercat',
          license: 'CC BY 4.0',
          attribution: 'Paid parking €3/h',
        },
        {
          name: 'Free note',
          url: 'https://example.com/station/mercat-2',
          license: 'CC BY 4.0',
          attribution: 'Complimentary charging for shoppers',
        },
        {
          name: 'QA source',
          url: 'https://example.com/source',
          license: 'CC BY 4.0',
          attribution: 'QA attribution',
        },
      ],
    }

    const projected = projectStationForStaleDisplay(adversarial)
    expect(projected.name).toBe('Mercat')
    expect(projected.operator).toBeUndefined()
    expect(projected.owner).toBeUndefined()
    expect(projected.raw).toBeUndefined()
    expect(projected.address).toBe('Pl. del Mercat 1')
    expect(projected.connector_labels).toEqual(['CCS2'])
    expect(projected.connectors).toEqual([{ type: 'CCS2', label: 'CCS2', power_kw: 50, count: 2 }])
    expect(projected.sources?.[0]?.attribution).toBeUndefined()
    expect(projected.sources?.[1]?.attribution).toBeUndefined()
    expect(projected.sources?.[2]?.attribution).toBe('QA attribution')

    // Name composed solely of tariff/paid-parking prose falls back to neutral "Charging station".
    const purelyTariff = projectStationForStaleDisplay({
      ...adversarial,
      id: 'adv:empty-name',
      name: 'Paid parking €3/h',
    })
    expect(purelyTariff.name).toBe('Charging station')

    const surfaces: Array<[string, string]> = [
      ['StationCard', renderToStaticMarkup(<StationCard st={projected} animateIn={false} />)],
      ['StationDetails', renderToStaticMarkup(<StationDetails st={projected} />)],
      ['StationConditions', renderToStaticMarkup(<StationConditions st={projected} />)],
      ['SourceProvenance', renderToStaticMarkup(<SourceProvenance st={projected} />)],
      ['DecisionPill', renderToStaticMarkup(<DecisionPill st={projected} />)],
    ]
    for (const [component, markup] of surfaces) {
      assertZeroTariffLeaks(markup, `adversarial (${component})`)
      expect(markup).not.toContain('Parking gratis 2 h')
      expect(markup).not.toContain('Paid parking')
      expect(markup).not.toContain('Complimentary')
      expect(markup).not.toContain('free-port')
      expect(markup).not.toContain('€0.21')
      expect(markup).not.toContain('€3/h')
    }
    expect(surfaces[0][1]).toContain('Mercat')
    expect(surfaces[0][1]).toContain('2 × CCS2 · 50 kW')
    expect(surfaces[1][1]).toContain('Attribution: QA attribution')
  })

  it('P1-5: projects explicitly stale leads (lead: true, cache_stale: true) inside healthy mixed_live responses', () => {
    const freshLive: Station = {
      id: 'live-fresh',
      name: 'Fresh Live Station',
      lat: 39.47,
      lon: -0.37,
      lead: false,
      cache_stale: false,
      price_min: 0.25,
      available: 1,
      total_evse: 2,
      verification: { live_verified: true, price_verified: true, level: 'live' },
      decision: { level: 'go', label: 'Go now', reason: 'Live bay free' },
    }
    const staleLead: Station = {
      id: 'lead-stale-free',
      name: 'Stale Free Lead',
      lat: 39.48,
      lon: -0.38,
      lead: true,
      cache_stale: true,
      price_min: 0,
      is_free: true,
      verification: { price_verified: true, location_verified: true, level: 'directory' },
      decision: { level: 'check', label: 'Check first', reason: 'Reported free' },
    }
    const staleLive: Station = {
      ...freshLive,
      id: 'live-stale-free',
      cache_stale: true,
      price_min: 0,
      is_free: true,
    }

    const projectedFresh = projectStationRowForDisplay(freshLive, false)
    const projectedLead = projectStationRowForDisplay(staleLead, false)
    const projectedStaleLive = projectStationRowForDisplay(staleLive, false)

    // Fresh live stays intact while BOTH stale lead and stale live fail closed.
    expect(projectedFresh.stale_projected).toBeUndefined()
    expect(stationPrice(projectedFresh).value).toBe('€0.25 /kWh')
    expect(projectedLead.stale_projected).toBe(true)
    expect(stationPrice(projectedLead)).toEqual({ label: 'Charging price', value: 'Unavailable', notes: [] })
    expect(passesFilters(projectedLead, { ...DEFAULT_FILTERS, maxPrice: 0 }, '')).toBe(false)
    expect(passesFilters(projectedLead, { ...DEFAULT_FILTERS, maxPrice: 0.18 }, '')).toBe(false)
    expect(mapPinPreview(projectedLead)).toBeNull()
    expect(projectedStaleLive.stale_projected).toBe(true)
    expect(passesFilters(projectedStaleLive, { ...DEFAULT_FILTERS, maxPrice: 0 }, '')).toBe(false)
  })

  it('strips multilingual tariff prose from every free-text field while keeping structural allowlisted facts', () => {
    const rich: Station = {
      id: 'bcn:multilingual',
      name: 'Estació Diagonal Nord',
      operator: 'Endolla',
      city: 'Barcelona',
      address: 'Av. Diagonal 211',
      lat: 41.403,
      lon: 2.191,
      distance_km: 1.4,
      drive_eta_min_est: 5,
      lead: false,
      status: 'AVAILABLE',
      available: 2,
      total_evse: 4,
      max_power_kw: 50,
      fast: true,
      tesla_ok: true,
      price_min: 0,
      price_max: 0.22,
      price_currency: 'EUR',
      current_price_min: 0,
      price_label: 'Now Free · 00:00–08:00',
      is_free: true,
      is_cheap: true,
      free_condition: 'Gratuït amb subscripció EcoVehicles',
      connector_labels: ['CCS2', 'Type 2'],
      connectors: [
        {
          connector_id: 'c-1',
          label: 'CCS2',
          type: 'CCS2',
          status: 'AVAILABLE',
          power_kw: 50,
          count: 2,
          price: '€0.22/kWh',
          is_free: true,
          tariff_text: '22 cèntims/kWh, tarifes de pagament nocturnes',
          source_url: 'https://endolla.barcelona/ca/modalitats-de-pagament',
        },
      ],
      connector_summary: { available: 2, busy: 1, out_of_service: 1, total: 4, max_power_kw: 50 },
      verification: { live_verified: true, price_verified: true, location_verified: true, note: 'Low-cost tariff verified.' },
      decision: { level: 'go', label: 'Go now · Free', reason: 'Paid charging is free off-peak (€0.00/kWh).' },
      parking: { kind: 'paid_or_metered', paid: true, label: 'Paid parking', cost_hint: '€2/h', note: 'Aparcamiento de pago, mínimo €1.50' },
      parking_claim: { summary: 'Car park paid €2.50/h, gratis primera hora', cost_hint: '€2.50/h' },
      charge_claim: { source: 'Endolla official conditional tariff', summary: '€0.22/kWh subscription rate', url: 'https://endolla.barcelona/ca/modalitats-de-pagament' },
      claim_conflict: { summary: 'Free charging conflicts with paid parking €3/h' },
      tariff_details: { text: 'Gratuït / €0.22/kWh', hour_eur: 2, minimum_eur: 1.5, conditions: ['Subscription required'] },
      price_evidence: [{
        kind: 'repsol_network_tariff',
        source: 'Repsol',
        label: 'Tarifa',
        text: '€0.39/kWh',
        source_url: 'https://www.repsol.es/charging/tariffs',
        source_updated_at: '2026-01-01',
        fetched_at: '2026-10-20',
        price_per_kwh: 0.39,
        currency: 'EUR',
      }],
      access: { level: 'restricted', label: 'Free for members', note: 'Parking context indicates free-parking access.' },
      insight: 'OSM fee=no; low-cost paid charging $0.30 £0.25',
      source_details: {
        source_name: 'Endolla tarifes',
        source_url: 'https://endolla.barcelona/ca/modalitats-de-pagament',
        description: 'Càrrega gratuïta de nit, tarifes 22 cèntims.',
        access: 'De pago en horario comercial, gratis clientes.',
        opening_hours: 'Free 24/7',
        notes: ['Tarifa mínima 2 EUR', 'Paid charging after 1h'],
      },
      primary_source: {
        name: 'Endolla official conditional tariff',
        url: 'https://endolla.barcelona/ca/modalitats-de-pagament',
        evidence: 'gratuït / tarifes / cèntims',
        kind: 'station_page',
      },
      sources: [
        {
          name: 'Endolla official conditional tariff',
          url: 'https://endolla.barcelona/ca/modalitats-de-pagament',
          evidence: 'Tarifes 22 cèntims, de pagament, de pago, paid charging, low-cost',
          attribution: 'Ajuntament de Barcelona / Endolla',
          license: 'CC BY 4.0',
          license_url: 'https://creativecommons.org/licenses/by/4.0/',
          transformation: 'No missing tariff is inferred to be free.',
        },
      ],
      navigation: { google: 'https://www.google.com/maps/search/?api=1&query=41.403,2.191' },
      corroboration: { independent_sources: 3, tier: 'strongly_corroborated', families: ['official', 'directory'] },
    }

    const projected = projectStationForStaleDisplay(rich)
    const cardHtml = renderToStaticMarkup(<StationCard st={projected} animateIn={false} signedIn saved onSave={() => {}} />)
    const detailsHtml = renderToStaticMarkup(<StationDetails st={projected} />)

    assertZeroTariffLeaks(cardHtml, 'multilingual card')
    assertZeroTariffLeaks(detailsHtml, 'multilingual details')

    // Structural non-tariff fields remain intact.
    expect(projected.id).toBe('bcn:multilingual')
    expect(projected.name).toBe('Estació Diagonal Nord')
    expect(projected.operator).toBe('Endolla')
    expect(projected.address).toBe('Av. Diagonal 211')
    expect(projected.city).toBe('Barcelona')
    expect(projected.lat).toBe(41.403)
    expect(projected.lon).toBe(2.191)
    expect(projected.distance_km).toBe(1.4)
    expect(projected.max_power_kw).toBe(50)
    expect(projected.connectors?.[0]).toEqual({
      label: 'CCS2',
      type: 'CCS2',
      power_kw: 50,
      count: 2,
      source_url: 'https://endolla.barcelona/ca/modalitats-de-pagament',
    })
    expect(cardHtml).toContain('Endolla · Estació Diagonal Nord')
    expect(cardHtml).toContain('Av. Diagonal 211')
    expect(cardHtml).toContain('2 × CCS2 · 50 kW')
    expect(cardHtml).toContain('Open in Maps')
    expect(cardHtml).toContain('data-save-charger="bcn:multilingual"')
    expect(detailsHtml).toContain('Attribution: Ajuntament de Barcelona / Endolla')
    expect(detailsHtml).toContain('CC BY 4.0')
    expect(detailsHtml).not.toContain('Port c-1')
    expect(detailsHtml).not.toContain('agree on price')
  })
})

function healthyResponse(overrides: Partial<ChargersResponse> = {}): ChargersResponse {
  return {
    stations: [
      {
        id: 'live-1',
        name: 'Fresh Charger',
        lat: 39.47,
        lon: -0.377,
        lead: false,
        price_min: 0,
        is_free: true,
        available: 2,
        total_evse: 2,
        status: 'AVAILABLE',
        verification: { live_verified: true, price_verified: true, level: 'live' },
        decision: { level: 'go', label: 'Go now', reason: '2 free bays available' },
      },
    ],
    leads: [],
    cache: { hit: false, stale: false, fresh_live_authority: true },
    ...overrides,
  }
}

describe('freshness store — outage, offline, mixed_live, cancellation & recovery hygiene', () => {
  afterEach(() => {
    onlineManager.setOnline(true)
    vi.unstubAllGlobals()
  })

  it.each([409, 503])('masks cached data on HTTP %s outage and clears only after fresh 200 recovery', async (status) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const key = chargersQueryKey({ filters: DEFAULT_FILTERS, overview: true, compact: true })

    // 1) Initial healthy 200.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => healthyResponse({ stations: [], leads: [{ id: 'l1', name: 'Lead', lat: 40, lon: -3, lead: true, price_min: 0, is_free: true }], cache: { hit: false } }) })))
    await client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }))
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(false)

    // 2) Refetch fails with HTTP 409 / 503.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status })))
    await expect(client.fetchQuery({ ...chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }), staleTime: 0 }))
      .rejects.toMatchObject({ kind: 'http', status })
    expect(store.getSnapshot().outageModes.has('overview')).toBe(true)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(true)
    expect(client.getQueryData(key)).toBeDefined()

    // 3) Recovery with fresh 200 clears the outage.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => healthyResponse({ stations: [], leads: [{ id: 'l1', name: 'Lead', lat: 40, lon: -3, lead: true }], cache: { hit: false } }) })))
    await client.fetchQuery({ ...chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }), staleTime: 0 })
    expect(store.getSnapshot().outageModes.has('overview')).toBe(false)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(false)

    store.destroy()
    client.clear()
  })

  it('guards against 30s staleTime cached filter revisits resurrecting pre-outage Free/Go-now prices during active outage', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const freeQuery = { filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, overview: false }
    const capQuery = { filters: { ...DEFAULT_FILTERS, maxPrice: 0.3 }, overview: false }

    // Prime the Free filter cache with a healthy 200 response (30s staleTime).
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => healthyResponse() })))
    await client.fetchQuery(chargersQueryOptions(freeQuery))
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'live')).toBe(false)

    // Switch to a different price cap whose fetch fails with 503.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503 })))
    await expect(client.fetchQuery(chargersQueryOptions(capQuery))).rejects.toMatchObject({ kind: 'http', status: 503 })
    expect(store.getSnapshot().outageModes.has('live')).toBe(true)

    // Revisit the cached Free filter within 30s staleTime (isPlaceholderData === false, no network call).
    const observer = new QueryObserver(client, chargersQueryOptions(freeQuery))
    const result = observer.getCurrentResult()
    expect(result.isPlaceholderData).toBe(false)
    expect(result.isError).toBe(false)
    expect(result.data?.stations[0].is_free).toBe(true)

    // Freshness boundary stays stale for live mode, so projection strips Free & Go now.
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'live', result.data)).toBe(true)
    const projected = projectStationForStaleDisplay(result.data!.stations[0])
    expect(passesFilters(projected, freeQuery.filters, '')).toBe(false)
    expect(isRouteReady(projected)).toBe(false)
    expect(stationPrice(projected).value).toBe('Unavailable')

    observer.destroy()
    store.destroy()
    client.clear()
  })

  it('immediately masks open StationDetails on browser offline before refetch, and restores only after online + fresh 200', async () => {
    // refetchOnMount: false models an already-mounted open StationDetails whose deferred
    // /api/station fetch has already resolved in cache before the browser goes offline.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnMount: false } } })
    const store = createFreshnessStore(client)
    const snapshot = 'a'.repeat(64)
    const summaryStation: Station = {
      id: 'detail-1',
      name: 'BSM Plaza',
      lat: 41.39,
      lon: 2.17,
      lead: true,
      detail_snapshot: snapshot,
      price_min: 0.22,
      verification: { price_verified: true, location_verified: true },
      connectors: [{ type: 'CCS2', label: 'CCS2', power_kw: 50, count: 2 }],
      sources: [{ name: 'Endolla', url: 'https://endolla.barcelona/ca/modalitats-de-pagament', attribution: 'Endolla' }],
    }
    const fullDetail: Station = {
      ...summaryStation,
      charge_claim: { summary: '€0.22/kWh official rate', source: 'Endolla tariff' },
      tariff_details: { text: '€0.22/kWh, minimum €1.00', minimum_eur: 1 },
      parking: { paid: true, label: 'Paid parking', note: '€3/h garage tariff' },
    }

    // Prime overview + open deferred StationDetails while online.
    const fetchMock = vi.fn(async (url: string) => {
      if (url.startsWith('/api/station')) {
        return { ok: true, status: 200, json: async () => ({ station: fullDetail, snapshot }) }
      }
      return { ok: true, status: 200, json: async () => ({ stations: [], leads: [summaryStation], cache: { hit: false } }) }
    })
    vi.stubGlobal('fetch', fetchMock)

    await client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }))
    await client.fetchQuery(stationDetailsQueryOptions(summaryStation.id, snapshot))

    const vehicle = exampleVehicle('2026-10-20T10:00:00Z')
    const garageValue = {
      vehicle,
      target: 80,
      now: Date.parse('2026-10-20T10:00:00Z'),
      readingsUnavailable: false,
    } as unknown as React.ContextType<typeof VehicleContext>

    const onlineDetailsHtml = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <VehicleContext.Provider value={garageValue}>
          <StationDetails st={summaryStation} />
        </VehicleContext.Provider>
      </QueryClientProvider>,
    )
    expect(onlineDetailsHtml).toContain('€0.22/kWh official rate')
    expect(onlineDetailsHtml).toContain('Minimum charge €1.00')
    expect(onlineDetailsHtml).toContain('≈ €3.30')

    // Go offline via onlineManager (no /api/chargers refetch occurs yet).
    const callsBeforeOffline = fetchMock.mock.calls.length
    const events: boolean[] = []
    const unsub = store.subscribe(() => events.push(store.getSnapshot().offline))
    onlineManager.setOnline(false)

    expect(events).toEqual([true])
    expect(fetchMock.mock.calls.length).toBe(callsBeforeOffline)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(true)

    // Even though deferred query.data is already in cache, open StationDetails masks immediately.
    const projectedStation = projectStationForStaleDisplay(summaryStation)
    const offlineDetailsHtml = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <VehicleContext.Provider value={garageValue}>
          <StationDetails st={projectedStation} />
        </VehicleContext.Provider>
      </QueryClientProvider>,
    )
    assertZeroTariffLeaks(offlineDetailsHtml, 'open StationDetails on offline transition')
    expect(decodeEntities(offlineDetailsHtml)).toContain(STALE_FRESHNESS_MESSAGE)
    expect(offlineDetailsHtml).toContain('Attribution: Ajuntament de Barcelona / Endolla')
    expect(offlineDetailsHtml).not.toContain('≈ €3.30')

    // Return online: stays stale until a fresh 200 response completes!
    onlineManager.setOnline(true)
    expect(store.getSnapshot().offline).toBe(false)
    expect(store.getSnapshot().awaitingOnlineRecovery).toBe(true)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(true)

    // Receiving a fresh 200 clears awaitingOnlineRecovery and restores normal display.
    await client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }))
    expect(store.getSnapshot().awaitingOnlineRecovery).toBe(false)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(false)

    unsub()
    store.destroy()
    client.clear()
  })

  it('preserves healthy mixed_live responses (cache.stale + mixed_live + fresh_live_authority) without tripping global outage', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const mixedPayload: ChargersResponse = {
      stations: [
        {
          id: 'fresh-gaia',
          name: 'Gaia Live',
          lat: 39.47,
          lon: -0.37,
          lead: false,
          cache_stale: false,
          price_min: 0.19,
          available: 1,
          total_evse: 2,
          verification: { live_verified: true, price_verified: true, level: 'live' },
          decision: { level: 'go', label: 'Go now', reason: 'Live bay free' },
        },
        {
          id: 'stale-mapareve',
          name: 'MapaREVE Cached',
          lat: 39.48,
          lon: -0.38,
          lead: false,
          cache_stale: true,
          price_min: 0,
          is_free: true,
          verification: { live_verified: true, price_verified: true, level: 'live' },
        },
      ],
      leads: [],
      cache: { hit: true, stale: true, fresh_live_authority: true, mixed_live: true },
    }

    expect(isHealthyMixedLiveResponse(mixedPayload)).toBe(true)
    expect(isResponseGloballyStale(mixedPayload)).toBe(false)

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => mixedPayload })))
    const response = await client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: false }))

    expect(store.getSnapshot().outageModes.size).toBe(0)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'live', response)).toBe(false)
    expect(isRouteReady(response.stations[0])).toBe(true)
    expect(statusTrustSummary({
      overview: false,
      sourceBackedOnly: false,
      isFetching: false,
      stale: true,
      mixedLive: true,
      updated: 'just now',
      liveReady: 1,
      leadCount: 0,
    })).toEqual({
      label: 'Live source + cached evidence · updated just now',
      badge: '1 live · cached fallback',
    })

    // Per-row stale fallback row in mixed_live still projects cleanly.
    const projectedFallback = projectStationForStaleDisplay(response.stations[1])
    expect(stationPrice(projectedFallback).value).toBe('Unavailable')
    expect(isRouteReady(projectedFallback)).toBe(false)

    store.destroy()
    client.clear()
  })

  it('ignores cancelled/aborted requests (both TransportError("cancelled") and TanStack isCancelledError)', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)

    expect(isCancelledQueryError(new TransportError('cancelled'))).toBe(true)
    expect(isCancelledQueryError(new CancelledError())).toBe(true)
    expect(isCancelledQueryError(new TransportError('timeout'))).toBe(false)
    expect(isCancelledQueryError(new TransportError('http', 503))).toBe(false)

    // 1) TransportError('cancelled') from AbortSignal must not trip outage.
    vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    })))
    const options = chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: false })
    const observer = new QueryObserver(client, options)
    const unsub = observer.subscribe(() => {})
    unsub() // aborts in-flight fetch -> TransportError('cancelled')
    await Promise.resolve()
    expect(store.getSnapshot().outageModes.size).toBe(0)

    // 2) Direct TanStack CancelledError action must not trip outage.
    const liveKey = chargersQueryKey({ filters: DEFAULT_FILTERS, overview: false, bbox: { south: 39, west: -1, north: 40, east: 0 } })
    await expect(client.fetchQuery({
      queryKey: liveKey,
      queryFn: async () => { throw new CancelledError() },
    })).rejects.toBeInstanceOf(CancelledError)
    expect(store.getSnapshot().outageModes.size).toBe(0)

    store.destroy()
    client.clear()
  })

  it('invalidates saved-chargers alongside chargers and overview queries upon outage recovery', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
    const store = createFreshnessStore(client)

    // Seed pre-outage cached queries: saved-chargers, overview, and an alternate chargers filter.
    client.setQueryData(['saved-chargers', 'all'], { stations: [{ id: 'saved-1', price_min: 0 }] })
    client.setQueryData(['overview', 'summary'], { leads: [{ id: 'ov-1', price_min: 0 }] })
    const altChargersKey = chargersQueryKey({ filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, overview: true, compact: true })
    client.setQueryData(altChargersKey, { stations: [], leads: [{ id: 'free-1', price_min: 0 }] })

    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')

    // Trigger an overview outage (503).
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503 })))
    await expect(client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true })))
      .rejects.toMatchObject({ kind: 'http', status: 503 })
    expect(store.getSnapshot().outageModes.has('overview')).toBe(true)

    // Recover with a fresh 200 response.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ stations: [], leads: [], cache: { hit: false } }) })))
    await client.fetchQuery({ ...chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: true, compact: true }), staleTime: 0 })

    expect(store.getSnapshot().outageModes.has('overview')).toBe(false)
    expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['saved-chargers'] }))
    expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['overview'] }))
    expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['chargers'] }))
    expect(client.getQueryState(['saved-chargers', 'all'])?.isInvalidated).toBe(true)
    expect(client.getQueryState(['overview', 'summary'])?.isInvalidated).toBe(true)
    expect(client.getQueryState(altChargersKey)?.isInvalidated).toBe(true)

    store.destroy()
    client.clear()
  })

  it('scans already-errored queries on store initialization so mount order cannot miss a prior failure', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503 })))

    // Fail BEFORE creating the freshness store.
    await expect(client.fetchQuery(chargersQueryOptions({ filters: DEFAULT_FILTERS, overview: false })))
      .rejects.toMatchObject({ kind: 'http', status: 503 })

    // Also fail a station-details query with 409 BEFORE creating the store.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409 })))
    await expect(client.fetchQuery(stationDetailsQueryOptions('st-1', 'snap-old')))
      .rejects.toMatchObject({ kind: 'http', status: 409 })

    // Store mounted AFTER failures immediately sees both states.
    const store = createFreshnessStore(client)
    expect(store.getSnapshot().outageModes.has('live')).toBe(true)
    expect(store.getSnapshot().snapshotInvalidated).toBe(true)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'live')).toBe(true)
    expect(isFreshnessStaleForMode(store.getSnapshot(), 'overview')).toBe(true)

    store.destroy()
    client.clear()
  })

  it('P1-1A: keeps pre-outage Free cache masked across No-limit recovery until Free itself gets a fresh post-recovery 200', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const freeArgs = { filters: { ...DEFAULT_FILTERS, maxPrice: 0 }, overview: false }
    const freeFastArgs = { filters: { ...DEFAULT_FILTERS, maxPrice: 0, fast: true }, overview: false }
    const allArgs = { filters: DEFAULT_FILTERS, overview: false }
    const overviewArgs = { filters: DEFAULT_FILTERS, overview: true, compact: true }
    const freeKey = chargersQueryKey(freeArgs)
    const allKey = chargersQueryKey(allArgs)

    // 1) Prime Free with a live Free / Go now response.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => healthyResponse() })))
    await client.fetchQuery(chargersQueryOptions(freeArgs))
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', freeKey)).toBe(false)

    // 2) Enable Fast -> 503 outage in live mode.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503 })))
    await expect(client.fetchQuery(chargersQueryOptions(freeFastArgs))).rejects.toMatchObject({ kind: 'http', status: 503 })
    expect(store.getSnapshot().outageModes.has('live')).toBe(true)

    // Unrelated overview 200 must NEVER clear live outage or lower live watermark.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ stations: [], leads: [], cache: { hit: false } }) })))
    await client.fetchQuery(chargersQueryOptions(overviewArgs))
    expect(store.getSnapshot().outageModes.has('live')).toBe(true)
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', freeKey)).toBe(true)

    // 3) Clear Free and refresh No limit with €0.55 (200) -> clears global live outage for allKey only.
    const paidResponse = healthyResponse({
      stations: [{ ...healthyResponse().stations[0], id: 'paid-1', price_min: 0.55, is_free: false }],
    })
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => paidResponse })))
    await client.fetchQuery(chargersQueryOptions(allArgs))
    expect(store.getSnapshot().outageModes.has('live')).toBe(false)
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', allKey, paidResponse)).toBe(false)

    // 4) Revisit cached pre-outage Free query while its refetch has NOT completed yet.
    const freeState = client.getQueryState(freeKey)
    expect(freeState?.isInvalidated).toBe(true)
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', freeKey, freeState?.data as ChargersResponse, {
      dataUpdatedAt: freeState?.dataUpdatedAt,
      isPlaceholderData: false,
    })).toBe(true)

    // 5) Once Free itself completes a post-recovery 200, it unmasks cleanly.
    const emptyFree: ChargersResponse = { stations: [], leads: [], cache: { hit: false, stale: false, fresh_live_authority: true } }
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => emptyFree })))
    await client.fetchQuery({ ...chargersQueryOptions(freeArgs), staleTime: 0 })
    const refreshedFreeState = client.getQueryState(freeKey)
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', freeKey, emptyFree, {
      dataUpdatedAt: refreshedFreeState?.dataUpdatedAt,
      isPlaceholderData: false,
    })).toBe(false)

    store.destroy()
    client.clear()
  })

  it('P1-1B: keeps pre-409 overview query stale even after an unrelated overview 200 succeeds', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const mainlandArgs = { filters: DEFAULT_FILTERS, overview: true, compact: true, bbox: { south: 36, west: -9.5, north: 43.8, east: 3.4 } }
    const balearicArgs = { filters: DEFAULT_FILTERS, overview: true, compact: true, bbox: { south: 38.6, west: 1.1, north: 40.2, east: 4.4 } }
    const mainlandKey = chargersQueryKey(mainlandArgs)
    const balearicKey = chargersQueryKey(balearicArgs)

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ stations: [], leads: [{ id: 'm-1', name: 'Mainland Free', lat: 40, lon: -3, lead: true, price_min: 0, is_free: true }], cache: { hit: false } }) })))
    await client.fetchQuery(chargersQueryOptions(mainlandArgs))
    expect(isQueryStaleForMode(store.getSnapshot(), 'overview', mainlandKey)).toBe(false)

    // Trigger 409 snapshot conflict on /api/station.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409 })))
    await expect(client.fetchQuery(stationDetailsQueryOptions('m-1', 'snap-old'))).rejects.toMatchObject({ kind: 'http', status: 409 })
    expect(store.getSnapshot().snapshotInvalidated).toBe(true)

    // Unrelated Balearic overview 200 lands: Balearic is fresh, but Mainland MUST stay stale until Mainland itself refetches!
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ stations: [], leads: [], cache: { hit: false } }) })))
    await client.fetchQuery(chargersQueryOptions(balearicArgs))
    expect(isQueryStaleForMode(store.getSnapshot(), 'overview', balearicKey)).toBe(false)
    expect(isQueryStaleForMode(store.getSnapshot(), 'overview', mainlandKey)).toBe(true)

    // Mainland receives its own post-409 200 -> now fresh.
    await client.fetchQuery({ ...chargersQueryOptions(mainlandArgs), staleTime: 0 })
    expect(isQueryStaleForMode(store.getSnapshot(), 'overview', mainlandKey)).toBe(false)

    store.destroy()
    client.clear()
  })

  it.each(['503', 'stale-200'] as const)('P1-2: keeps overview inventory stale on %s after reconnect even when live mode recovers with 200', async (overviewOutcome) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createFreshnessStore(client)
    const liveArgs = { filters: DEFAULT_FILTERS, overview: false, bbox: { south: 39.4, west: -0.45, north: 39.55, east: -0.3 } }
    const inventoryArgs = { filters: DEFAULT_FILTERS, overview: true, compact: true, bbox: { south: 39.4, west: -0.45, north: 39.55, east: -0.3 } }
    const liveKey = chargersQueryKey(liveArgs)
    const inventoryKey = chargersQueryKey(inventoryArgs)

    const freeLead: Station = {
      id: 'inv-free',
      name: 'Overview Free Lead',
      lat: 39.47,
      lon: -0.377,
      lead: true,
      price_min: 0,
      is_free: true,
      verification: { location_verified: true, price_verified: true, level: 'official' },
    }
    const paidLive = healthyResponse({
      stations: [{ ...healthyResponse().stations[0], id: 'live-paid', price_min: 0.39, is_free: false }],
    })

    // 1) Prime both live (€0.39) and overview inventory (verified Free lead).
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
      ok: true,
      status: 200,
      json: async () => (url.includes('overview=true') ? { stations: [], leads: [freeLead], cache: { hit: false } } : paidLive),
    })))
    await client.fetchQuery(chargersQueryOptions(inventoryArgs))
    await client.fetchQuery(chargersQueryOptions(liveArgs))

    // 2) Go offline, then reconnect.
    onlineManager.setOnline(false)
    expect(isQueryStaleForMode(store.getSnapshot(), 'overview', inventoryKey)).toBe(true)
    onlineManager.setOnline(true)

    // 3) Live recovers with fresh 200; overview returns 503 OR late stale 200 (cache.stale: true).
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('overview=true')) {
        if (overviewOutcome === '503') return { ok: false, status: 503 }
        return { ok: true, status: 200, json: async () => ({ stations: [], leads: [freeLead], cache: { hit: true, stale: true } }) }
      }
      return { ok: true, status: 200, json: async () => paidLive }
    }))
    await client.fetchQuery({ ...chargersQueryOptions(liveArgs), staleTime: 0 })
    if (overviewOutcome === '503') {
      await expect(client.fetchQuery({ ...chargersQueryOptions(inventoryArgs), staleTime: 0 })).rejects.toMatchObject({ kind: 'http', status: 503 })
    } else {
      await client.fetchQuery({ ...chargersQueryOptions(inventoryArgs), staleTime: 0 })
    }

    // Live is fresh, while overview inventory MUST stay stale so Free map pin is suppressed!
    expect(isQueryStaleForMode(store.getSnapshot(), 'live', liveKey, paidLive)).toBe(false)
    const invState = client.getQueryState(inventoryKey)
    const invStale = isQueryStaleForMode(store.getSnapshot(), 'overview', inventoryKey, invState?.data as ChargersResponse, {
      dataUpdatedAt: invState?.dataUpdatedAt,
      isError: invState?.status === 'error',
      failureCount: invState?.fetchFailureCount,
    })
    expect(invStale).toBe(true)
    const projectedLead = projectStationRowForDisplay(freeLead, invStale)
    expect(passesFilters(projectedLead, { ...DEFAULT_FILTERS, maxPrice: 0 }, '')).toBe(false)
    expect(mapPinPreview(projectedLead)).toBeNull()

    store.destroy()
    client.clear()
  })
})
