import type { Filters, Station } from '../types'
import { DEFAULT_FILTERS, FILTER_LABELS, isMapLocationVerified, passesFilters } from './format'

const VIEW_KEY = 'volta.finderView'

/** Store only filter values, the sheet position and a named region. Never an address, map bounds or GPS. */
export function readFinderView() {
  const filters = { ...DEFAULT_FILTERS }
  try {
    const saved = JSON.parse(sessionStorage.getItem(VIEW_KEY) || 'null')
    if (saved) {
      for (const { key } of FILTER_LABELS) {
        if (typeof saved.filters?.[key] === 'boolean') filters[key] = saved.filters[key]
      }
      const cap = saved.filters?.maxPrice
      if (Number.isFinite(cap) && cap >= 0 && cap <= 1) filters.maxPrice = Math.round(cap * 100) / 100
      return { filters, fullList: saved.fullList === true, region: typeof saved.region === 'string' ? saved.region : null }
    }
  } catch { /* Storage is optional. */ }
  return { filters, fullList: false, region: null }
}

export function saveFinderView(filters: Filters, fullList: boolean, region: string | null) {
  try { sessionStorage.setItem(VIEW_KEY, JSON.stringify({ filters, fullList, region })) }
  catch { /* Private browsing can disable storage. */ }
}

export function selectedMapRow(id: string | null | undefined, rows: Station[]): Station | null {
  return rows.find(st => st.id === id) ?? null
}

/** A price label can still be fading out over another marker after a camera move. */
export function stationHitId(hits: { layer: { id: string }; properties: Record<string, unknown> }[]): string | null {
  const hit = hits.find(feature => feature.layer.id === 'station-dot') ?? hits[0]
  return typeof hit?.properties.id === 'string' ? hit.properties.id : null
}

/** Static locations remain visible between cities; never retain old live telemetry. */
export function discoveryRows(inventory: Station[], current: Station[]): Station[] {
  const rows = new Map(inventory.filter(st => st.lead === true).map(st => [st.id, st]))
  for (const st of current) rows.set(st.id, st)
  return [...rows.values()]
}

/** Map pins follow the same active search-area, freshness, and price-cap rules as the list. */
export function filterMapRows(args: {
  inventory: readonly Station[]
  current: readonly Station[]
  inventoryStale: boolean
  currentStale: boolean
  isSnapshotStale: (st: Station) => boolean
  inArea: (st: Station) => boolean
  filters: Filters
  showSaved: boolean
  signedIn: boolean
  savedIds: ReadonlySet<string>
}): Station[] {
  const {
    inventory, current, inventoryStale, currentStale, isSnapshotStale,
    inArea, filters, showSaved, signedIn, savedIds,
  } = args
  const freshInventory = inventory.map(row =>
    inventoryStale || isSnapshotStale(row) ? { ...row, cache_stale: true } : row)
  const freshCurrent = current.map(row =>
    currentStale || isSnapshotStale(row) ? { ...row, cache_stale: true } : row)
  return discoveryRows(freshInventory, freshCurrent).filter(st =>
    (!showSaved || (signedIn && savedIds.has(st.id))) &&
    inArea(st) &&
    passesFilters(st, filters, '') &&
    !(st.cache_stale && filters.maxPrice !== null && (showSaved || currentStale || inventoryStale || isSnapshotStale(st))) &&
    isMapLocationVerified(st),
  )
}
