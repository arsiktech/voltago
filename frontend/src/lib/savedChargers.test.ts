import { describe, expect, it } from 'vitest'
import {
  changeSaved,
  isCurrentChargersQuery,
  persistSavedState,
  readSaved,
  readSignedIn,
  savedAbsenceText,
  savedCards,
  savedResults,
  toggleSaved,
  writeSaved,
  writeSignedIn,
  type SavedCharger,
} from './savedChargers'
import { DEFAULT_FILTERS, hasLiveStatus, isRouteReady } from './format'
import { stationPrice } from './stationPresentation'
import type { Station } from '../types'

function memory(): Storage {
  const data = new Map<string, string>()
  return {
    get length() { return data.size },
    clear: () => data.clear(),
    getItem: (key) => data.get(key) ?? null,
    key: (index) => [...data.keys()][index] ?? null,
    removeItem: (key) => { data.delete(key) },
    setItem: (key, value) => { data.set(key, value) },
  }
}

const charger = (id: string, name = id): SavedCharger => ({ id, name, city: 'Valencia' })

describe('saved chargers', () => {
  const island: Station = {
    id: 'island', name: 'Cove', lat: 39.58, lon: 2.55, price_min: 0.47,
    verification: { price_verified: true, live_verified: true }, available: 2, distance_km: 1,
    decision: { level: 'go', label: 'Go now', reason: 'Two available' },
  }
  const nearby: Station = { ...island, id: 'nearby', name: 'Quay', lon: -3.4 }
  const inArea = (row: Station) => row.id === nearby.id

  it('keeps an outside summary with its verified price and no live or distance claim', () => {
    const saved = [charger('island'), charger('nearby'), charger('absent')]
    const known = new Map([['island', island], ['nearby', nearby]])
    const view = savedCards(saved, [nearby], known, [], inArea, DEFAULT_FILTERS, true)
    expect(view.rows.map(row => row.id)).toEqual(['island', 'nearby'])
    expect(view.outsideIds).toEqual(new Set(['island']))
    expect(view.missing).toEqual([charger('absent')])
    expect(view.rows[1]).toBe(nearby)
    expect(stationPrice(view.rows[0])).toMatchObject({ label: 'Charging price', value: '€0.47 /kWh' })
    expect(hasLiveStatus(view.rows[0])).toBe(false)
    expect(isRouteReady(view.rows[0])).toBe(false)
    expect(view.rows[0].distance_km).toBeUndefined()
    expect(isRouteReady(island)).toBe(true)
    expect(savedCards(saved, [nearby], known, [], inArea, DEFAULT_FILTERS, false).rows[0]).toBe(nearby)
  })

  it('keeps filters in force even when the directory restores an omitted row', () => {
    const restored = { ...island, price_min: 0, pricing: [{ hours_unpublished: true }], current_price_min: null }
    const show = (station: Station, filters = DEFAULT_FILTERS) =>
      savedCards([charger('island')], [], new Map(), [station], inArea, filters, true)
    expect(stationPrice(show(restored).rows[0]).value).toBe('Unknown')
    for (const filters of [{ available: true }, { maxPrice: 0 }, { leads: false }]) {
      expect(show(restored, { ...DEFAULT_FILTERS, ...filters })).toMatchObject({ rows: [], missing: [] })
    }
    expect(show({ ...island, cache_stale: true }, { ...DEFAULT_FILTERS, maxPrice: 0.5 }).rows).toEqual([])
  })

  it('propagates cache_stale to retained in-area and outside-area saved rows under price caps', () => {
    const staleFree: Station = { ...island, id: 'nearby', price_min: 0, is_free: true, cache_stale: true }
    const freshInPanel: Station = { ...nearby, price_min: 0, is_free: true }
    const uncapped = savedCards([charger('nearby')], [freshInPanel], new Map([['nearby', staleFree]]), [], inArea, DEFAULT_FILTERS, true)
    expect(uncapped.rows).toHaveLength(1)
    expect(uncapped.rows[0].cache_stale).toBe(true)
    const freeOnly = savedCards([charger('nearby')], [freshInPanel], new Map([['nearby', staleFree]]), [], inArea, { ...DEFAULT_FILTERS, maxPrice: 0 }, true)
    expect(freeOnly.rows).toEqual([])
    expect(freeOnly.missing).toEqual([])
  })

  it('treats retained charger queries as stale during refresh, retry, offline, or 503 failure and recovers on 200', () => {
    const fresh = { isSuccess: true, fetchStatus: 'idle' as const, isPlaceholderData: false, failureCount: 0, data: { cache: { stale: false } } }
    expect(isCurrentChargersQuery(fresh)).toBe(true)
    expect(isCurrentChargersQuery({ ...fresh, isSuccess: false, failureCount: 2 })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, fetchStatus: 'fetching' })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, fetchStatus: 'paused' })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, isPlaceholderData: true })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, failureCount: 1 })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, data: { cache: { stale: true } } })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, data: { cache: { offline: true } } })).toBe(false)
    expect(isCurrentChargersQuery({ ...fresh, data: { meta: { offline: true } } })).toBe(false)
  })

  it('retries writeSignedIn when storage recovers after a QuotaExceededError on first save', () => {
    const storage = memory()
    const realSet = storage.setItem.bind(storage)
    let failQuota = true
    storage.setItem = (key, value) => {
      if (failQuota) throw new DOMException('Quota exceeded', 'QuotaExceededError')
      realSet(key, value)
    }
    expect(writeSignedIn(storage, true)).toBe(false)
    expect(persistSavedState(storage, [charger('a')])).toBe(false)
    expect(readSignedIn(storage)).toBe(false)

    // Storage recovers on a subsequent save: both the saved list and sign-in flag persist.
    failQuota = false
    expect(persistSavedState(storage, [charger('b'), charger('a')])).toBe(true)
    expect(readSignedIn(storage)).toBe(true)
    expect(readSaved(storage)).toEqual([charger('b'), charger('a')])

    // Null storage stays non-persisted.
    expect(persistSavedState(null, [charger('a')])).toBe(false)
  })

  it('supports recent saves and optional filtered finder order without changing storage', () => {
    const saved = [charger('lead'), charger('absent'), charger('live')]
    const results = [charger('live'), charger('other'), charger('lead')]
    expect(savedResults(results, saved, false)).toEqual([results[0], results[2]])
    expect(savedResults(results, saved, true)).toEqual([results[2], results[0]])
    expect(saved.map(item => item.id)).toEqual(['lead', 'absent', 'live'])
    expect(results.map(item => item.id)).toEqual(['live', 'other', 'lead'])
  })

  it('starts unsigned-in with an empty list', () => {
    const storage = memory()
    expect(readSignedIn(storage)).toBe(false)
    expect(readSaved(storage)).toEqual([])
  })

  it('keeps sign-in and saved chargers in the supplied storage', () => {
    const storage = memory()
    expect(writeSignedIn(storage, true)).toBe(true)
    writeSaved(storage, [charger('a', 'Harbor')])
    expect(readSignedIn(storage)).toBe(true)
    expect(readSaved(storage)).toEqual([charger('a', 'Harbor')])
    writeSignedIn(storage, false)
    expect(readSignedIn(storage)).toBe(false)
  })

  it('adds and removes a charger without inventing fields', () => {
    const added = toggleSaved([], { id: 'a', name: '  North   quay ', city: '  ' })
    expect(added).toEqual([{ id: 'a', name: 'North quay', city: null }])
    expect(toggleSaved(added, charger('a'))).toEqual([])
  })

  it('drops an unreadable list', () => {
    const storage = memory()
    storage.setItem('volta.savedChargers', '{')
    expect(readSaved(storage)).toEqual([])
  })

  it('applies repeated save or remove requests without undoing a concurrent addition', () => {
    const storage = memory()
    writeSaved(storage, [charger('b')])
    for (const save of [true, true, false, false]) {
      const next = changeSaved(readSaved(storage), charger('a'), save)
      expect(writeSaved(storage, next)).toBe(true)
      expect(readSaved(storage)).toEqual(save ? [charger('a'), charger('b')] : [charger('b')])
    }
  })

  it('reports a failed write so the next change can use the in-memory list', () => {
    const storage = memory()
    storage.setItem = () => { throw new Error('Quota exceeded') }
    expect(writeSignedIn(storage, true)).toBe(false)
    expect(writeSaved(storage, [charger('a')])).toBe(false)
  })

  it('keeps the newest 200 chargers', () => {
    let rows: SavedCharger[] = []
    for (let i = 0; i < 205; i += 1) rows = toggleSaved(rows, charger(`id-${i}`, `Charger ${i}`))
    expect(rows).toHaveLength(200)
    expect(rows[0]?.id).toBe('id-204')
    expect(rows.some((row) => row.id === 'id-0')).toBe(false)
  })
})

describe('savedAbsenceText', () => {
  it('does not guess why a charger without a listing record is absent', () => {
    expect(savedAbsenceText(undefined)).toBe('Not in this search')
  })

  it('names the source and the last listed date, and claims no current status', () => {
    expect(savedAbsenceText({ source: 'Etecnic public charger map', last_listed_at: '2026-11-04T12:37:55Z' }))
      .toBe('Etecnic public charger map no longer lists this charger. Last listed 2026-11-04. Current status unknown.')
  })

  it('leaves out a date it cannot read', () => {
    expect(savedAbsenceText({ last_listed_at: 'soon' })).toBe('Its source no longer lists this charger. Current status unknown.')
  })
})
