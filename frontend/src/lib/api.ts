import { keepPreviousData, queryOptions, useQuery } from '@tanstack/react-query'
import type { Bbox, ChargersResponse, Coords, Filters, GeocodeResult, Station } from '../types'
import type { ChargerListing } from './savedChargers'

const PUBLIC_TRANSPORT_ERROR =
  'Live data is temporarily unavailable. Check your connection and try again.'

export type TransportFailureKind = 'http' | 'network' | 'timeout' | 'invalid-response' | 'cancelled'

/** Safe client transport failure: useful diagnostics without retaining a request URL. */
export class TransportError extends Error {
  readonly kind: TransportFailureKind
  readonly status?: number

  constructor(kind: TransportFailureKind, status?: number) {
    super(PUBLIC_TRANSPORT_ERROR)
    this.name = 'TransportError'
    this.kind = kind
    this.status = status
  }
}

export function publicTransportErrorMessage(_error: unknown): string {
  return PUBLIC_TRANSPORT_ERROR
}

export async function getJSON<T>(url: string, timeoutMs = 45000, signal?: AbortSignal): Promise<T> {
  if (signal?.aborted) throw new TransportError('cancelled')
  const ctrl = new AbortController()
  let abortKind: 'cancelled' | 'timeout' | undefined
  const abort = (kind: 'cancelled' | 'timeout') => {
    if (abortKind) return
    abortKind = kind
    // Never propagate caller reasons, which can contain private request details.
    ctrl.abort()
  }
  const onCancel = () => abort('cancelled')
  signal?.addEventListener('abort', onCancel, { once: true })
  const timer = setTimeout(() => abort('timeout'), timeoutMs)
  try {
    const res = await fetch(url, { signal: ctrl.signal, headers: { Accept: 'application/json' } })
    if (abortKind) throw new TransportError(abortKind)
    if (!res.ok) throw new TransportError('http', res.status)
    try {
      const data = (await res.json()) as T
      if (abortKind) throw new TransportError(abortKind)
      return data
    } catch {
      throw new TransportError(abortKind ?? 'invalid-response', abortKind ? undefined : res.status)
    }
  } catch (error) {
    if (abortKind) throw new TransportError(abortKind)
    if (error instanceof TransportError) throw error
    throw new TransportError('network')
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', onCancel)
  }
}

export interface ChargersQuery {
  filters: Filters
  coords?: Coords | null
  bbox?: Bbox | null
  overview?: boolean
  force?: boolean
  /** Compact overview requests card summaries; full evidence loads when Details opens. */
  compact?: boolean
  /** Set false to keep the hook mounted but idle (e.g. the instant-leads layer in overview mode). */
  enabled?: boolean
}

const bboxParam = (b: Bbox): string => `${b.south},${b.west},${b.north},${b.east}`

export function chargersUrl({ filters, coords, bbox, overview, force, compact }: ChargersQuery): string {
  const params = new URLSearchParams()
  params.set('include_leads', 'true')
  const maxPrice = filters.maxPrice === null ? '5.0' : filters.maxPrice.toFixed(2)
  params.set('max_price', maxPrice)
  if (filters.available) params.set('available', 'true')
  if (filters.fast) params.set('fast', 'true')
  if (overview) {
    params.set('overview', 'true')
    if (bbox) params.set('bbox', bboxParam(bbox))
  } else {
    if (bbox) params.set('bbox', bboxParam(bbox))
    if (coords) {
      params.set('lat', String(coords.lat))
      params.set('lon', String(coords.lon))
    }
  }
  if (force) params.set('force', 'true')
  if (compact) params.set('compact', 'true')
  if (compact && overview) params.set('summary', 'true')
  return `/api/chargers?${params.toString()}`
}

export function chargersQueryKey({ filters, coords, bbox, overview, compact }: ChargersQuery) {
  return [
    'chargers',
    overview ? 'overview' : 'live',
    filters.maxPrice,
    filters.available,
    filters.fast,
    overview ? null : (coords?.lat ?? null),
    overview ? null : (coords?.lon ?? null),
    // The backend fetch cache is safely snapped, but each response is re-filtered to the
    // exact requested bbox. The client key must therefore keep the exact bbox too; a coarse
    // key could reuse a neighboring response without giving the server a chance to re-filter.
    bbox ? bboxParam(bbox) : null,
    Boolean(compact),
  ] as const
}

export function chargersQueryOptions(query: ChargersQuery) {
  const { overview, enabled } = query
  return queryOptions({
    queryKey: chargersQueryKey(query),
    queryFn: async ({ signal }) => {
      const response = await getJSON<ChargersResponse>(chargersUrl(query), 45000, signal)
      if (!Array.isArray(response?.stations) || !Array.isArray(response.leads) ||
        [response.stations, response.leads].some(rows => rows.some(row => !row?.id))) {
        throw new TransportError('invalid-response')
      }
      const cache = response.cache
      // Offline snapshots can outlive a price window. Mixed responses still carry
      // independent, current rows where the backend explicitly preserves authority.
      const offline = response.meta?.offline === true || cache?.offline === true
      const stale = offline || ((cache?.stale === true || cache?.live_failed === true) && !cache.fresh_live_authority)
      const directory = overview || cache?.live_supported === false || response.meta?.coverage?.mode === 'directory'
      return {
        ...response,
        stations: directory || stale || cache?.fresh_live_authority === false
          ? response.stations.map(row => ({ ...row, cache_stale: true })) : response.stations,
        leads: response.leads.map(row => offline ? { ...row, lead: true, cache_stale: true }
          : row.lead ? row : { ...row, lead: true }),
      }
    },
    // Let the service worker try its non-personal directory cache even when offline.
    networkMode: 'offlineFirst',
    enabled: enabled !== false,
    placeholderData: keepPreviousData,
    staleTime: 30000,
    // Live status drifts; overview leads are static, so don't poll them.
    refetchInterval: overview ? false : 60000,
    refetchIntervalInBackground: false,
  })
}

export function useChargers(query: ChargersQuery) {
  return useQuery(chargersQueryOptions(query))
}

export function stationDetailsQueryOptions(id: string, snapshot: string) {
  return queryOptions({
    queryKey: ['station-details', id, snapshot],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ id, snapshot })
      const response = await getJSON<{ station: Station; snapshot: string }>(`/api/station?${params}`, 15000, signal)
      // Never show facts for an alias, a different station, or a replaced catalogue.
      if (!response || response.station?.id !== id || response.snapshot !== snapshot) {
        throw new TransportError('invalid-response')
      }
      return response.station
    },
    staleTime: 0,
    // A stale snapshot needs a new overview, not repeated requests for the old token.
    retry: false,
  })
}

const CHARGER_LISTING_BATCH = 25
const batchIds = (unique: string[]) => Array.from({ length: Math.ceil(unique.length / CHARGER_LISTING_BATCH) }, (_, i) => unique.slice(i * CHARGER_LISTING_BATCH, (i + 1) * CHARGER_LISTING_BATCH))

export interface SavedChargersResult { stations: Station[]; snapshot: string | null }

/** Compact catalogue summaries for saved chargers outside the current search area (batches <= 25, no coordinates). */
export function savedChargersQueryOptions(ids: string[], enabled = true) {
  const unique = [...new Set(ids.filter(Boolean))].sort()
  return queryOptions({
    queryKey: ['saved-chargers', unique] as const,
    queryFn: async ({ signal }): Promise<SavedChargersResult> => {
      const pages = await Promise.all(batchIds(unique).map(async (batch) => {
        const page = await getJSON<{ stations?: Station[]; leads?: Station[]; snapshot?: string }>(`/api/saved-chargers?${new URLSearchParams({ ids: batch.join(',') })}`, 15000, signal)
        const rows = Array.isArray(page?.stations) ? [...page.stations, ...(Array.isArray(page.leads) ? page.leads : [])] : null
        if (!rows || rows.some((row) => !row?.id)) throw new TransportError('invalid-response')
        const snapshot = typeof page.snapshot === 'string' && page.snapshot ? page.snapshot : null
        return {
          snapshot,
          stations: rows.map((row) => ({
            ...row, lead: true,
            verification: row.verification ? { ...row.verification, live_verified: false } : row.verification,
            ...(snapshot && !row.detail_snapshot ? { detail_snapshot: snapshot } : null),
          })),
        }
      }))
      const byId = new Map<string, Station>()
      let snapshot: string | null = null
      for (const p of pages) { if (p.snapshot) snapshot = p.snapshot; for (const r of p.stations) byId.set(r.id, r) }
      return { stations: [...byId.values()], snapshot }
    },
    enabled: enabled && unique.length > 0, staleTime: 30000, retry: false,
  })
}

/** Listing records for saved chargers absent from the results, keyed by charger ID. */
export function chargerListingQueryOptions(ids: string[], enabled = true) {
  const unique = [...new Set(ids.filter(Boolean))].sort()
  return queryOptions({
    queryKey: ['charger-listing', unique] as const,
    queryFn: async ({ signal }) => {
      const pages = await Promise.all(batchIds(unique).map((batch) => getJSON<{ chargers: Record<string, ChargerListing> }>(
        `/api/charger-listing?${new URLSearchParams({ ids: batch.join(',') })}`, 15000, signal)))
      return Object.assign({}, ...pages.map((page) => page.chargers)) as Record<string, ChargerListing>
    },
    enabled: enabled && unique.length > 0,
    staleTime: 10 * 60 * 1000,
    retry: false,
  })
}

export interface GeocodeResponse {
  query?: string
  results: GeocodeResult[]
}

export function geocodeQueryOptions(query: string) {
  const q = query.trim()
  return queryOptions({
    queryKey: ['geocode', q.toLowerCase()],
    queryFn: ({ signal }) => getJSON<GeocodeResponse>(`/api/geocode?q=${encodeURIComponent(q)}`, 12000, signal),
    enabled: q.length >= 3,
    staleTime: 10 * 60 * 1000,
  })
}

export function useGeocode(query: string, active = true) {
  const options = geocodeQueryOptions(query)
  return useQuery({ ...options, enabled: active && options.enabled })
}

// NOTE: the old useIntel() hook was removed — it was never called. Intelligence-first render
// is delivered by the instant overview=true chargers query in App.tsx (bbox-scoped leads paint
// while the live fetch runs). The /api/intel endpoint itself remains for debugging/QA.
