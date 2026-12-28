import { stationTitle } from '../lib/provider'
import { stationSourceAction } from '../lib/stationSource'
import { Component, lazy, memo, Suspense, useId, useRef, useState, type ReactNode } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import {
  ChevronDown,
  ExternalLink,
  MapPin,
  Navigation,
  Plug,
  SquareParking,
  Zap,
} from 'lucide-react'
import type { Station } from '../types'
import {
  availability,
  cityLabel,
  displayName,
  distanceText,
  durationText,
  googleMapsLink,
  isParkingRisk,
  isRouteReady,
  mapsUrl,
  powerText,
  priceText,
  priceUnit,
  sourceTier,
  stationAgeText,
  TIER_META,
  tariffWindow,
} from '../lib/format'
import {
  countSwap,
  fadeSlide,
  liveMetricSwap,
  pressSpring,
  quickEase,
  smoothSpring,
  softSpring,
  staggerList,
  statusFlash,
} from '../lib/motion'
import { DecisionPill } from './DecisionPill'
import { ConnectorChips } from './ConnectorChips'
import { cardCautions, parkingText, stationPrice } from '../lib/stationPresentation'
const StationDetails = lazy(() => import('./StationDetails'))

/** Keep the card and its source/Maps actions usable if the optional chunk fails. */
class DetailsBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? (
      <div role="status" className="mt-3 text-sm text-muted">
        Details could not load. Check your connection and reload the page, or use the source link above.
      </div>
    ) : this.props.children
  }
}

function Fact({
  icon: Icon,
  children,
  warn,
}: {
  icon: typeof Zap
  children: React.ReactNode
  warn?: boolean
}) {
  return (
    <span
      className="inline-flex items-center gap-1 text-xs font-medium"
      style={{ color: warn ? 'var(--check)' : 'var(--muted)' }}
    >
      <Icon size={13} className="flex-none" />
      {children}
    </span>
  )
}

function Dot({ color }: { color: string }) {
  return <span style={{ width: 7, height: 7, borderRadius: 999, background: color, flex: 'none' }} />
}

function PowerFact({ kw }: { kw: number | null }) {
  if (kw == null) return null
  return (
    <span className="inline-flex items-center gap-1 font-medium text-muted">
      <Zap size={13} /> up to {powerText(kw)}
    </span>
  )
}

function LiveNumber({ value }: { value: number }) {
  const reduceMotion = useReducedMotion()
  return (
    <span className="relative inline-grid min-w-[1.1ch] overflow-hidden align-baseline">
      <AnimatePresence initial={false} mode="popLayout">
        <motion.span key={value} variants={liveMetricSwap(Boolean(reduceMotion))} initial="hidden" animate="show" exit="exit">
          {value}
        </motion.span>
      </AnimatePresence>
    </span>
  )
}

/** Real-time port breakdown: how many connectors are free / in use / out of service right now. */
function AvailabilityRow({ st }: { st: Station }) {
  const reduceMotion = useReducedMotion()
  const a = availability(st)

  // Leads aren't live — no real-time occupancy to claim. Show static port count only.
  if (!a.live) {
    return (
      <motion.div
        data-availability="not-live"
        variants={fadeSlide(Boolean(reduceMotion), 4)}
        initial="hidden"
        animate="show"
        className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs font-semibold"
      >
        <span className="inline-flex items-center gap-1.5 text-muted">
          <Dot color="var(--muted)" /> Not live
        </span>
        {a.total != null && (
          <span className="inline-flex items-center gap-1 font-medium text-muted tabular-nums">
            <Plug size={13} /> {a.total} port{a.total === 1 ? '' : 's'}
          </span>
        )}
        <PowerFact kw={a.maxKw} />
      </motion.div>
    )
  }

  const hasCounts = a.available != null && a.total != null
  const occupied = a.busy ?? 0
  const out = a.out ?? 0

  return (
    <motion.div
      data-availability="live"
      variants={fadeSlide(Boolean(reduceMotion), 4)}
      initial="hidden"
      animate="show"
      className="relative mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 overflow-hidden rounded-lg text-xs font-semibold tabular-nums"
    >
      <AnimatePresence initial={false}>
        {hasCounts && (
          <motion.span
            key={`${a.available}:${occupied}:${out}:${a.total}`}
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 bottom-0 h-px origin-left bg-brand"
            variants={statusFlash(Boolean(reduceMotion))}
            initial="hidden"
            animate="show"
            exit="exit"
          />
        )}
      </AnimatePresence>
      {hasCounts ? (
        <>
          <span
            className="inline-flex items-center gap-1.5"
            style={{ color: (a.available as number) > 0 ? 'var(--go)' : 'var(--muted)' }}
          >
            {(a.available as number) > 0 ? <span className="live-dot" /> : <Dot color="var(--muted)" />}
            <LiveNumber value={a.available as number} /> available
          </span>
          {occupied > 0 && (
            <span className="inline-flex items-center gap-1.5" style={{ color: 'var(--check)' }}>
              <Dot color="var(--check)" /> <LiveNumber value={occupied} /> in use
            </span>
          )}
          {out > 0 && (
            <span className="inline-flex items-center gap-1.5" style={{ color: 'var(--danger)' }}>
              <Dot color="var(--danger)" /> <LiveNumber value={out} /> out
            </span>
          )}
          <span className="inline-flex items-center gap-1 font-medium text-muted">
            <Plug size={13} /> <LiveNumber value={a.total as number} /> port{a.total === 1 ? '' : 's'}
          </span>
        </>
      ) : (
        <span className="inline-flex items-center gap-1.5 text-muted">
          <Dot color="var(--muted)" /> Live · status unknown
        </span>
      )}
      <PowerFact kw={a.maxKw} />
    </motion.div>
  )
}

function StationCardBase({
  st,
  selected,
  onSelect,
  index = 0,
  animateIn = true,
  signedIn = false,
  saved = false,
  onSave,
  outsideSearchArea = false,
}: {
  st: Station
  selected?: boolean
  onSelect?: (id: string) => void
  index?: number
  animateIn?: boolean
  signedIn?: boolean
  saved?: boolean
  onSave?: (station: Station) => void
  outsideSearchArea?: boolean
}) {
  const reduceMotion = useReducedMotion()
  const [open, setOpen] = useState(false)
  const detailsRef = useRef<HTMLButtonElement>(null)
  const detailsId = useId()
  const cautions = cardCautions(st)
  const caution = cautions[0]
  const tier = sourceTier(st)
  const tierLabel = tier === 'live' && !availability(st).live ? 'Source data' : TIER_META[tier].label
  const source = stationSourceAction(st)
  const windowInfo = tariffWindow(st)
  const routeReady = isRouteReady(st)
  const googleMaps = googleMapsLink(st)
  const formattedPrice = priceText(st)
  const priceInfo = stationPrice(st)
  const price = formattedPrice === '—' ? priceInfo.value : formattedPrice
  const unit = priceUnit(st)
  const actionClass =
    'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-xl px-3 py-2.5 text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand'
  const primaryActionClass = `${actionClass} flex-1 bg-brand text-brand-contrast hover:bg-brand-strong`
  const sourcePrimaryClass = `${actionClass} flex-1 bg-fg text-surface hover:opacity-90`
  const secondaryActionClass = `${actionClass} border border-border bg-surface text-fg-soft hover:border-border-strong hover:bg-surface-2`
  const mapsAction = (
    <motion.a
      href={mapsUrl(st)}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`Open ${stationTitle(st)} in Maps`}
      title={routeReady ? 'Live route-ready candidate.' : 'Not route-ready: verify source/provider before driving.'}
      whileTap={reduceMotion ? undefined : { scale: 0.96 }}
      transition={pressSpring}
      className={routeReady ? primaryActionClass : `flex-1 ${secondaryActionClass}`}
    >
      <MapPin size={15} className="flex-none" /> Open in Maps
    </motion.a>
  )
  const sourceAction = source ? (
    <motion.a
      href={source.href}
      data-station-source={source.name}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={source.ariaLabel}
      title={source.title}
      whileTap={reduceMotion ? undefined : { scale: 0.96 }}
      transition={pressSpring}
      className={routeReady ? `flex-1 ${secondaryActionClass}` : sourcePrimaryClass}
    >
      <ExternalLink size={14} className="flex-none" /> {source.label}
    </motion.a>
  ) : null

  const isSelected = Boolean(selected && !outsideSearchArea)

  return (
    <motion.article
      aria-labelledby={`${detailsId}-title`}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !open || event.defaultPrevented) return
        event.stopPropagation()
        setOpen(false)
        detailsRef.current?.focus()
      }}
      initial={animateIn ? (reduceMotion ? { opacity: 0 } : { opacity: 0, y: 8 }) : false}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.24, delay: Math.min(index, 8) * 0.035, ease: [0.2, 0, 0, 1] }}
      className="card relative overflow-hidden p-4 tabular-nums transition-colors"
      style={
        isSelected
          ? { borderColor: 'var(--brand)', background: 'var(--surface)' }
          : undefined
      }
    >
      <div
        role={outsideSearchArea ? undefined : 'button'}
        aria-current={isSelected ? 'true' : undefined}
        tabIndex={outsideSearchArea ? undefined : 0}
        onClick={outsideSearchArea ? undefined : () => onSelect?.(st.id)}
        onKeyDown={outsideSearchArea ? undefined : (e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            onSelect?.(st.id)
          }
        }}
        className={outsideSearchArea ? 'relative z-10' : 'relative z-10 cursor-pointer rounded-lg focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand'}
      >
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0 flex-1">
            <h3 id={`${detailsId}-title`} className="[overflow-wrap:anywhere] text-base font-semibold leading-snug text-fg">
              {stationTitle(st)}
            </h3>
            {(st.city || st.address) && (
              <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted [overflow-wrap:anywhere]">
                {[cityLabel(st.city), st.address].filter(Boolean).join(' · ')}
              </p>
            )}
            {outsideSearchArea && (
              <p data-outside-search-area className="mt-1.5 inline-flex items-center rounded-md border border-border bg-surface-2 px-2 py-0.5 text-xs font-medium text-fg-soft">
                Outside current search area
              </p>
            )}
          </div>
          <div className="max-w-[44%] flex-none text-right">
            <span className="block text-[11px] font-medium text-muted">{priceInfo.label}</span>
            <span className="relative mt-0.5 inline-grid min-h-7 overflow-hidden align-baseline">
              <AnimatePresence initial={false} mode="popLayout">
                <motion.span
                  key={`${price}:${unit || ''}`}
                  variants={countSwap(Boolean(reduceMotion))}
                  initial="hidden"
                  animate="show"
                  exit="exit"
                  className={`inline-block ${formattedPrice === '—' && price !== 'Unknown' ? 'text-sm' : 'text-xl'} font-semibold leading-tight tracking-tight text-fg [overflow-wrap:anywhere]`}
                >
                  {price}
                </motion.span>
              </AnimatePresence>
            </span>
            {unit && <span className="block text-[11px] leading-snug text-muted">{unit}</span>}
            {(windowInfo || priceInfo.notes.length > 0) && (
              <span className="mt-1 block text-[11px] leading-snug text-muted">{windowInfo?.hint ?? 'Conditions apply'}</span>
            )}
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1.5">
          <DecisionPill st={st} />
          {caution && (
            <span data-card-caution role="note" className={`badge badge-${caution.tone}`}
              aria-label={`${cautions.map(item => item.label).join('; ')}. Open Details for all cautions.`}
              title={cautions.map(item => `${item.label}: ${item.detail}`).join('; ')}>
              {caution.label}{cautions.length > 1 ? ` · +${cautions.length - 1} ${cautions.length === 2 ? 'caution' : 'cautions'}` : ''}
            </span>
          )}
        </div>

        <div className="mt-2 flex items-start gap-1.5 text-xs leading-relaxed [overflow-wrap:anywhere]"
          style={{ color: isParkingRisk(st) ? 'var(--check)' : 'var(--muted)' }}>
          <SquareParking size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span><span className="sr-only">Parking: </span>{parkingText(st)}</span>
        </div>

        {/* Real-time availability + sockets + speed */}
        <AvailabilityRow st={st} />
        <p data-source-tier={tierLabel} className="mt-1 text-xs text-muted">{[tierLabel, stationAgeText(st)].filter(Boolean).join(' · ')}</p>

        {/* Route facts */}
        <motion.div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1" initial="hidden" animate="show">
          {st.distance_km != null && st.drive_eta_min_est != null && (
            <motion.span data-distance={distanceText(st.distance_km)} custom={0} variants={staggerList(Boolean(reduceMotion), 4)}>
              <Fact icon={Navigation}>
                {distanceText(st.distance_km)} · {durationText(st.drive_eta_min_est)} drive
              </Fact>
            </motion.span>
          )}
          {st.distance_km != null && st.drive_eta_min_est == null && <span data-distance={distanceText(st.distance_km)}><Fact icon={Navigation}>{distanceText(st.distance_km)}</Fact></span>}
          {st.distance_km == null && (
            <motion.span custom={0} variants={staggerList(Boolean(reduceMotion), 4)}>
              <Fact icon={Navigation}>Locate to see ETA</Fact>
            </motion.span>
          )}
        </motion.div>

        {st.connectors && st.connectors.length > 0 && (
          <div className="mt-2.5">
            <ConnectorChips connectors={st.connectors} />
          </div>
        )}
      </div>

      {/* Actions. aria-labels carry the station name so a screen-reader links list is not
          just "Open in Maps" x N (found by qa_screen_reader_contract). */}
      <motion.div className="relative z-10 mt-3 grid grid-cols-2 gap-2 [overflow-wrap:anywhere]" layout="position" transition={softSpring}>
        {routeReady ? (
          <>
            {mapsAction}
            {sourceAction}
          </>
        ) : (
          <>
            {sourceAction}
            {mapsAction}
          </>
        )}
        {onSave && (
          <button
            type="button"
            data-save-charger={st.id}
            aria-pressed={!outsideSearchArea && signedIn ? saved : undefined}
            aria-label={outsideSearchArea ? `Remove ${stationTitle(st)}` : signedIn ? `${saved ? 'Saved' : 'Save'} ${stationTitle(st)}` : `Sign in to save ${stationTitle(st)}`}
            aria-description={outsideSearchArea ? undefined : saved && signedIn ? 'Activate to remove from Saved.' : 'Saved in this browser only. No account is created.'}
            title={outsideSearchArea || (saved && signedIn) ? 'Remove from Saved' : 'Save in this browser only. No account is created.'}
            onClick={event => { if (event.detail <= 1) onSave(st) }}
            className={outsideSearchArea ? secondaryActionClass : `${secondaryActionClass} aria-pressed:border-brand aria-pressed:bg-brand aria-pressed:text-brand-contrast`}
          >
            {outsideSearchArea ? 'Remove' : signedIn ? (saved ? 'Saved' : 'Save') : 'Sign in to save'}
          </button>
        )}
        <motion.button
          ref={detailsRef}
          onClick={() => setOpen((v) => !v)}
          aria-controls={open ? detailsId : undefined}
          aria-expanded={open}
          aria-label={`Source details for ${stationTitle(st)}`}
          whileTap={reduceMotion ? undefined : { scale: 0.96 }}
          transition={pressSpring}
          className={secondaryActionClass}
        >
          Details
          <motion.span animate={{ rotate: open ? 180 : 0 }} transition={quickEase} className="grid">
            <ChevronDown size={14} />
          </motion.span>
        </motion.button>
      </motion.div>

      <motion.a
        href={googleMaps.href}
        target="_blank"
        rel="noopener noreferrer"
        data-google-maps={googleMaps.listing ? 'listing' : 'search'}
        aria-label={`${googleMaps.listing ? 'View' : 'Find'} ${stationTitle(st)} on Google Maps`}
        title={googleMaps.listing
          ? 'Opens the linked Google Maps listing, including Google reviews and place details.'
          : 'Search Google Maps for this charger. Confirm the matching listing; Google coverage may vary.'}
        whileTap={reduceMotion ? undefined : { scale: 0.96 }}
        transition={pressSpring}
        className={`relative z-10 mt-2 w-full ${secondaryActionClass}`}
      >
        <ExternalLink size={14} /> {googleMaps.listing ? 'View Google Maps' : 'Search Google Maps'}
      </motion.a>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            id={detailsId}
            initial={reduceMotion ? { opacity: 0 } : { height: 0, opacity: 0 }}
            animate={reduceMotion ? { opacity: 1 } : { height: 'auto', opacity: 1 }}
            exit={
              reduceMotion
                ? { opacity: 0, transition: quickEase }
                : { height: 0, opacity: 0, transition: quickEase }
            }
            transition={smoothSpring}
            className="relative z-10 overflow-hidden"
          >
            <DetailsBoundary key={`${st.id}:${st.detail_snapshot ?? 'inline'}`}>
              <Suspense fallback={<p role="status" className="mt-3 text-sm text-muted">Loading source details…</p>}>
                <StationDetails st={st} />
              </Suspense>
            </DetailsBoundary>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.article>
  )
}

type StationCardProps = Parameters<typeof StationCardBase>[0]

/** One broken row must never blank the whole driving UI: fail closed to an honest
 * placeholder instead (a DECISION_META gap once white-screened the app via this path). */
class StationCardBoundary extends Component<{ st: Station; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (this.state.failed) {
      return (
        <div className="card p-3.5 text-xs text-muted">
          Couldn't display {displayName(this.props.st.name)} safely. Check its source instead.
        </div>
      )
    }
    return this.props.children
  }
}

function StationCardWithBoundary(props: StationCardProps) {
  return (
    <StationCardBoundary st={props.st}>
      <StationCardBase {...props} />
    </StationCardBoundary>
  )
}

export const StationCard = memo(StationCardWithBoundary)
