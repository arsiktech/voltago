import { useSyncExternalStore } from 'react'
import { hashKey, type QueryCacheNotifyEvent, type QueryClient, type QueryKey } from '@tanstack/react-query'
import type { Bbox, ChargersResponse, Coords, Filters, Station } from '../types'
import { TransportError } from './api'
import { discoveryRows } from './discovery'
import { inViewport, isMapLocationVerified, isRouteReady, passesFilters, sortNearbyBySafetyAndDistance } from './format'
import type { SavedCharger } from './savedChargers'

export type ChargerMode = 'live' | 'overview'
export interface AreaScope { bbox: Bbox | null; excludeBalearics: boolean; balearicBbox: Bbox }
export interface QueryFreshnessState {
  readonly invalidatedSnapshots: ReadonlySet<string>
  readonly staleQueryVersions: ReadonlyMap<string, number>
  readonly modeFailedAt: ReadonlyMap<ChargerMode, number>
  readonly failedQueryVersions: ReadonlyMap<string, number>
}
export interface ProjectedFinderState {
  isStale: boolean; allRows: Station[]; listRows: Station[]; mapRows: Station[]; routeReadyRows: Station[]
  saved: { cards: Station[]; outsideAreaIds: ReadonlySet<string>; nonSelectableIds: ReadonlySet<string>; unresolved: SavedCharger[]; hasFilteredOut: boolean }
}

export const maskStaleStation = (st: Station): Station => st.cache_stale && st.price_stale ? st : { ...st, cache_stale: true, price_stale: true }
export const asOutsideAreaSavedRow = (st: Station): Station => ({
  ...st, lead: true, distance_km: undefined, drive_eta_min_est: undefined,
  verification: st.verification ? { ...st.verification, live_verified: false } : st.verification,
})
export const isInSearchArea = (st: Station, s: AreaScope): boolean =>
  inViewport(st, s.bbox) && !(s.excludeBalearics && typeof st.lat === 'number' && typeof st.lon === 'number' && inViewport(st, s.balearicBbox))
export const isResponseStaleFallback = (d: unknown): boolean => {
  const r = d as ChargersResponse | undefined
  return Boolean(r && typeof r === 'object' && (r.meta?.offline || r.cache?.offline || ((r.cache?.stale || r.cache?.live_failed) && !r.cache?.fresh_live_authority)))
}

const EMPTY: QueryFreshnessState = { invalidatedSnapshots: new Set(), staleQueryVersions: new Map(), modeFailedAt: new Map(), failedQueryVersions: new Map() }
interface Store { subscribe: (fn: () => void) => () => void; getSnapshot: () => QueryFreshnessState }
const stores = new WeakMap<QueryClient, Store>()
const isErr = (e: unknown, p: (err: TransportError) => boolean) => e instanceof TransportError && p(e)
const queryMode = (k: QueryKey): ChargerMode | null => k[0] === 'chargers' && (k[1] === 'live' || k[1] === 'overview') ? k[1] : null

function createStore(client: QueryClient): Store {
  let state = EMPTY, unsub: (() => void) | null = null
  const ls = new Set<() => void>(), emit = (next: QueryFreshnessState) => { state = next; ls.forEach((fn) => fn()) }
  const vers = (base: ReadonlyMap<string, number>) => {
    const m = new Map(base)
    for (const q of client.getQueryCache().getAll()) if (q.queryKey[0] === 'chargers' || q.queryKey[0] === 'saved-chargers') m.set(q.queryHash, q.state.dataUpdateCount)
    return m
  }
  const modeVers = (base: ReadonlyMap<string, number>, mode: ChargerMode) => {
    const m = new Map(base)
    for (const q of client.getQueryCache().getAll()) if (queryMode(q.queryKey) === mode) m.set(q.queryHash, q.state.dataUpdateCount)
    return m
  }
  const syncInit = () => {
    const snaps = new Set(state.invalidatedSnapshots), mf = new Map(state.modeFailedAt), fqv = new Map(state.failedQueryVersions)
    const maxFail: Partial<Record<ChargerMode, number>> = {}, maxOk: Partial<Record<ChargerMode, number>> = {}
    let rotChanged = false, modeChanged = false
    for (const q of client.getQueryCache().getAll()) {
      const s = q.queryKey[2]
      if (q.queryKey[0] === 'station-details' && q.state.status === 'error' && isErr(q.state.error, (e) => e.status === 409) && typeof s === 'string' && s && !snaps.has(s)) {
        snaps.add(s); rotChanged = true
      }
      const mode = queryMode(q.queryKey)
      if (!mode) continue
      const failed = (q.state.status === 'error' && !isErr(q.state.error, (e) => e.kind === 'cancelled')) || q.state.fetchStatus === 'paused' || (q.state.status === 'success' && isResponseStaleFallback(q.state.data))
      if (failed) maxFail[mode] = Math.max(maxFail[mode] ?? 0, q.state.errorUpdatedAt || 0, q.state.dataUpdatedAt || 0, 1)
      else if (q.state.status === 'success' && q.state.dataUpdatedAt > 0) maxOk[mode] = Math.max(maxOk[mode] ?? 0, q.state.dataUpdatedAt)
    }
    for (const mode of ['live', 'overview'] as const) {
      const failTs = maxFail[mode] ?? 0
      if (failTs > 0 && failTs >= (maxOk[mode] ?? 0) && mf.get(mode) !== failTs) {
        mf.set(mode, failTs); modeChanged = true
        for (const q of client.getQueryCache().getAll()) if (queryMode(q.queryKey) === mode && q.state.dataUpdatedAt <= failTs) fqv.set(q.queryHash, q.state.dataUpdateCount)
      }
    }
    if (rotChanged || modeChanged) emit({ ...state, invalidatedSnapshots: snaps, staleQueryVersions: rotChanged ? vers(state.staleQueryVersions) : state.staleQueryVersions, modeFailedAt: mf, failedQueryVersions: fqv })
  }
  const onEvent = (ev: QueryCacheNotifyEvent) => {
    const { invalidatedSnapshots: invS, staleQueryVersions: sv, modeFailedAt: mf0, failedQueryVersions: fqv0 } = state
    if (ev.type === 'removed') {
      const hasS = sv.has(ev.query.queryHash), hasF = fqv0.has(ev.query.queryHash)
      if (!hasS && !hasF) return
      const m = hasS ? new Map(sv) : sv; if (hasS) (m as Map<string, number>).delete(ev.query.queryHash)
      const f = hasF ? new Map(fqv0) : fqv0; if (hasF) (f as Map<string, number>).delete(ev.query.queryHash)
      return emit({ ...state, staleQueryVersions: m, failedQueryVersions: f })
    }
    if (ev.type !== 'updated') return
    const { query, action } = ev, [root, , third] = query.queryKey
    if (root === 'station-details') {
      const snap = typeof third === 'string' && third ? third : null
      if ((action.type === 'error' || action.type === 'failed') && isErr(action.error, (e) => e.status === 409)) {
        const snaps = new Set(invS); if (snap) snaps.add(snap)
        emit({ ...state, invalidatedSnapshots: snaps, staleQueryVersions: vers(sv) })
      } else if (action.type === 'success' && snap && invS.has(snap)) {
        const snaps = new Set(invS); snaps.delete(snap); emit({ ...state, invalidatedSnapshots: snaps })
      }
      return
    }
    if (root !== 'chargers' && root !== 'saved-chargers') return
    const mode = queryMode(query.queryKey)
    if (action.type === 'error' || action.type === 'failed' || action.type === 'pause') {
      if (!mode || (action.type !== 'pause' && isErr(action.error, (e) => e.kind === 'cancelled'))) return
      const ts = Math.max(mf0.get(mode) ?? 0, Date.now(), query.state.errorUpdatedAt || 0, query.state.dataUpdatedAt || 0)
      const mf = new Map(mf0); mf.set(mode, ts)
      emit({ ...state, modeFailedAt: mf, failedQueryVersions: modeVers(fqv0, mode) })
    } else if (action.type === 'success') {
      const m = sv.has(query.queryHash) ? new Map(sv) : null
      m?.delete(query.queryHash)
      const stale = mode ? isResponseStaleFallback(query.state.data) : false
      if (mode && stale) {
        const ts = Math.max(mf0.get(mode) ?? 0, Date.now(), query.state.dataUpdatedAt || 0)
        const mf = new Map(mf0); mf.set(mode, ts)
        return emit({ ...state, staleQueryVersions: m ?? sv, modeFailedAt: mf, failedQueryVersions: modeVers(fqv0, mode) })
      }
      const hadF = fqv0.has(query.queryHash), prevFail = mode ? mf0.get(mode) : undefined
      const clearsMode = Boolean(mode && prevFail !== undefined && query.state.dataUpdatedAt >= prevFail)
      if (!m && !hadF && !clearsMode) return
      const fqv = hadF ? new Map(fqv0) : fqv0
      if (hadF) (fqv as Map<string, number>).delete(query.queryHash)
      const mf = clearsMode ? new Map(mf0) : mf0
      if (clearsMode && mode) (mf as Map<string, number>).delete(mode)
      emit({ ...state, staleQueryVersions: m ?? sv, modeFailedAt: mf, failedQueryVersions: fqv })
      if (clearsMode && mode) {
        for (const q of client.getQueryCache().getAll()) {
          if (q.queryHash !== query.queryHash && queryMode(q.queryKey) === mode && fqv.has(q.queryHash)) q.invalidate()
        }
      }
    }
  }
  return {
    subscribe(fn) { ls.add(fn); if (!unsub) { syncInit(); unsub = client.getQueryCache().subscribe(onEvent) }; return () => { ls.delete(fn); if (!ls.size && unsub) { unsub(); unsub = null } } },
    getSnapshot: () => state,
  }
}

export const getFreshnessStore = (c: QueryClient): Store => { let s = stores.get(c); if (!s) { s = createStore(c); stores.set(c, s) }; return s }
export const useQueryFreshness = (c: QueryClient): QueryFreshnessState => { const s = getFreshnessStore(c); return useSyncExternalStore(s.subscribe, s.getSnapshot, s.getSnapshot) }
export const isModeOutageActive = (c: QueryClient, f: QueryFreshnessState, mode: ChargerMode, key: QueryKey, dataUpdatedAt: number, isPlaceholderData: boolean): boolean => {
  const failedAt = f.modeFailedAt.get(mode)
  if (failedAt !== undefined && (isPlaceholderData || dataUpdatedAt <= failedAt)) return true
  const h = hashKey(key), v = f.failedQueryVersions.get(h)
  return v !== undefined && c.getQueryCache().get(h)?.state.dataUpdateCount === v
}
export const isQueryInvalidatedByRotation = (c: QueryClient, f: QueryFreshnessState, key: QueryKey): boolean => {
  const h = hashKey(key), v = f.staleQueryVersions.get(h)
  return v !== undefined && c.getQueryCache().get(h)?.state.dataUpdateCount === v
}
export const hasRotatedQuery = (c: QueryClient, f: QueryFreshnessState, keys: readonly (QueryKey | false | null | undefined)[]): boolean =>
  keys.some((k) => Boolean(k) && isQueryInvalidatedByRotation(c, f, k as QueryKey))

export function missingSavedLookupIds(a: { signedIn: boolean; saved: SavedCharger[]; effectiveData?: ChargersResponse; inventoryLeads?: Station[]; instantLeads?: Station[]; scope: AreaScope }): string[] {
  if (!a.signedIn || !a.saved.length) return []
  const known = new Set<string>()
  for (const rs of [a.inventoryLeads, a.instantLeads, a.effectiveData?.stations, a.effectiveData?.leads]) for (const st of rs || []) if (isInSearchArea(st, a.scope)) known.add(st.id)
  return a.saved.filter((i) => !known.has(i.id)).map((i) => i.id)
}

/** ONE authoritative upstream freshness, area-scoping, and filter projection for all five views. */
export function projectFinderState(a: {
  effectiveData?: ChargersResponse; inventoryLeads?: Station[]; instantLeads?: Station[]; savedLookupStations?: Station[]; includeUnresolved: boolean
  filters: Filters; overview: boolean; originCoords: Coords | null; scope: AreaScope; showSaved: boolean; signedIn: boolean; saved: SavedCharger[]; newestFirst: boolean; globalStale: boolean; invalidatedSnapshots: ReadonlySet<string>
}): ProjectedFinderState {
  let isStale = a.globalStale
  const proj = (st: Station): Station => a.globalStale || (st.detail_snapshot && a.invalidatedSnapshots.has(st.detail_snapshot)) ? ((isStale = true), maskStaleStation(st)) : st
  const inA = (st: Station) => isInSearchArea(st, a.scope), keepF = (st: Station) => passesFilters(st, a.filters, '')
  const allRows = sortNearbyBySafetyAndDistance([...(a.effectiveData?.stations || []), ...(a.effectiveData?.leads || [])].map(proj), !a.overview ? a.originCoords : null)
  const inv = (a.inventoryLeads || []).map(proj), inst = (a.instantLeads || []).map(proj)
  const listRows = allRows.filter((st) => inA(st) && keepF(st))
  const savedIds = new Set(a.saved.map((i) => i.id)), keepS = (id: string) => !a.showSaved || (a.signedIn && savedIds.has(id))
  const mapRows = discoveryRows(inv, allRows).filter((st) => inA(st) && keepS(st.id) && keepF(st) && isMapLocationVerified(st))
  const routeReadyRows = listRows.filter((r) => isRouteReady(r) && keepS(r.id))

  const inById = new Map<string, Station>(), rank = new Map<string, number>(), lookById = new Map<string, Station>()
  for (const st of [...inv, ...inst]) if (inA(st)) inById.set(st.id, { ...st, lead: true })
  allRows.forEach((st, idx) => { if (inA(st)) { inById.set(st.id, st); rank.set(st.id, idx) } })
  for (const raw of a.savedLookupStations || []) if (!inById.has(raw.id)) lookById.set(raw.id, proj(asOutsideAreaSavedRow(raw)))

  const sIdx = new Map(a.saved.map((i, idx) => [i.id, idx])), inM: Station[] = [], outM: Station[] = [], unresolved: SavedCharger[] = []
  const outsideAreaIds = new Set<string>(), nonSelectableIds = new Set<string>()
  let known = 0
  if (a.showSaved && a.signedIn) {
    for (const item of a.saved) {
      const loc = inById.get(item.id), rem = !loc ? lookById.get(item.id) : undefined
      if (loc) { known++; if (keepF(loc)) inM.push(loc) }
      else if (rem) { known++; nonSelectableIds.add(rem.id); if (!inA(rem)) outsideAreaIds.add(rem.id); if (keepF(rem)) outM.push(rem) }
      else if (a.includeUnresolved) unresolved.push(item)
    }
  }
  const byS = (x: Station, y: Station) => (sIdx.get(x.id) ?? 0) - (sIdx.get(y.id) ?? 0)
  const cards = a.newestFirst ? [...inM, ...outM].sort(byS) : [...[...inM].sort((x, y) => (rank.get(x.id) ?? 1e9) - (rank.get(y.id) ?? 1e9) || byS(x, y)), ...outM]
  return { isStale, allRows, listRows, mapRows, routeReadyRows, saved: { cards, outsideAreaIds, nonSelectableIds, unresolved, hasFilteredOut: known > cards.length } }
}
