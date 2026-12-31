import { renderToStaticMarkup } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import type { Station } from '../types'
import { cardCautions, mapPinPreview, popupPrice, stationPrice } from '../lib/stationPresentation'
import { DEFAULT_FILTERS, hasVerifiedPrice, isRouteReady, passesFilters } from '../lib/format'
import { StationCard } from './StationCard'
import StationDetails from './StationDetails'

vi.mock('./VehicleEstimate', () => ({ VehicleEstimate: () => null }))
const row = (overrides: Partial<Station> = {}): Station => ({
  id: 'audit', name: 'Example charger', lat: 41.38, lon: 2.18, lead: true,
  price_min: 0.22, decision: { level: 'verify', label: 'Verify first', reason: 'Not live' },
  access: { level: 'restricted', note: 'Members only.' },
  parking: { paid: true, label: 'Paid parking', note: 'Parking costs extra.' },
  claim_conflict: { summary: 'Check both sources.' },
  pricing: [{ price: 0.22, valid_from: '00:00', valid_until: '08:00' }],
  price_window_status: { label: '€0.22/kWh · 00:00–08:00', is_currently_within_standard: true },
  ...overrides,
})

describe('compact station cards', () => {
  it('has one decision and one caution indicator, exposing every caution to assistive technology', () => {
    const markup = renderToStaticMarkup(<StationCard st={row()} animateIn={false} />)
    expect(markup.match(/data-card-caution=/g)).toHaveLength(1)
    expect(markup).toContain('Restricted · +3 cautions')
    expect(markup).toContain('aria-label="Restricted; Sources disagree; Paid parking; Time-limited price. Open Details for all cautions."')
    expect(markup).toContain('Source price')
    expect(markup).toContain('Conditions apply')
    expect(markup).toContain('Not live')
    expect(markup).not.toContain('>Charging<')
  })

  it('keeps all conditions available even when deferred source details are pending', () => {
    const client = new QueryClient()
    const markup = renderToStaticMarkup(<QueryClientProvider client={client}><StationDetails st={row({ detail_snapshot: 'pending',
      price_window_status: { label: '€0.22/kWh · 00:00–08:00', is_currently_within_standard: false } })} /></QueryClientProvider>)
    for (const text of ['Restricted', 'Members only.', 'Sources disagree', 'Paid parking', 'Parking costs extra.', 'Price window, not active now:', '00:00–08:00']) expect(markup).toContain(text)
    client.clear()
  })

  it.each<Partial<Station>>([
    { source_reported_unavailable: { summary: 'Provider reports a fault.' } },
    { status: 'OUT_OF_SERVICE' },
    { status: 'OUTOFORDER' },
    { decision: { level: 'avoid', label: 'Unavailable', reason: 'Source reports an outage.' } },
    { lead: false, verification: { live_verified: true }, connector_summary: { total: 2, out_of_service: 2 } },
  ])('prioritizes an out-of-service warning above other cautions', overrides => {
    expect(cardCautions(row(overrides))[0].label).toBe('Out of service')
  })

  it('does not turn a stale occupied connector count into a new outage claim', () => {
    expect(cardCautions(row({ connector_summary: { total: 2, out_of_service: 2 } }))[0].label).toBe('Restricted')
  })

  it('does not label stale or unverified source data live', () => {
    for (const overrides of [{ cache_stale: true }, { verification: { live_verified: false } }]) {
      const markup = renderToStaticMarkup(<StationCard st={row({ ...overrides, lead: false })} animateIn={false} />)
      expect(markup).toContain('Not live')
      expect(markup).toContain('Source data')
      expect(markup).not.toContain('>Live<')
    }
  })

  it('shows Sign in on a charger only when saving is offered, and Save after sign-in', () => {
    const guest = renderToStaticMarkup(<StationCard st={row()} animateIn={false} onSave={() => {}} />)
    expect(guest).toContain('>Sign in to save<')
    expect(guest).toContain('aria-label="Sign in to save Example charger"')
    expect(guest).toContain('Saved in this browser only. No account is created.')
    expect(guest).not.toContain('>Save<')
    const member = renderToStaticMarkup(<StationCard st={row()} animateIn={false} signedIn saved onSave={() => {}} />)
    expect(member).toContain('>Saved<')
    expect(member).toContain('aria-label="Saved Example charger"')
    expect(member).toContain('aria-pressed="true"')
  })

  it('keeps an unknown price explicit, never substituting zero', () => {
    const markup = renderToStaticMarkup(<StationCard st={row({ price_min: null })} animateIn={false} />)
    expect(markup).toContain('Unknown')
    expect(markup).not.toContain('>Free<')
  })

  it('keeps the Maps and Details actions but withholds a stale saved rate and selection border outside the area', () => {
    const st = row({ pricing: [], price_min: 0.47, cache_stale: true, verification: { price_verified: true } })
    const markup = renderToStaticMarkup(<StationCard st={st} selected outsideArea signedIn saved onSave={() => {}} />)
    expect(markup).toContain('Outside current search area')
    expect(markup).toContain('Unknown')
    expect(markup).not.toContain('€0.47')
    expect(markup).toContain('Open Example charger in Maps')
    expect(markup).toContain('Source details for Example charger')
    expect(markup).toContain('Remove Example charger')
    expect(markup).not.toContain('role="button"')
    expect(markup).not.toContain('aria-current="true"')
    expect(markup).not.toContain('border-color:var(--brand)')
  })

  it('withholds a stale Free label for a retained saved card after refresh failure', () => {
    const st = row({ pricing: [], price_min: 0, is_free: true, cache_stale: true, verification: { price_verified: true } })
    const markup = renderToStaticMarkup(<StationCard st={st} savedView signedIn saved onSave={() => {}} />)
    expect(markup).toContain('Unknown')
    expect(markup).not.toContain('>Free<')
  })

  it('uses the same source tariff on the list card and popup, with a named exact charger action', () => {
    const station = row({ price_min: null, verification: { price_verified: false },
      source_url: 'https://canariasterecarga.com/es/mapa/',
      primary_source: { name: 'Directory page', url: 'https://canariasterecarga.com/es/mapa/', kind: 'live_map' },
      station_source: { name: 'Canarias te recarga', url: 'https://canariasterecarga.com/es/p61008/', kind: 'station_page' },
      tariff_details: { hour_eur: 2, minimum_eur: 2 },
    })
    const markup = renderToStaticMarkup(<StationCard st={station} animateIn={false} />)
    expect(markup).toContain('Source price')
    expect(markup).toContain('€2.00')
    expect(markup).toContain('/hour')
    expect(markup).toContain('Conditions apply')
    expect(markup).toContain('Open Canarias te recarga')
    expect(markup).toContain('href="https://canariasterecarga.com/es/p61008/"')
    expect(markup).not.toContain('href="https://canariasterecarga.com/es/mapa/"')
    expect(stationPrice(station).value).toBe('€2.00 /hour')
  })

  it('retains a conditional tariff in the shared source price display', () => {
    const markup = renderToStaticMarkup(<StationCard st={row({ price_min: null,
      tariff_details: { text: 'Free for customers with a purchase' },
    })} animateIn={false} />)
    expect(markup).toContain('Source price')
    expect(markup).toContain('Free for customers with a purchase')
    expect(markup).not.toContain('Unknown')
  })
})

describe('map pin labels', () => {
  it('shows only the verified price and power, never connector or operator prose', () => {
    expect(mapPinPreview(row({ verification: { price_verified: true }, max_power_kw: 3.6,
      operator: 'A very long operator name', connector_labels: ['Wall outlet (connector unspecified)'] })))
      .toEqual({ price: '€0.22', detail: '3.6 kW' })
  })
  it('leaves unverified and unknown prices as unpriced points', () => {
    expect(mapPinPreview(row())).toBeNull()
    expect(mapPinPreview(row({ price_min: null, verification: { price_verified: true } }))).toBeNull()
  })
  it('allows a verified Free label and omits an unknown power hint', () => {
    expect(mapPinPreview(row({ price_min: 0, verification: { price_verified: true } }))).toEqual({ price: 'Free', detail: '' })
  })
})

describe('map popup prices', () => {
  it('shows a source hourly tariff and minimum without making it a verified energy price', () => {
    const station = row({ price_min: null, verification: { price_verified: false }, tariff_details: {
      hour_eur: 2, minimum_eur: 2, conditions: ['First hour free'],
    } })
    expect(stationPrice(station)).toEqual({
      label: 'Source price', value: '€2.00 /hour',
      notes: ['Minimum charge €2.00', 'First hour free'],
    })
    expect(hasVerifiedPrice(station)).toBe(false)
    expect(mapPinPreview(station)).toBeNull()
    expect(isRouteReady(station)).toBe(false)
    expect(passesFilters(station, { ...DEFAULT_FILTERS, maxPrice: 0.25 }, '')).toBe(false)
  })

  it('retains conditional source text when there is no simple numeric price', () => {
    expect(stationPrice(row({ price_min: null, tariff_details: {
      text: 'Free with a purchase; otherwise ask at reception', conditions: ['Customers only'],
    } }))).toEqual({ label: 'Source price', value: 'Free with a purchase; otherwise ask at reception', notes: ['Customers only'] })
  })

  it.each([
    'Para más información sobre las tarifas llame al 630 034 636',
    'Call reception for tariff information',
    'Contact us for free charging information',
    '0 € Reservar',
  ])('keeps contact or booking text out of the price (%s)', (text) => {
    const station = row({ price_min: null, tariff_details: { text } })
    expect(stationPrice(station)).toEqual({ label: 'Charging price', value: 'Unknown', notes: [] })
    expect(hasVerifiedPrice(station)).toBe(false)
    expect(mapPinPreview(station)).toBeNull()
    expect(isRouteReady(station)).toBe(false)
  })

  it.each(['€0.35/kWh', '2 EUR/hour after the first hour'])('retains explicit source rates (%s)', (text) => {
    expect(stationPrice(row({ price_min: null, tariff_details: { text } })))
      .toEqual({ label: 'Source price', value: text, notes: [] })
  })

  it('labels an unverified numeric tariff as source reported', () => {
    expect(stationPrice(row({ verification: { price_verified: false } })))
      .toEqual({ label: 'Source price', value: '€0.22 /kWh', notes: [] })
  })

  it.each([
    [0.22, '€0.22 /kWh'],
    [0, 'Free'],
    [null, 'Unknown'],
  ])('keeps verified and missing prices explicit (%s)', (price_min, value) => {
    expect(stationPrice(row({ price_min, verification: { price_verified: true } })))
      .toEqual({ label: 'Charging price', value, notes: [] })
  })

  it('withholds stale Free and numeric tariffs in map popups when cache_stale is set', () => {
    for (const overrides of [
      { price_min: 0, is_free: true, pricing: [], verification: { price_verified: true }, cache_stale: true },
      { price_min: 0.34, pricing: [], verification: { price_verified: true }, cache_stale: true },
    ]) {
      expect(popupPrice(row(overrides))).toEqual({ label: 'Charging price', value: 'Unknown', notes: [] })
    }
    expect(popupPrice(row({ price_min: 0, is_free: true, pricing: [], verification: { price_verified: true } })))
      .toEqual({ label: 'Charging price', value: 'Free', notes: [] })
  })
})
