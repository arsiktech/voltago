import { useSyncExternalStore } from 'react'
import { hashKey, isCancelledError, onlineManager, useQueryClient, type Query, type QueryCacheNotifyEvent, type QueryClient } from '@tanstack/react-query'
import type {
  AccessProfile,
  ChargersResponse,
  Connector,
  ConnectorSummary,
  ParkingProfile,
  SourceDetails,
  SourceRef,
  Station,
} from '../types'
import { TransportError } from './api'
import { publicWebUrl, sanePowerKw } from './format'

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
  /** Monotonic per-mode freshness watermark raised on every outage, offline transition, or 409. */
  readonly modeMinFreshEpoch: Readonly<Record<FreshnessMode, number>>
  /** Wall-clock recovery/outage timestamp per mode for dataUpdatedAt checks. */
  readonly modeRecoveryAt: Readonly<Record<FreshnessMode, number>>
  /** Latest epoch at which each exact queryHash completed a fresh online 200 response. */
  readonly queryFreshEpoch: ReadonlyMap<string, number>
}

export interface QueryFreshnessMeta {
  isPlaceholderData?: boolean
  dataUpdatedAt?: number
  isError?: boolean
  isPaused?: boolean
  failureCount?: number
}

export interface FreshnessStore {
  getSnapshot: () => FreshnessSnapshot
  subscribe: (listener: () => void) => () => void
  destroy: () => void
}

const SYNTHETIC_OSM_FREE_NAME = /^osm\s+free\s+charging\s+station$/i

/** Tariff/price/currency/free/paid-parking claim matcher for neutralizing embedded stale prose. */
const STALE_TARIFF_CLAIM_RE =
  /(?:[€£$]|\b(?:eur(?:os?)?|usd|gbp)\b|\/kwh\b|\/\s*h(?:our|ora)?\b|\bper\s+(?:kwh|h(?:our)?)\b|\bfree\b|\bgratis\b|gratu[iï]t\w*|tarif\w*|c[eè]ntim\w*|\bpago\b|pagament\w*|\bpaid\b|\bcheap\b|low[-\s]?cost|\boff[-\s]?peak\b|m[ií]nim\w*|\bsubscription\w*|\bsubscripci[oó]\w*|\bsuscripci[oó]\w*|fee\s*=\s*no|\bpaid\s+parking\b|\bfree\s+parking\b|\bparking\s+(?:gratis|free|gratu[iï]t\w*|de\s+pago|de\s+pagament))/i

const INLINE_RATE_RE =
  /(?:[€£$]\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*(?:[€£$]|eur(?:os?)?|usd|gbp))(?:\s*\/\s*(?:kwh|h(?:our|ora)?|min))?/gi

const INLINE_TARIFF_WORDS_RE =
  /\b(?:free|gratis|gratu[iï]t\w*|tarif\w*|c[eè]ntim\w*|de\s+pago|de\s+pagament|pago|pagament\w*|paid|cheap|low[-\s]?cost|off[-\s]?peak|m[ií]nim\w*|subscription\w*|subscripci[oó]\w*|suscripci[oó]\w*|eur(?:os?)?|usd|gbp)\b|fee\s*=\s*no|\/kwh\b|\/\s*h(?:our|ora)?\b|[€£$]/gi

const ALLOWED_STALE_PARKING_KINDS = new Set([
  'paid_or_metered',
  'time_limited_or_validated',
  'retail_parking',
  'facility_or_customer_parking',
  'street_or_municipal',
  'street_or_public',
  'unknown',
])

const ALLOWED_STALE_LICENSES = new Map<string, string>([
  ['cc by 4.0', 'CC BY 4.0'],
  ['cc by-sa 4.0', 'CC BY-SA 4.0'],
  ['cc by 3.0', 'CC BY 3.0'],
  ['cc0 1.0', 'CC0 1.0'],
  ['odbl', 'ODbL'],
  ['odbl 1.0', 'ODbL 1.0'],
  ['open database license', 'Open Database License'],
  ['zaragoza municipal open-data reuse conditions', 'Zaragoza municipal open-data reuse conditions'],
])

const ISO_TIMESTAMP_RE =
  /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/

const STATION_SCALAR_ALLOWLIST = [
  'detail_snapshot', 'distance_km', 'drive_eta_min_est',
  'tesla_ok', 'fast', 'max_power_kw', 'connector_count', 'total_evse',
] as const satisfies ReadonlyArray<keyof Station>

const CONNECTOR_HARDWARE_PATTERNS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\btesla\s*ccs\b/i, 'Tesla CCS'],
  [/\b(?:ccs\s*2|ccs\s*combo\s*2|combo\s*2|iec[\s_-]*62196[\s_-]*(?:3|t2[\s_-]*combo)|ccs)\b/i, 'CCS2'],
  [/\b(?:ccs\s*1|ccs\s*combo\s*1|combo\s*1|iec[\s_-]*62196[\s_-]*t1[\s_-]*combo)\b/i, 'CCS1'],
  [/\b(?:type\s*2|tipo\s*2|t2|mennekes|iec[\s_-]*62196[\s_-]*2|iec[\s_-]*62196[\s_-]*t2)\b/i, 'Type 2'],
  [/\b(?:type\s*1|tipo\s*1|t1|j1772|sae[\s_-]*j1772|iec[\s_-]*62196[\s_-]*t1)\b/i, 'Type 1'],
  [/\bchademo\b/i, 'CHAdeMO'],
  [/\b(?:nacs|j3400|sae[\s_-]*j3400)\b/i, 'NACS'],
  [/\btesla\b/i, 'Tesla'],
  [/\b(?:schuko|domestic[\s_-]*f)\b/i, 'Schuko'],
  [/\b(?:wall[\s_-]*outlet|domestic)\b/i, 'Wall outlet'],
]

function pickDefined<T extends object, K extends keyof T>(source: T, keys: readonly K[]): Partial<Pick<T, K>> {
  const out: Partial<Pick<T, K>> = {}
  for (const key of keys) {
    if (source[key] !== undefined) out[key] = source[key]
  }
  return out
}

/** Map raw connector type/label strictly to a closed hardware standard enum (never free-text prose). */
function canonicalHardwareConnectorLabel(raw?: string | null): string | null {
  if (typeof raw !== 'string') return null
  const clean = raw.replace(/\s+/g, ' ').trim()
  if (!clean) return null
  for (const [pattern, canonical] of CONNECTOR_HARDWARE_PATTERNS) {
    if (pattern.test(clean)) return canonical
  }
  return null
}

/**
 * Strip embedded tariff, price, currency, free, and paid-parking phrases from stale display labels.
 * For operator/network fields (`allowInlineStrip = false`), drop tariff-bearing segments wholly so
 * strings like "Parking gratis 2 h" are omitted rather than mangled into residual parking claims.
 */
function sanitizeStaleLabel(raw?: string | null, allowInlineStrip = false): string | undefined {
  if (typeof raw !== 'string') return undefined
  const clean = raw.replace(/\s+/g, ' ').trim()
  if (!clean) return undefined
  if (SYNTHETIC_OSM_FREE_NAME.test(clean)) return 'OSM charging station'
  if (!STALE_TARIFF_CLAIM_RE.test(clean)) return clean

  // Strip parenthetical / bracketed clauses carrying tariff or price claims.
  const withoutParens = clean
    .replace(/\([^)]*\)|\[[^\]]*\]/g, (group) => (STALE_TARIFF_CLAIM_RE.test(group) ? '' : group))
    .replace(/\s+/g, ' ')
    .trim()

  // Split on structural delimiters and drop any segment containing a tariff/price/free claim.
  const segments = withoutParens
    .split(/\s+[–—\-|·•]\s+|[,;]+/)
    .map((part) => part.trim())
    .filter((part) => part.length > 0 && !STALE_TARIFF_CLAIM_RE.test(part))

  if (segments.length > 0) {
    const joined = segments.join(' · ').trim()
    if (joined && !STALE_TARIFF_CLAIM_RE.test(joined)) return joined
  }

  if (!allowInlineStrip) return undefined

  // Last-resort inline neutralization for single-segment station names without delimiters.
  const stripped = withoutParens
    .replace(INLINE_RATE_RE, '')
    .replace(INLINE_TARIFF_WORDS_RE, '')
    .replace(/^[\s–—\-|·•,:;/]+|[\s–—\-|·•,:;/]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim()

  if (!stripped || STALE_TARIFF_CLAIM_RE.test(stripped)) return undefined
  // Reject residual duration/parking/charging-only fragments like "Parking 2 h" or "parking".
  if (/^(?:parking|car\s*park|aparcamiento|aparcament|charging|recarga|c[àa]rrega)?(?:\s*\d+\s*h(?:ours?|oras?)?)?$/i.test(stripped)) {
    return undefined
  }
  return stripped
}

function normalizeStaleName(name?: string): string {
  return sanitizeStaleLabel(name, true) ?? 'Charging station'
}

function normalizeStaleReliability(station: Station): string | undefined {
  if (!station.lead) return undefined
  const raw = (station.reliability || '').toLowerCase()
  if (raw.startsWith('official')) return 'official'
  if (raw.includes('directory') || raw.includes('map') || raw.includes('locator')) return 'directory'
  return 'community'
}

function allowlistConnector(connector: Connector): Connector {
  const hardware =
    canonicalHardwareConnectorLabel(connector.type) ??
    canonicalHardwareConnectorLabel(connector.label) ??
    'Type not published'
  const projected: Connector = {
    type: hardware,
    label: hardware,
  }
  const power = sanePowerKw(connector.power_kw)
  if (power != null) projected.power_kw = power
  if (connector.count != null && Number.isInteger(connector.count) && connector.count > 0) {
    projected.count = connector.count
  }
  if (typeof connector.tesla_ok === 'boolean') projected.tesla_ok = connector.tesla_ok
  if (typeof connector.fast === 'boolean') projected.fast = connector.fast
  const safeUrl = publicWebUrl(connector.source_url)
  if (safeUrl) projected.source_url = safeUrl
  return projected
}

function allowlistConnectorSummary(summary?: ConnectorSummary): ConnectorSummary | undefined {
  if (!summary) return undefined
  const projected: ConnectorSummary = {}
  if (summary.total != null && Number.isInteger(summary.total) && summary.total >= 0) {
    projected.total = summary.total
  }
  const maxKw = sanePowerKw(summary.max_power_kw)
  if (maxKw != null) projected.max_power_kw = maxKw
  return Object.keys(projected).length ? projected : undefined
}

const CANONICAL_HOST_ATTRIBUTIONS: ReadonlyArray<readonly [string, string]> = [
  ['opendata-ajuntament.barcelona.cat', 'Ajuntament de Barcelona / Endolla'],
  ['endolla.barcelona', 'Ajuntament de Barcelona / Endolla'],
  ['endollabarcelona.cat', 'Ajuntament de Barcelona / Endolla'],
  ['geoportal.madrid.es', 'Ayuntamiento de Madrid'],
  ['datos.madrid.es', 'Ayuntamiento de Madrid'],
  ['zaragoza.es', 'Ayuntamiento de Zaragoza'],
  ['valencia.es', 'Ajuntament de València'],
  ['openstreetmap.org', '© OpenStreetMap contributors'],
  ['openchargemap.org', 'OpenChargeMap'],
  ['openchargemap.io', 'OpenChargeMap'],
  ['mapareve.es', 'MapaREVE'],
  ['gaiacharge.com', 'Gaia Charge'],
  ['electromaps.com', 'Electromaps'],
  ['chargemap.com', 'Chargemap'],
  ['repsol.es', 'Repsol'],
  ['canariasterecarga.com', 'Canarias te recarga'],
  ['fenieenergia.es', 'Feníe Energía — Red de recarga (public map)'],
  ['tesla.com', 'Tesla'],
  ['lidl.es', 'Lidl'],
  ['zunder.com', 'Zunder (Grupo Easycharger)'],
  ['spirii.com', 'Spirii'],
  ['consum.es', 'Consum'],
  ['mercadona.es', 'Mercadona'],
  ['dgt.es', 'DGT / MITECO — Punto de Acceso Nacional'],
  ['icaen.gencat.cat', "Institut Català d'Energia (ICAEN) — Generalitat de Catalunya"],
  ['idena.navarra.es', 'Gobierno de Navarra — IDENA'],
  ['jcyl.es', 'Junta de Castilla y León'],
]

const UNSAFE_ATTRIBUTION_WORDS_RE =
  /\b(?:parking|aparcamiento|aparcament|price|cost|rate|fee|hour|hora|min|charging|recarga|c[àa]rrega|complimentary|discount|promo|customer|client|member|guest|shopper|visitor|bonus|voucher|credit|contract|access|limit|overnight|night|weekend|euro|cent)\b/i

/**
 * Derive publisher attribution strictly from the verified public URL hostname when known;
 * only fall back to a short, non-numeric, punctuation-free publisher credit when paired with
 * a recognized open-data license. Never pass through free-text notes or parking/tariff claims.
 */
function allowlistAttribution(raw?: string, safeUrl?: string | null, license?: string): string | undefined {
  if (typeof raw !== 'string' || !raw.trim()) return undefined
  if (safeUrl) {
    const host = new URL(safeUrl).hostname.toLowerCase().replace(/^www\./, '')
    const canonical = CANONICAL_HOST_ATTRIBUTIONS.find(
      ([domain]) => host === domain || host.endsWith(`.${domain}`),
    )
    if (canonical) return canonical[1]
  }
  if (!license) return undefined
  if (/[\r\n]/.test(raw)) return undefined
  const clean = raw.replace(/\s+/g, ' ').trim()
  if (!clean || clean.length > 60 || clean.split(' ').length > 6) return undefined
  if (/\d/.test(clean) || /[.:;!?()[\]]/.test(clean)) return undefined
  if (STALE_TARIFF_CLAIM_RE.test(clean) || UNSAFE_ATTRIBUTION_WORDS_RE.test(clean)) return undefined
  return clean
}

function allowlistLicense(raw?: string): string | undefined {
  if (typeof raw !== 'string') return undefined
  return ALLOWED_STALE_LICENSES.get(raw.replace(/\s+/g, ' ').trim().toLowerCase())
}

function allowlistTimestamp(raw?: string): string | undefined {
  if (typeof raw !== 'string') return undefined
  const clean = raw.trim()
  return ISO_TIMESTAMP_RE.test(clean) ? clean : undefined
}

/** Preserve structural URL, closed license enum, structural publisher attribution & ISO timestamps ONLY. */
function allowlistSourceRef(source?: SourceRef | null): SourceRef | undefined {
  if (!source) return undefined
  const projected: SourceRef = {}
  const url = publicWebUrl(source.url)
  if (url) projected.url = url
  if (typeof source.kind === 'string' && /^[a-z0-9_-]{1,40}$/i.test(source.kind)) projected.kind = source.kind
  if (typeof source.quality === 'string' && /^[a-z0-9_-]{1,40}$/i.test(source.quality)) projected.quality = source.quality
  if (typeof source.exactness === 'string' && /^[a-z0-9_-]{1,40}$/i.test(source.exactness)) projected.exactness = source.exactness
  const license = allowlistLicense(source.license)
  if (license) projected.license = license
  const attribution = allowlistAttribution(source.attribution, url, license)
  if (attribution) projected.attribution = attribution
  const licenseUrl = publicWebUrl(source.license_url)
  if (licenseUrl) projected.license_url = licenseUrl
  const fetched = allowlistTimestamp(source.source_fetched_at)
  if (fetched) projected.source_fetched_at = fetched
  const published = allowlistTimestamp(source.source_published_at)
  if (published) projected.source_published_at = published
  const updated = allowlistTimestamp(source.source_last_updated)
  if (updated) projected.source_last_updated = updated
  return Object.keys(projected).length ? projected : undefined
}

function allowlistSourceDetails(details?: SourceDetails): SourceDetails | undefined {
  if (!details) return undefined
  const projected: SourceDetails = {}
  const url = publicWebUrl(details.source_url)
  if (url) projected.source_url = url
  if (details.connectors?.length) projected.connectors = details.connectors.map(allowlistConnector)
  if (details.connector_count != null && Number.isInteger(details.connector_count) && details.connector_count > 0) {
    projected.connector_count = details.connector_count
  }
  const maxKw = sanePowerKw(details.max_power_kw)
  if (maxKw != null) projected.max_power_kw = maxKw
  return Object.keys(projected).length ? projected : undefined
}

/** Preserve structural parking risk & retail/customer access enums ONLY (never notes, labels, or prices). */
function allowlistParking(parking?: ParkingProfile): ParkingProfile | undefined {
  if (!parking) return undefined
  const projected: ParkingProfile = {}
  const rawKind = (parking.kind || '').trim().toLowerCase()
  if (ALLOWED_STALE_PARKING_KINDS.has(rawKind)) {
    projected.kind = rawKind
  } else if (rawKind === 'free_parking') {
    projected.kind = 'unknown'
  }
  if (typeof parking.paid === 'boolean') projected.paid = parking.paid
  return Object.keys(projected).length ? projected : undefined
}

/** Preserve structural access level enum ONLY (never prose labels or notes). */
function allowlistAccess(access?: AccessProfile): AccessProfile | undefined {
  const level = (access?.level || '').toLowerCase()
  if (level === 'restricted' || level === 'customer' || level === 'public') {
    return { level }
  }
  return undefined
}

function allowlistNavigation(navigation?: Record<string, string>): Record<string, string> | undefined {
  if (!navigation) return undefined
  const projected: Record<string, string> = {}
  const google = publicWebUrl(navigation.google)
  const directions = publicWebUrl(navigation.directions)
  const listing = publicWebUrl(navigation.google_listing)
  if (google) projected.google = google
  if (directions) projected.directions = directions
  if (listing) projected.google_listing = listing
  if (!projected.google && !projected.directions) {
    const apple = publicWebUrl(navigation.apple)
    if (apple) projected.apple = apple
  }
  return Object.keys(projected).length ? projected : undefined
}

/**
 * Pure ALLOWLIST stale projection.
 *
 * Constructs a brand-new Station carrying ONLY non-tariff structural fields (identity,
 * sanitized operator/network, coordinates/address/distance, canonical hardware connector
 * enums + numeric power, structural parking/access safety enums, Maps URL, and safe source
 * URL/license/clean-publisher/timestamp metadata). All pricing, tariffs, free claims,
 * parking notes/claims, source_details prose, sources[].evidence, EV cost inputs, and
 * upstream decision labels/reasons are omitted by construction.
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

  const operator = sanitizeStaleLabel(station.operator, false)
  if (operator) projected.operator = operator
  const ownerName = sanitizeStaleLabel(station.owner?.name, false)
  if (ownerName) projected.owner = { name: ownerName }
  const rawOperator = sanitizeStaleLabel(station.raw?.operator, false)
  if (rawOperator) projected.raw = { operator: rawOperator }
  const city = sanitizeStaleLabel(station.city, false)
  if (city) projected.city = city
  const address = sanitizeStaleLabel(station.address, false)
  if (address) projected.address = address

  if (station.connector_labels?.length) {
    const labels = [...new Set(
      station.connector_labels
        .map(canonicalHardwareConnectorLabel)
        .filter((label): label is string => Boolean(label)),
    )]
    if (labels.length) projected.connector_labels = labels
  }
  if (station.connectors?.length) projected.connectors = station.connectors.map(allowlistConnector)
  const summary = allowlistConnectorSummary(station.connector_summary)
  if (summary) projected.connector_summary = summary

  const reliability = normalizeStaleReliability(station)
  if (reliability) projected.reliability = reliability

  const sourceUrl = publicWebUrl(station.source_url)
  if (sourceUrl) projected.source_url = sourceUrl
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

  const parking = allowlistParking(station.parking)
  if (parking) projected.parking = parking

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
  let epoch = 0
  const modeMinFreshEpoch: Record<FreshnessMode, number> = { overview: 0, live: 0 }
  const modeRecoveryAt: Record<FreshnessMode, number> = { overview: 0, live: 0 }
  const queryFreshEpoch = new Map<string, number>()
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
    modeMinFreshEpoch: { ...modeMinFreshEpoch },
    modeRecoveryAt: { ...modeRecoveryAt },
    queryFreshEpoch: new Map(queryFreshEpoch),
  })

  const raiseModesWatermark = (modes: readonly FreshnessMode[]) => {
    epoch += 1
    const now = Date.now()
    for (const mode of modes) {
      modeMinFreshEpoch[mode] = epoch
      modeRecoveryAt[mode] = now
    }
  }

  const markOfflineAwaitingRecovery = (): boolean => {
    const changed = !offline || !awaitingRecoveryModes.has('overview') || !awaitingRecoveryModes.has('live')
    offline = true
    awaitingRecoveryModes.add('overview')
    awaitingRecoveryModes.add('live')
    if (changed) raiseModesWatermark(['overview', 'live'])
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
          raiseModesWatermark([mode])
          changed = true
        }
      } else if (isStationDetailsKey(query.queryKey)) {
        const err = query.state.status === 'error' ? query.state.error : query.state.fetchFailureReason
        if (err && !isCancelledQueryError(err) && isSnapshotConflictError(err) && !snapshotInvalidated) {
          snapshotInvalidated = true
          raiseModesWatermark(['overview', 'live'])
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

  const invalidateAfterRecovery = (excludeQueryHash?: string, onlyMode?: FreshnessMode) => {
    if (invalidatingRecovery || destroyed) return
    invalidatingRecovery = true
    try {
      void queryClient.invalidateQueries({
        queryKey: ['chargers'],
        predicate: (q) => q.queryHash !== excludeQueryHash && (!onlyMode || queryChargersMode(q.queryKey) === onlyMode),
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
      if (mode && queryHasNonCancelledError(event.query)) {
        outageModes.add(mode)
        raiseModesWatermark([mode])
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
        outageModes.add(mode)
        raiseModesWatermark([mode])
        emit()
      } else if (isStationDetailsKey(query.queryKey) && isSnapshotConflictError(action.error)) {
        snapshotInvalidated = true
        raiseModesWatermark(['overview', 'live'])
        emit()
      }
      return
    }

    if (action.type === 'success' && action.manual !== true && mode) {
      const data = (action.data ?? query.state.data) as ChargersResponse | undefined
      if (offline) return
      if (isResponseGloballyStale(data)) {
        outageModes.add(mode)
        raiseModesWatermark([mode])
        emit()
        return
      }
      if (hasOtherActiveInMode(mode, query.queryHash, queryHasNonCancelledError)) return
      if (
        awaitingRecoveryModes.has(mode) &&
        hasOtherActiveInMode(mode, query.queryHash, (q) => q.state.isInvalidated && q.state.fetchStatus === 'fetching')
      ) {
        return
      }

      const prevEpoch = queryFreshEpoch.get(query.queryHash) ?? 0
      const upgradedQuery = prevEpoch < modeMinFreshEpoch[mode]
      queryFreshEpoch.set(query.queryHash, epoch)

      const wasSnapshotInvalidated = snapshotInvalidated
      const recovering = outageModes.has(mode) || awaitingRecoveryModes.has(mode) || wasSnapshotInvalidated
      outageModes.delete(mode)
      awaitingRecoveryModes.delete(mode)
      const otherMode: FreshnessMode = mode === 'overview' ? 'live' : 'overview'
      if (
        awaitingRecoveryModes.has(otherMode) &&
        !queryClient.getQueryCache().getAll().some((q) => queryChargersMode(q.queryKey) === otherMode)
      ) {
        awaitingRecoveryModes.delete(otherMode)
      }
      // Clearing snapshotInvalidated only unblocks queries that have themselves landed a
      // post-409 200; every pre-409 query hash remains masked via modeMinFreshEpoch.
      snapshotInvalidated = false
      if (recovering || upgradedQuery) {
        emit()
        if (recovering) invalidateAfterRecovery(query.queryHash, wasSnapshotInvalidated ? undefined : mode)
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

/**
 * Evaluate whether a specific query key in `mode` must be projected as stale.
 * Enforces both mode-level outage/offline flags and per-query post-recovery watermarks so
 * pre-outage cached filter entries cannot flash live/Free prices while their refetch is held.
 */
export function isQueryStaleForMode(
  snapshot: FreshnessSnapshot,
  mode: FreshnessMode,
  queryKey: readonly unknown[],
  effectiveData?: ChargersResponse,
  meta?: QueryFreshnessMeta,
): boolean {
  if (snapshot.offline || snapshot.snapshotInvalidated) return true
  if (snapshot.outageModes.has(mode) || snapshot.awaitingRecoveryModes.has(mode)) return true
  if (meta?.isError || meta?.isPaused || (meta?.failureCount ?? 0) > 0) return true
  if (isResponseGloballyStale(effectiveData)) return true

  const minEpoch = snapshot.modeMinFreshEpoch[mode]
  if (minEpoch > 0) {
    if (meta?.isPlaceholderData) return true
    const freshEpoch = snapshot.queryFreshEpoch.get(hashKey(queryKey)) ?? 0
    if (freshEpoch < minEpoch) return true
    const minUpdatedAt = snapshot.modeRecoveryAt[mode]
    if (minUpdatedAt > 0 && meta?.dataUpdatedAt != null && meta.dataUpdatedAt < minUpdatedAt) {
      return true
    }
  }
  return false
}

export function isFreshnessStaleForMode(
  snapshot: FreshnessSnapshot,
  mode: FreshnessMode,
  effectiveData?: ChargersResponse,
  queryKey?: readonly unknown[],
  meta?: QueryFreshnessMeta,
): boolean {
  if (queryKey) return isQueryStaleForMode(snapshot, mode, queryKey, effectiveData, meta)
  if (snapshot.offline || snapshot.snapshotInvalidated) return true
  if (snapshot.outageModes.has(mode) || snapshot.awaitingRecoveryModes.has(mode)) return true
  return isResponseGloballyStale(effectiveData)
}

/** Unified fail-closed row boundary: project every stale-mode row AND every cache_stale row (lead or live). */
export function projectStationRowForDisplay(station: Station, staleActive: boolean): Station {
  if (staleActive || station.cache_stale === true) return projectStationForStaleDisplay(station)
  return station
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
