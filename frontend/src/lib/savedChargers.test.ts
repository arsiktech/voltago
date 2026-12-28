import { describe, expect, it } from 'vitest'
import { changeSaved, readSaved, readSignedIn, savedAbsenceText, savedResults, toggleSaved, writeSaved, writeSignedIn, type SavedCharger } from './savedChargers'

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
