import { useSyncExternalStore } from 'react'
import { isCancelledError, onlineManager, useQueryClient, type Query, type QueryCacheNotifyEvent, type QueryClient } from '@tanstack/react-query'
import type {
  AccessProfile,
  ChargersResponse,
  Connector,
  ConnectorSummary,
  SourceDetails,
  SourceRef,
  Station,
} from '../types'
import { TransportError } from './api'

/** Clear driver-facing copy shown whenever freshness is lost (offline, outage, stale cache). */
export const STALE_FRESHNESS_MESSAGE = 'Price & live status unavailable — verify on site'

export type FreshnessMode = 'overview' | 'live'

export interface FreshnessSnapshot {
  /** True while browser / TanStack reports offline. */
  readonly offline: boolean
  /** True after going offline until fresh online 200 responses confirm recovery. */
  readonly awaitingOnlineRecovery: boolean
  /** Modes still waiting for a fresh online 200 response after returning online. */
  readonly awaitingRecoveryModes: ReadonlySet<FreshnessMode>
  /** True when /api/station reported HTTP 409 (catalogue snapshot replaced). */
  readonly snapshotInvalidated: boolean
  /** Charger modes currently in an active outage. */
  readonly outageModes: ReadonlySet<FreshnessMode>
}

export interface FreshnessStore {
  getSnapshot: () => FreshnessSnapshot
  subscribe: (listener: () => void) => () => void
  destroy: () => void
}

const SYNTHETIC_OSM_FREE_NAME = /^osm\s+free\s+charging\s+station$/i

const CONNECTOR_ALLOWLIST = [
  'connector_id', 'label', 'type', 'power_kw', 'count', 'tesla_ok', 'fast', 'source_url',
] as const satisfies ReadonlyArray<keyof Connector>

const SOURCE_REF_ALLOWLIST = [
  'url', 'kind', 'quality', 'exactness', 'attribution', 'license', 'license_url',
  'source_fetched_at', 'source_published_at', 'source_last_updated',
] as const satisfies ReadonlyArray<keyof SourceRef>

const STATION_SCALAR_ALLOWLIST = [
  'detail_snapshot', 'operator', 'city', 'address', 'distance_km', 'drive_eta_min_est',
  'tesla_ok', 'fast', 'max_power_kw', 'connector_count', 'total_evse', 'source_url',
] as const satisfies ReadonlyArray<keyof Station>

function pickDefined<T extends object, K extends keyof T>(source: T, keys: readonly K[]): Partial<Pick<T, K>> {
  const out: Partial<Pick<T, K>> = {}
  for (const key of keys) {
    if (source[key] !== undefined) out[key] = source[key]
  }
  return out
}

function normalizeStaleName(name?: string): string {
  const clean = (name || '').trim()
  if (!clean) return ''
  return SYNTHETIC_OSM_FREE_NAME.test(clean) ? 'OSM charging station' : clean
}

function normalizeStaleReliability(station: Station): string | undefined {
  if (!station.lead) return undefined
  const raw = (station.reliability || '').toLowerCase()
  if (raw.startsWith('official')) return 'official'
  if (raw.includes('directory') || raw.includes('map') || raw.includes('locator')) return 'directory'
  return 'community'
}

const allowlistConnector = (connector: Connector): Connector => pickDefined(connector, CONNECTOR_ALLOWLIST)

function allowlistConnectorSummary(summary?: ConnectorSummary): ConnectorSummary | undefined {
  if (!summary) return undefined
  const projected = pickDefined(summary, ['total', 'max_power_kw'] as const)
  return Object.keys(projected).length ? projected : undefined
}

/** Preserve structural URL/licensing/timestamps ONLY; omit name, evidence, and transformation prose. */
function allowlistSourceRef(source?: SourceRef | null): SourceRef | undefined {
  if (!source) return undefined
  const projected = pickDefined(source, SOURCE_REF_ALLOWLIST)
  return Object.keys(projected).length ? projected : undefined
}

function allowlistSourceDetails(details?: SourceDetails): SourceDetails | undefined {
  if (!details) return undefined
  const projected: SourceDetails = pickDefined(details, ['source_url', 'connector_count', 'max_power_kw'] as const)
  if (details.connectors?.length) projected.connectors = details.connectors.map(allowlistConnector)
  return Object.keys(projected).length ? projected : undefined
}

function allowlistAccess(access?: AccessProfile): AccessProfile | undefined {
  const level = (access?.level || '').toLowerCase()
  if (level === 'restricted') return { level: 'restricted', label: 'Restricted access' }
  if (level === 'customer') return { level: 'customer', label: 'Customer/visitor access' }
  if (level === 'public') return { level: 'public', label: 'Public access' }
  return undefined
}

function allowlistNavigation(navigation?: Record<string, string>): Record<string, string> | undefined {
  if (!navigation) return undefined
  const projected: Record<string, string> = {}
  if (navigation.google) projected.google = navigation.google
  if (navigation.directions) projected.directions = navigation.directions
  if (navigation.google_listing) projected.google_listing = navigation.google_listing
  if (!projected.google && !projected.directions && navigation.apple) projected.apple = navigation.apple
  return Object.keys(projected).length ? projected : undefined
}

/**
 * Pure ALLOWLIST stale projection.
 *
 * Constructs a brand-new Station carrying ONLY non-tariff structural fields (identity,
 * operator/network, coordinates/address/distance, hardware connectors/power, Maps URL,
 * safe structural source URL/license/attribution metadata). All pricing, tariff, free-claim,
 * parking-note/claim, source_details prose, sources[].evidence, EV cost inputs, and upstream
 * decision labels/reasons are omitted by construction rather than regex-filtered.
 */
export function projectStationForStaleDisplay(station: Station): Station {
  const projected: Station = {
    ...pickDefined(station, STATION_SCALAR_ALLOWLIST),
    id: station.id,
    name: normalizeStaleName(station.name),
    lat: station.lat,
    lon: station.lon,
    lead: station.lead,
    cache_stale: true,
    stale_projected: true,
    verification: {
      location_verified: station.verification?.location_verified,
      route_checked: station.verification?.route_checked,
      live_verified: false,
      price_verified: false,
    },
    decision: {
      level: 'verify',
      label: 'Verify on site',
      reason: STALE_FRESHNESS_MESSAGE,
    },
  }

  if (station.owner?.name) projected.owner = { name: station.owner.name }
  if (station.raw?.operator) projected.raw = { operator: station.raw.operator }
  if (station.connector_labels?.length) projected.connector_labels = [...station.connector_labels]
  if (station.connectors?.length) projected.connectors = station.connectors.map(allowlistConnector)
  const summary = allowlistConnectorSummary(station.connector_summary)
  if (summary) projected.connector_summary = summary

  const reliability = normalizeStaleReliability(station)
  if (reliability) projected.reliability = reliability

  const primarySource = allowlistSourceRef(station.primary_source)
  if (primarySource) projected.primary_source = primarySource
  if (station.station_source === null) {
    projected.station_source = null
  } else {
    const stationSource = allowlistSourceRef(station.station_source)
    if (stationSource) projected.station_source = stationSource
  }
  if (station.sources?.length) {
    const sources = station.sources.map(allowlistSourceRef).filter((item): item is SourceRef => Boolean(item))
    if (sources.length) projected.sources = sources
  }

  const sourceDetails = allowlistSourceDetails(station.source_details)
  if (sourceDetails) projected.source_details = sourceDetails

  const access = allowlistAccess(station.access)
  if (access) projected.access = access

  const navigation = allowlistNavigation(station.navigation)
  if (navigation) projected.navigation = navigation

  return projected
}

/** Healthy mixed-live responses keep live authority on fresh rows despite cache.stale === true. */
export function isHealthyMixedLiveResponse(response?: ChargersResponse): boolean {
  return response?.cache?.mixed_live === true && response?.cache?.fresh_live_authority === true
}

/** True when a /api/chargers payload itself carries no trustworthy live/current freshness. */
export function isResponseGloballyStale(response?: ChargersResponse): boolean {
  if (!response) return false
  const cache = response.cache
  if (response.meta?.offline === true || cache?.offline === true) return true
  if (isHealthyMixedLiveResponse(response)) return false
  if (cache?.stale === true && cache.fresh_live_authority !== true) return true
  if (cache?.live_failed === true && cache.fresh_live_authority !== true) return true
  return false
}

/** Cancelled/aborted queries must never trip false outages. */
export function isCancelledQueryError(error: unknown): boolean {
  if (isCancelledError(error)) return true
  return error instanceof TransportError && error.kind === 'cancelled'
}

function queryChargersMode(queryKey: readonly unknown[]): FreshnessMode | null {
  return queryKey[0] === 'chargers' && (queryKey[1] === 'overview' || queryKey[1] === 'live') ? queryKey[1] : null
}

const isStationDetailsKey = (queryKey: readonly unknown[]): boolean => queryKey[0] === 'station-details'
const isSnapshotConflictError = (error: unknown): boolean => error instanceof TransportError && error.status === 409

function queryHasNonCancelledError(query: Query): boolean {
  const { status, error, fetchFailureCount, fetchFailureReason } = query.state
  if (status === 'error' && !isCancelledQueryError(error)) return true
  return fetchFailureCount > 0 && fetchFailureReason != null && !isCancelledQueryError(fetchFailureReason)
}

const readBrowserOffline = (): boolean =>
  !onlineManager.isOnline() || (typeof navigator !== 'undefined' && navigator.onLine === false)

function buildFreshnessStore(queryClient: QueryClient, autoAttach: boolean): FreshnessStore {
  const listeners = new Set<() => void>()
  let offline = false
  const awaitingRecoveryModes = new Set<FreshnessMode>()
  let snapshotInvalidated = false
  const outageModes = new Set<FreshnessMode>()
  let invalidatingRecovery = false
  let attached = false
  let destroyed = false
  let unsubCache: (() => void) | null = null
  let unsubOnlineManager: (() => void) | null = null

  const makeSnapshot = (): FreshnessSnapshot => ({
    offline,
    awaitingOnlineRecovery: awaitingRecoveryModes.size > 0,
    awaitingRecoveryModes: new Set(awaitingRecoveryModes),
    snapshotInvalidated,
    outageModes: new Set(outageModes),
  })

  const markOfflineAwaitingRecovery = (): boolean => {
    const changed = !offline || !awaitingRecoveryModes.has('overview') || !awaitingRecoveryModes.has('live')
    offline = true
    awaitingRecoveryModes.add('overview')
    awaitingRecoveryModes.add('live')
    return changed
  }

  const scanInitialState = (): boolean => {
    let changed = false
    if (readBrowserOffline()) {
      if (markOfflineAwaitingRecovery()) changed = true
    } else if (offline) {
      offline = false
      changed = true
    }

    for (const query of queryClient.getQueryCache().getAll()) {
      const mode = queryChargersMode(query.queryKey)
      if (mode) {
        const stalePayload =
          query.state.status === 'success' &&
          isResponseGloballyStale(query.state.data as ChargersResponse | undefined)
        if ((queryHasNonCancelledError(query) || stalePayload) && !outageModes.has(mode)) {
          outageModes.add(mode)
          changed = true
        }
      } else if (isStationDetailsKey(query.queryKey)) {
        const err = query.state.status === 'error' ? query.state.error : query.state.fetchFailureReason
        if (err && !isCancelledQueryError(err) && isSnapshotConflictError(err) && !snapshotInvalidated) {
          snapshotInvalidated = true
          changed = true
        }
      }
    }
    return changed
  }

  scanInitialState()
  let snapshot = makeSnapshot()

  const emit = () => {
    snapshot = makeSnapshot()
    for (const listener of listeners) listener()
  }

  const invalidateAfterRecovery = (excludeQueryHash?: string) => {
    if (invalidatingRecovery || destroyed) return
    invalidatingRecovery = true
    try {
      void queryClient.invalidateQueries({
        queryKey: ['chargers'],
        predicate: (q) => q.queryHash !== excludeQueryHash,
      })
      void queryClient.invalidateQueries({ queryKey: ['overview'] })
      void queryClient.invalidateQueries({ queryKey: ['saved-chargers'] })
      void queryClient.invalidateQueries({ queryKey: ['station-details'] })
    } finally {
      invalidatingRecovery = false
    }
  }

  const handleOnlineChange = (isOnline: boolean) => {
    if (destroyed) return
    if (!isOnline) {
      if (markOfflineAwaitingRecovery()) emit()
      return
    }
    const wasOffline = offline
    offline = false
    if (wasOffline) {
      // Remain stale per mode until fresh online 200 responses arrive, and force active
      // queries to refetch even if their 30s staleTime has not elapsed.
      emit()
      invalidateAfterRecovery()
    }
  }

  const hasOtherActiveInMode = (mode: FreshnessMode, excludeQueryHash: string, predicate: (q: Query) => boolean): boolean =>
    queryClient.getQueryCache().getAll().some(
      (q) => q.queryHash !== excludeQueryHash && queryChargersMode(q.queryKey) === mode && q.getObserversCount() > 0 && predicate(q),
    )

  const handleCacheEvent = (event: QueryCacheNotifyEvent) => {
    if (destroyed) return
    if (event.type === 'added') {
      const mode = queryChargersMode(event.query.queryKey)
      if (mode && queryHasNonCancelledError(event.query) && !outageModes.has(mode)) {
        outageModes.add(mode)
        emit()
      }
      return
    }
    if (event.type !== 'updated') return

    const { query, action } = event
    const mode = queryChargersMode(query.queryKey)

    if (action.type === 'failed' || action.type === 'error') {
      if (isCancelledQueryError(action.error)) return
      if (mode) {
        if (!outageModes.has(mode)) {
          outageModes.add(mode)
          emit()
        }
      } else if (isStationDetailsKey(query.queryKey) && isSnapshotConflictError(action.error) && !snapshotInvalidated) {
        snapshotInvalidated = true
        emit()
      }
      return
    }

    if (action.type === 'success' && action.manual !== true && mode) {
      const data = (action.data ?? query.state.data) as ChargersResponse | undefined
      if (offline) return
      if (isResponseGloballyStale(data)) {
        if (!outageModes.has(mode)) {
          outageModes.add(mode)
          emit()
        }
        return
      }
      if (hasOtherActiveInMode(mode, query.queryHash, queryHasNonCancelledError)) return
      if (
        awaitingRecoveryModes.has(mode) &&
        hasOtherActiveInMode(mode, query.queryHash, (q) => q.state.isInvalidated && q.state.fetchStatus === 'fetching')
      ) {
        return
      }

      const recovering = outageModes.has(mode) || awaitingRecoveryModes.has(mode) || snapshotInvalidated
      outageModes.delete(mode)
      awaitingRecoveryModes.delete(mode)
      const otherMode: FreshnessMode = mode === 'overview' ? 'live' : 'overview'
      if (
        awaitingRecoveryModes.has(otherMode) &&
        !queryClient.getQueryCache().getAll().some((q) => queryChargersMode(q.queryKey) === otherMode)
      ) {
        awaitingRecoveryModes.delete(otherMode)
      }
      snapshotInvalidated = false
      if (recovering) {
        emit()
        invalidateAfterRecovery(query.queryHash)
      }
    }
  }

  const onWindowOffline = () => {
    if (onlineManager.isOnline()) onlineManager.setOnline(false)
    handleOnlineChange(false)
  }
  const onWindowOnline = () => {
    if (!onlineManager.isOnline()) onlineManager.setOnline(true)
    handleOnlineChange(true)
  }

  const attach = () => {
    if (attached || destroyed) return
    attached = true
    unsubCache = queryClient.getQueryCache().subscribe(handleCacheEvent)
    unsubOnlineManager = onlineManager.subscribe(handleOnlineChange)
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('offline', onWindowOffline)
      window.addEventListener('online', onWindowOnline)
    }
    if (scanInitialState()) emit()
  }

  const detach = () => {
    if (!attached) return
    attached = false
    unsubCache?.()
    unsubCache = null
    unsubOnlineManager?.()
    unsubOnlineManager = null
    if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
      window.removeEventListener('offline', onWindowOffline)
      window.removeEventListener('online', onWindowOnline)
    }
  }

  if (autoAttach) attach()

  return {
    getSnapshot: () => snapshot,
    subscribe: (listener) => {
      if (!autoAttach && listeners.size === 0) attach()
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
        if (!autoAttach && listeners.size === 0) detach()
      }
    },
    destroy: () => {
      if (destroyed) return
      destroyed = true
      detach()
      listeners.clear()
    },
  }
}

/**
 * Observe TanStack QueryCache, TanStack onlineManager, and browser online/offline events.
 * Scans already-errored queries on initialization so mount order cannot miss a prior failure.
 */
export function createFreshnessStore(queryClient: QueryClient): FreshnessStore {
  return buildFreshnessStore(queryClient, true)
}

export function isFreshnessStaleForMode(
  snapshot: FreshnessSnapshot,
  mode: FreshnessMode,
  effectiveData?: ChargersResponse,
): boolean {
  if (snapshot.offline || snapshot.snapshotInvalidated) return true
  if (snapshot.outageModes.has(mode) || snapshot.awaitingRecoveryModes.has(mode)) return true
  return isResponseGloballyStale(effectiveData)
}

const clientStores = new WeakMap<QueryClient, FreshnessStore>()

function getClientStore(queryClient: QueryClient): FreshnessStore {
  let store = clientStores.get(queryClient)
  if (!store) {
    store = buildFreshnessStore(queryClient, false)
    clientStores.set(queryClient, store)
  }
  return store
}

/** React hook binding the app to the active QueryClient's fail-closed freshness store. */
export function useFreshnessState(): FreshnessSnapshot {
  const queryClient = useQueryClient()
  const store = getClientStore(queryClient)
  return useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
}
