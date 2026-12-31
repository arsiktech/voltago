/** Saved chargers stay in this browser. Sign in does not create a server account. */
import type { ChargersResponse, Filters, Station } from '../types'
import { passesFilters } from './format'

const SESSION_KEY = 'volta.savedChargers.signedIn'
const SAVED_KEY = 'volta.savedChargers'
const MAX_SAVED = 200

export function savedStorageChanged(key: string | null): boolean {
  return key === null || key === SESSION_KEY || key === SAVED_KEY
}

export type SavedCharger = {
  id: string
  name: string
  city: string | null
}

/** Project the already filtered, ranked results. The stored list stays newest first. */
export function savedResults<T extends { id: string }>(rows: readonly T[], saved: SavedCharger[], newestFirst: boolean): T[] {
  const rank = new Map(saved.map((item, index) => [item.id, index]))
  const matches = rows.filter(row => rank.has(row.id))
  return newestFirst ? matches.sort((a, b) => rank.get(a.id)! - rank.get(b.id)!) : matches
}

export interface ChargersQueryFreshness {
  isSuccess: boolean
  fetchStatus: 'fetching' | 'paused' | 'idle'
  isPlaceholderData?: boolean
  failureCount?: number
  data?: Pick<ChargersResponse, 'cache' | 'meta'>
}

/** True only when a query holds a completed, non-placeholder, non-stale response with no error or retry. */
export function isCurrentChargersQuery(q: ChargersQueryFreshness): boolean {
  return (
    q.isSuccess &&
    q.fetchStatus === 'idle' &&
    !q.isPlaceholderData &&
    (q.failureCount ?? 0) === 0 &&
    q.data?.cache?.stale !== true &&
    q.data?.cache?.offline !== true &&
    q.data?.meta?.offline !== true
  )
}

/** Supplement Saved only. Never feed an out-of-area card back to the map or closest route. */
export function savedCards(
  saved: SavedCharger[], panel: Station[], known: ReadonlyMap<string, Station>, catalogue: Station[],
  inArea: (station: Station) => boolean, filters: Filters, newestFirst: boolean,
) {
  const rows = new Map(panel.map(st => [st.id, st]))
  const directory = new Map(catalogue.map(st => [st.id, st]))
  const outsideIds = new Set<string>()
  const missing: SavedCharger[] = []
  for (const item of saved) {
    const station = known.get(item.id) ?? rows.get(item.id) ?? directory.get(item.id)
    if (!station) {
      missing.push(item)
      continue
    }
    const outside = !inArea(station)
    if (outside) outsideIds.add(station.id)
    // Preserve the finder's decision to hide in-area rows excluded by filters,
    // while failing closed on stale retained Saved rows under price caps or refresh errors.
    if (!outside && (known.has(item.id) || rows.has(item.id))) {
      const current = rows.get(item.id)
      if (current && station.cache_stale) {
        if (filters.maxPrice !== null) rows.delete(item.id)
        else rows.set(item.id, { ...current, cache_stale: true })
      }
      continue
    }
    // A previous area's availability and travel estimates are not valid here.
    const row = { ...station, lead: true, distance_km: undefined, drive_eta_min_est: undefined }
    if (passesFilters(row, filters, '') && !(row.cache_stale && filters.maxPrice !== null)) rows.set(item.id, row)
    else rows.delete(item.id)
  }
  return { rows: savedResults([...rows.values()], saved, newestFirst), missing, outsideIds }
}

export function browserStorage(): Storage | null {
  try {
    return globalThis.localStorage
  } catch {
    return null
  }
}

export function readSignedIn(storage: Storage): boolean {
  try {
    return storage.getItem(SESSION_KEY) === '1'
  } catch {
    return false
  }
}

export function writeSignedIn(storage: Storage, signedIn: boolean): boolean {
  try {
    if (signedIn) storage.setItem(SESSION_KEY, '1')
    else storage.removeItem(SESSION_KEY)
    return true
  } catch { return false }
}

function cleanText(value: unknown, limit: number): string {
  if (typeof value !== 'string') return ''
  return value.replace(/\s+/g, ' ').trim().slice(0, limit)
}

export function readSaved(storage: Storage): SavedCharger[] {
  try {
    const raw = storage.getItem(SAVED_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as unknown
    if (!Array.isArray(parsed)) return []
    const rows: SavedCharger[] = []
    for (const item of parsed) {
      if (!item || typeof item !== 'object') continue
      const record = item as Record<string, unknown>
      const id = cleanText(record.id, 200)
      if (!id) continue
      rows.push({
        id,
        name: cleanText(record.name, 200),
        city: cleanText(record.city, 120) || null,
      })
      if (rows.length >= MAX_SAVED) break
    }
    return rows
  } catch {
    return []
  }
}

export function writeSaved(storage: Storage, rows: SavedCharger[]): boolean {
  try {
    storage.setItem(SAVED_KEY, JSON.stringify(rows.slice(0, MAX_SAVED)))
    return true
  } catch {
    return false
  }
}

/** Persist saved chargers and retry browser sign-in when storage recovers from earlier quota failures. */
export function persistSavedState(storage: Storage | null, rows: SavedCharger[]): boolean {
  if (!storage) return false
  if (!writeSaved(storage, rows)) return false
  return readSignedIn(storage) || writeSignedIn(storage, true)
}

export type ChargerListing = {
  source?: string | null
  last_listed_at?: string | null
  retired_at?: string | null
}

/** Why a saved charger is absent. Without a listing record it may simply be elsewhere. */
export function savedAbsenceText(listing: ChargerListing | undefined): string {
  if (!listing) return 'Not in this search'
  const source = cleanText(listing.source, 120) || 'Its source'
  const date = cleanText(listing.last_listed_at, 40).slice(0, 10)
  const last = /^\d{4}-\d{2}-\d{2}$/.test(date) ? ` Last listed ${date}.` : ''
  return `${source} no longer lists this charger.${last} Current status unknown.`
}

export function toggleSaved(rows: SavedCharger[], station: SavedCharger): SavedCharger[] {
  const id = cleanText(station.id, 200)
  if (!id) return rows
  if (rows.some((row) => row.id === id)) return rows.filter((row) => row.id !== id)
  return [{ id, name: cleanText(station.name, 200), city: cleanText(station.city, 120) || null }, ...rows].slice(0, MAX_SAVED)
}

/** Reconcile the requested state against the latest tab's data, even before its storage event arrives. */
export function changeSaved(rows: SavedCharger[], station: SavedCharger, save: boolean): SavedCharger[] {
  return rows.some(item => item.id === station.id) === save ? rows : toggleSaved(rows, station)
}
