import { useContext, useSyncExternalStore } from 'react'
import { hashKey, QueryClientContext, useQueryClient, type Query, type QueryClient, type QueryKey } from '@tanstack/react-query'
import type { ChargersResponse, Station } from '../types'
import { TransportError } from './api'

export type FreshnessMode = 'overview' | 'live'
export type OutageReason = 'outage' | 'offline' | 'stale-fallback'
export interface ModeOutageState { outageVersion: number; outageAt: number; reason: OutageReason | null }

export interface FreshnessSnapshot {
  version: number
  modes: Record<FreshnessMode, ModeOutageState>
  recoveredVersion: Record<FreshnessMode, number>
  recoveredDetailsVersion: number
  rotation: { version: number; at: number; active: boolean }
  rotatedSnapshots: ReadonlySet<string>
  queryVersions: ReadonlyMap<string, number>
  responseVersions: WeakMap<ChargersResponse, number>
  detailVersions: WeakMap<Station, number>
}

interface FreshnessTracker {
  getSnapshot: () => FreshnessSnapshot
  subscribe: (l: () => void) => () => void
  dispose: () => void
}

const INVALIDATION_ROOTS = new Set(['chargers', 'overview', 'station-details', 'saved-chargers'])
const EMPTY_MODE: ModeOutageState = Object.freeze({ outageVersion: 0, outageAt: 0, reason: null })
const INITIAL_SNAPSHOT: FreshnessSnapshot = Object.freeze({
  version: 0,
  modes: Object.freeze({ overview: EMPTY_MODE, live: EMPTY_MODE }),
  recoveredVersion: Object.freeze({ overview: 0, live: 0 }),
  recoveredDetailsVersion: 0,
  rotation: Object.freeze({ version: 0, at: 0, active: false }),
  rotatedSnapshots: new Set<string>(),
  queryVersions: new Map<string, number>(),
  responseVersions: new WeakMap<ChargersResponse, number>(),
  detailVersions: new WeakMap<Station, number>(),
})
const trackers = new WeakMap<QueryClient, FreshnessTracker>()
const noopSubscribe = () => () => {}
const getInitialSnapshot = () => INITIAL_SNAPSHOT

export function isStaleFallbackResponse(res?: ChargersResponse | null): boolean {
  if (!res) return false
  const c = res.cache
  return res.meta?.offline === true || c?.offline === true
    || ((c?.stale === true || c?.live_failed === true) && c?.fresh_live_authority !== true)
}

const hasRotatedSnap = (res: ChargersResponse | undefined, rotated: ReadonlySet<string>) =>
  Boolean(res && rotated.size && [...(res.stations || []), ...(res.leads || [])].some((r) => typeof r?.detail_snapshot === 'string' && rotated.has(r.detail_snapshot)))

const queryMode = (k: QueryKey): FreshnessMode | null =>
  !Array.isArray(k) || !k.length ? null : k[0] === 'chargers' && (k[1] === 'overview' || k[1] === 'live') ? k[1] : k[0] === 'overview' ? 'overview' : null

const isDetailsKey = (k: QueryKey): k is readonly ['station-details', string, string] =>
  Array.isArray(k) && k[0] === 'station-details' && typeof k[1] === 'string'

export function maskStaleStation(st: Station): Station {
  if (st.price_stale && st.cache_stale && st.price_min === null && st.current_price_min === null && !st.is_free && !st.pricing && !st.price_evidence) return st
  return {
    ...st, cache_stale: true, price_stale: true,
    price_min: null, price_max: null, current_price_min: null, price_label: undefined,
    is_free: false, is_cheap: false, free_condition: undefined,
    pricing: undefined, price_window_status: undefined, price_evidence: undefined,
  }
}

export const maskStaleChargersResponse = (res: ChargersResponse): ChargersResponse => ({
  ...res, stations: (res.stations || []).map(maskStaleStation), leads: (res.leads || []).map(maskStaleStation),
})

export function isChargersResponseStale(snap: FreshnessSnapshot, mode: FreshnessMode, res?: ChargersResponse | null, key?: QueryKey): boolean {
  if (!res) return false
  if (isStaleFallbackResponse(res) || hasRotatedSnap(res, snap.rotatedSnapshots) || snap.modes[mode].outageVersion > 0 || snap.rotation.active) return true
  const minFresh = Math.max(snap.recoveredVersion[mode], snap.rotation.version)
  if (minFresh > 0) {
    const v = snap.responseVersions.get(res) ?? (key ? (snap.queryVersions.get(hashKey(key)) ?? 0) : 0)
    if (v < minFresh) return true
  }
  return false
}

export function resolveTrustBannerFlags(args: {
  effectiveData?: ChargersResponse | null
  responseMixedLive: boolean
  noLiveMatches: boolean
  upstreamStale: boolean
  modeHasOutage: boolean
  liveFailed: boolean
  hasVisibleCacheStaleRow: boolean
}): { stale: boolean; mixedLive: boolean } {
  const { effectiveData, responseMixedLive, noLiveMatches, upstreamStale, modeHasOutage, liveFailed, hasVisibleCacheStaleRow } = args
  const offline = effectiveData?.cache?.offline === true || effectiveData?.meta?.offline === true
  const stale =
    Boolean(effectiveData) && (
      effectiveData?.cache?.stale === true ||
      offline ||
      ((upstreamStale || modeHasOutage) && !liveFailed) ||
      (noLiveMatches && !liveFailed && hasVisibleCacheStaleRow)
    )
  const mixedLive =
    responseMixedLive &&
    !noLiveMatches &&
    !upstreamStale &&
    !modeHasOutage &&
    !offline
  return { stale, mixedLive }
}

export function isStationDetailsStale(snap: FreshnessSnapshot, st: Station, detail?: Station | null, detailSnap?: string): { stale: boolean; rotated: boolean } {
  const token = detailSnap ?? st.detail_snapshot
  const v = detail ? (snap.detailVersions.get(detail) ?? 0) : 0
  const minFresh = Math.max(snap.recoveredDetailsVersion, snap.rotation.version)
  const activeOutage = Math.max(snap.modes.overview.outageVersion, snap.modes.live.outageVersion)
  const ownOutage = (st.lead ? snap.modes.overview.outageVersion : snap.modes.live.outageVersion) > 0
  const rotated = Boolean(token && snap.rotatedSnapshots.has(token)) || snap.rotation.active || Boolean(detail && snap.rotation.version > 0 && v < snap.rotation.version)
  const stale = st.price_stale === true || rotated || ownOutage
    || Boolean(detail && activeOutage > 0 && v <= activeOutage)
    || Boolean(detail && minFresh > 0 && v < minFresh)
  return { stale, rotated }
}

export function ensureFreshnessTracker(client: QueryClient): FreshnessTracker {
  const existing = trackers.get(client)
  if (existing) return existing
  let seq = 0, invalidating = false, recoveredDetailsVersion = 0, rotation = { version: 0, at: 0, active: false }
  const listeners = new Set<() => void>()
  const modes: Record<FreshnessMode, ModeOutageState> = { overview: { ...EMPTY_MODE }, live: { ...EMPTY_MODE } }
  const recoveredVersion: Record<FreshnessMode, number> = { overview: 0, live: 0 }
  const rotatedSnapshots = new Set<string>(), queryVersions = new Map<string, number>()
  const responseVersions = new WeakMap<ChargersResponse, number>(), detailVersions = new WeakMap<Station, number>()

  const build = (): FreshnessSnapshot => ({
    version: seq,
    modes: { overview: { ...modes.overview }, live: { ...modes.live } },
    recoveredVersion: { ...recoveredVersion },
    recoveredDetailsVersion,
    rotation: { ...rotation },
    rotatedSnapshots: new Set(rotatedSnapshots),
    queryVersions: new Map(queryVersions),
    responseVersions,
    detailVersions,
  })
  let snapshot = build()
  const emit = () => { snapshot = build(); for (const l of listeners) l() }
  const markOutage = (m: FreshnessMode, reason: OutageReason, at = Date.now()) => { seq += 1; modes[m] = { outageVersion: seq, outageAt: at, reason } }
  const markRotation = (tok?: string, at = Date.now()) => { seq += 1; if (tok) rotatedSnapshots.add(tok); rotation = { version: seq, at, active: true } }
  const fbReason = (r: ChargersResponse): OutageReason => r.meta?.offline === true || r.cache?.offline === true ? 'offline' : 'stale-fallback'
  const is409 = (e: unknown) => e instanceof TransportError && e.status === 409

  const invalidatePreRecovery = (v: number, hash: string) => {
    if (invalidating) return
    invalidating = true
    try {
      void client.invalidateQueries({
        predicate: (q: Query) => {
          const root = Array.isArray(q.queryKey) ? q.queryKey[0] : null
          return typeof root === 'string' && INVALIDATION_ROOTS.has(root) && q.queryHash !== hash && (queryVersions.get(q.queryHash) ?? 0) < v
        },
      })
    } finally { invalidating = false }
  }

  for (const q of client.getQueryCache().getAll()) {
    const m = queryMode(q.queryKey)
    if (m && q.state.status === 'success' && q.state.data) {
      const r = q.state.data as ChargersResponse
      if (isStaleFallbackResponse(r)) markOutage(m, fbReason(r), q.state.dataUpdatedAt || Date.now())
      else { seq += 1; queryVersions.set(q.queryHash, seq); responseVersions.set(r, seq) }
    } else if (isDetailsKey(q.queryKey)) {
      if (q.state.status === 'error' && is409(q.state.error)) markRotation(typeof q.queryKey[2] === 'string' ? q.queryKey[2] : undefined, q.state.errorUpdatedAt || Date.now())
      else if (q.state.status === 'success' && q.state.data) { seq += 1; queryVersions.set(q.queryHash, seq); detailVersions.set(q.state.data as Station, seq) }
    }
  }
  if (seq > 0) emit()

  const unsub = client.getQueryCache().subscribe((ev) => {
    if (ev.type !== 'updated') return
    const { query: q, action: a } = ev, k = q.queryKey, m = queryMode(k)
    if (m) {
      if (a.type === 'failed' || a.type === 'error') {
        if (!(a.error instanceof TransportError && a.error.kind === 'cancelled')) { markOutage(m, 'outage'); emit() }
      } else if (a.type === 'pause') {
        markOutage(m, 'offline'); emit()
      } else if (a.type === 'success' && a.data) {
        const res = a.data as ChargersResponse
        if (a.manual) { seq += 1; queryVersions.set(q.queryHash, seq); responseVersions.set(res, seq); emit(); return }
        if (isStaleFallbackResponse(res)) { markOutage(m, fbReason(res)); emit(); return }
        if (hasRotatedSnap(res, rotatedSnapshots)) { if (!rotation.active) { markRotation(); emit() }; return }
        seq += 1
        const v = seq
        queryVersions.set(q.queryHash, v); responseVersions.set(res, v)
        const recovered = modes[m].outageVersion > 0 || rotation.active
        if (modes[m].outageVersion > 0) modes[m] = { ...EMPTY_MODE }
        if (rotation.active) rotation = { ...rotation, active: false }
        if (recovered) {
          recoveredVersion.overview = Math.max(recoveredVersion.overview, v)
          recoveredVersion.live = Math.max(recoveredVersion.live, v)
          recoveredDetailsVersion = Math.max(recoveredDetailsVersion, v)
        }
        emit()
        if (recovered) invalidatePreRecovery(v, q.queryHash)
      }
      return
    }
    if (isDetailsKey(k)) {
      if ((a.type === 'failed' || a.type === 'error') && is409(a.error)) { markRotation(typeof k[2] === 'string' ? k[2] : undefined); emit() }
      else if (a.type === 'success' && a.data) { seq += 1; queryVersions.set(q.queryHash, seq); detailVersions.set(a.data as Station, seq); emit() }
      return
    }
    if (Array.isArray(k) && k[0] === 'saved-chargers' && a.type === 'success') { seq += 1; queryVersions.set(q.queryHash, seq) }
  })

  const tracker: FreshnessTracker = {
    getSnapshot: () => snapshot,
    subscribe: (l) => { listeners.add(l); return () => { listeners.delete(l) } },
    dispose: () => { unsub(); listeners.clear(); trackers.delete(client) },
  }
  trackers.set(client, tracker)
  return tracker
}

export function useUpstreamFreshness(): FreshnessSnapshot {
  const tracker = ensureFreshnessTracker(useQueryClient())
  return useSyncExternalStore(tracker.subscribe, tracker.getSnapshot, tracker.getSnapshot)
}

export function useOptionalUpstreamFreshness(): { snapshot: FreshnessSnapshot | null; client: QueryClient | undefined } {
  const client = useContext(QueryClientContext)
  const tracker = client ? ensureFreshnessTracker(client) : null
  const snapshot = useSyncExternalStore(
    tracker ? tracker.subscribe : noopSubscribe,
    tracker ? tracker.getSnapshot : getInitialSnapshot,
    tracker ? tracker.getSnapshot : getInitialSnapshot,
  )
  return { snapshot: client ? snapshot : null, client }
}
