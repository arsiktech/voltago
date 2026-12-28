import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { StationCard } from '../components/StationCard'
import { StationConditions } from '../components/StationConditions'
import type { Station } from '../types'
import { DEFAULT_FILTERS, chooseChargersData, passesFilters, sortNearbyBySafetyAndDistance } from './format'
import { mapPinPreview, stationPrice } from './stationPresentation'

const row = (extra: Partial<Station>): Station => ({
  id: 'bay', name: 'Bay', lat: 40, lon: -3, lead: true, price_min: 0,
  verification: { price_verified: true }, ...extra,
})
const free = { ...DEFAULT_FILTERS, maxPrice: 0 }

describe('finder price evidence', () => {
  it.each([
    { pricing: [{ hours_unpublished: true }], hint: 'Hours not published' },
    { pricing: [{ valid_from: '22:00', valid_until: '06:00' }], hint: 'Check price hours' },
  ])('does not promote a schedule with no current evidence ($hint)', ({ pricing, hint }) => {
    const offer = row({ pricing, price_min: 0.19, tariff_details: { text: '€0.19/kWh' } })
    expect(mapPinPreview(offer)).toBeNull()
    expect(passesFilters(offer, { ...DEFAULT_FILTERS, maxPrice: 0.2 }, '')).toBe(false)
    expect(stationPrice(offer).value).toBe('Unknown')
    expect(renderToStaticMarkup(<StationCard st={offer} />)).toContain(hint)
  })

  it('explains unpublished hours on the closed card while preserving the original terms in Details', () => {
    const offer = row({ pricing: [{ hours_unpublished: true }], current_price_min: null,
      price_window_status: { label: 'Free · hours not published', is_currently_within_standard: false } })
    const card = renderToStaticMarkup(<StationCard st={offer} />)
    expect(card).toContain('Hours not published')
    expect(card).not.toContain('>Free<')
    expect(renderToStaticMarkup(<StationConditions st={offer} />)).toContain('Free · hours not published')
  })

  it('uses the active rate consistently and never spends a future free window', () => {
    const night = row({ is_free: true, current_price_min: 0.36,
      pricing: [{ price: 0, valid_from: '22:00', valid_until: '06:00' }],
      price_window_status: { label: 'Free after 22:00', is_currently_within_standard: false } })
    expect(passesFilters(night, free, '')).toBe(false)
    expect(stationPrice(night).value).toBe('€0.36 /kWh')
    expect(mapPinPreview(night)?.price).toBe('€0.36')
    expect(mapPinPreview({ ...night, current_price_min: null })).toBeNull()
  })

  it.each([[0.22, 0.25], [0, 0]])('keeps a %s rate with unpublished hours out of current prices', (price, cap) => {
    const label = `Cheap window ${price === 0 ? 'Free' : '€0.22/kWh'} · hours not published`
    const offer = row({ id: 'offer', reliability: 'official', lat: 40.036, price_min: price, is_free: price === 0,
      current_price_min: null, pricing: [{ hours_unpublished: true }],
      price_window_status: { label, is_currently_within_standard: false } })
    const active = row({ id: 'active', reliability: 'official', lat: 40.0027, price_min: 0.25 })
    const ranked = sortNearbyBySafetyAndDistance([offer, active], { lat: 40, lon: -3 })
    expect(ranked.map(s => [s.id, s.distance_km])).toEqual([['active', 0.3], ['offer', 4]])
    expect(passesFilters(offer, { ...DEFAULT_FILTERS, maxPrice: cap }, '')).toBe(false)
    expect(mapPinPreview(offer)).toBeNull()
    expect(stationPrice(offer).value).toBe('Unknown')
    expect(renderToStaticMarkup(<StationConditions st={offer} />)).toContain(`Price window, not active now: ${label}`)
  })

  it('uses the same paid tariff for the card, filter and pin when a flag conflicts', () => {
    const conflict = row({ price_min: 0.234, is_free: true })
    expect(passesFilters(conflict, free, '')).toBe(false)
    expect(stationPrice(conflict).value).toBe('€0.234 /kWh')
    expect(mapPinPreview(conflict)?.price).toBe('€0.234')
  })

  it('never converts a non-euro price or treats the unknown amount as a zero', () => {
    const foreign = row({ price_min: 0.1, price_currency: 'GBP' })
    expect(passesFilters(foreign, { ...free, maxPrice: 0.2 }, '')).toBe(false)
    expect(stationPrice(foreign).value).not.toContain('€')
    expect(mapPinPreview(foreign)).toBeNull()
  })

  it('orders by honesty then distance even when the farther rate is free or better documented', () => {
    const rows = [
      row({ id: 'free', lat: 40.08094, reliability: 'directory', is_free: true, verification: {} }),
      row({ id: 'paid', lat: 40.0009, reliability: 'official', price_min: 0.10 }),
      row({ id: 'reported', lat: 40.002, reliability: 'directory', price_min: 0.10, verification: {} }),
      row({ id: 'verified', lat: 40.003, reliability: 'official', price_min: 0.10 }),
      row({ id: 'community', lat: 40, reliability: 'community' }),
    ]
    const sorted = sortNearbyBySafetyAndDistance(rows, { lat: 40, lon: -3 })
    expect(sorted.map(s => s.id)).toEqual(['paid', 'reported', 'verified', 'free', 'community'])
    expect(sorted.map(s => s.distance_km)).toEqual([0.1, 0.22, 0.33, 9, 0])
  })
})

describe('finder confidence', () => {
  it.each([{ cache_stale: true }, { verification: {} }, { verification: { live_verified: true, level: 'official' } }])(
    'withholds both the live count and Go decision when authority is missing %o', extra => {
      const st = row({ lead: false, available: 2, total_evse: 2, verification: { live_verified: true },
        decision: { level: 'go', label: 'Go now', reason: 'One bay available' }, ...extra })
      const html = renderToStaticMarkup(<StationCard st={st} />)
      expect(html).toContain('Not live')
      expect(html).not.toContain('Go now')
      expect(html).not.toContain('One bay available')
      expect(passesFilters(st, { ...DEFAULT_FILTERS, available: true }, '')).toBe(false)
    })

  it('keeps the directory while retrying a failed live refresh', () => {
    const instant = { stations: [], leads: [row({})] }
    const live = { stations: [row({ lead: false })], leads: [] }
    const result = chooseChargersData({ overview: false, live, instant, isPlaceholder: false,
      isFetching: true, isError: true, viewportBbox: null })
    expect(result.data).toBe(instant)
    expect(result.usingInstant).toBe(true)
  })

  it('keeps a parking fee legible beside free energy even with other cautions', () => {
    const html = renderToStaticMarkup(<StationCard st={row({ access: { level: 'customer' },
      parking: { paid: true, label: 'Paid parking', cost_hint: '€2/hour' } })} />)
    expect(html).toContain('Customers only')
    expect(html).toContain('€2/hour')
    expect(html).toContain('Free')
  })
})
