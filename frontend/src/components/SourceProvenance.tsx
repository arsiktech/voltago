import type { ReactNode } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { ExternalLink, Plug, ShieldCheck, SquareParking, TriangleAlert } from 'lucide-react'
import type { Station } from '../types'
import { connectorInventoryText, corroboration, displayDecisionLevel, isTariffDecisionLabel, isTariffOrFreeClaim, publicWebUrl, sourcePageConnectors, sourcePhotoLinks, tariffNotes } from '../lib/format'
import { fadeSlide } from '../lib/motion'
import { sourceName, stationSourceReference } from '../lib/stationSource'

function Ext({ href, children }: { href?: string | null; children: ReactNode }) {
  const safeHref = publicWebUrl(href)
  if (!safeHref) return <span className="text-faint">{children}</span>
  return (
    <a
      href={safeHref}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex min-h-11 items-center gap-1 font-medium text-brand-strong hover:underline"
    >
      {children}
      <ExternalLink size={11} />
    </a>
  )
}

function SourceLink({ st, url, name, scope }: { st: Station; url?: string | null; name?: string | null; scope: string }) {
  const reference = stationSourceReference(st, url, name)
  if (!reference) return <span>{sourceName(url, name)}</span>
  return <Ext href={reference.url}>{reference.exact ? `Open ${reference.name}` : `${scope}: ${reference.name}`}</Ext>
}

export function SourceProvenance({ st }: { st: Station }) {
  const reduceMotion = useReducedMotion()
  const charge = st.charge_claim
  const parking = st.parking_claim
  const conflict = st.claim_conflict
  const sources = st.sources || []
  const corr = corroboration(st)
  const photoLinks = sourcePhotoLinks(st)
  const details = st.source_details
  const contact = details?.contact
  const conditions = tariffNotes(st)
  const pageConnectors = sourcePageConnectors(st)
  const priceStale = st.price_stale === true
  const detailNotes = (details?.notes || []).filter(
    (note) => typeof note === 'string' && note.trim() && (!priceStale || !isTariffOrFreeClaim(note)),
  )
  const hasDetailsSection = Boolean(
    details && (
      details.description ||
      details.opening_hours ||
      details.access ||
      contact ||
      detailNotes.length > 0 ||
      publicWebUrl(details.source_url)
    ),
  )
  const tariffText = priceStale
    ? 'Cached charging tariff hidden while data is stale. Check the source before driving.'
    : st.tariff_details?.text
  const chargeSummary = priceStale
    ? 'Cached charging price claim hidden while data is stale. Check the source before driving.'
    : charge?.summary

  return (
    <motion.div
      variants={fadeSlide(Boolean(reduceMotion), 6)}
      initial="hidden"
      animate="show"
      className="mt-3 space-y-3 border-t border-border pt-3"
    >
      {st.decision?.reason && st.decision.level === displayDecisionLevel(st) && (!priceStale || (!isTariffDecisionLabel(st.decision.label) && !isTariffOrFreeClaim(st.decision.reason))) && (
        <div className="text-xs text-muted">
          <span className="font-semibold uppercase tracking-wide">Why “{st.decision.label}”:</span>{' '}
          {st.decision.reason}
        </div>
      )}
      {conflict?.summary && (
        <div className="flex items-start gap-2 rounded-lg border border-[color-mix(in_oklab,var(--danger)_36%,transparent)] bg-[color-mix(in_oklab,var(--danger)_12%,transparent)] px-2.5 py-2 text-xs text-danger">
          <TriangleAlert size={14} className="mt-0.5 flex-none" />
          <span>{conflict.summary}</span>
        </div>
      )}

      {hasDetailsSection && details && (
        <section className="space-y-1.5 text-sm text-fg-soft" aria-label="Charger information">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Charger information</h3>
          {details.description && <p className="whitespace-pre-line">{details.description}</p>}
          {details.opening_hours && <p><span className="font-medium">Opening hours:</span> {details.opening_hours}</p>}
          {details.access && <p><span className="font-medium">Access:</span> {details.access}</p>}
          {contact && (
            <div className="space-y-1">
              <p className="font-medium">Source contact</p>
              {[contact.name, contact.phone, contact.email].filter(Boolean).map((value, index) => <p key={index}>{value}</p>)}
              {publicWebUrl(contact.website) && <Ext href={contact.website}>Contact website</Ext>}
            </div>
          )}
          {detailNotes.length > 0 && <ul className="list-disc space-y-1 pl-4">
            {detailNotes.map((note, index) => <li key={index}>{note}</li>)}
          </ul>}
          {publicWebUrl(details.source_url) && <div className="inline-flex min-h-11 items-center text-xs"><SourceLink st={st} url={details.source_url} name={details.source_name} scope="Information reference" /></div>}
        </section>
      )}

      {pageConnectors.length > 0 && (
        <section className="space-y-1.5 text-sm text-fg-soft" aria-label="Source-page connectors">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Source-page connectors</h3>
          {details?.source_name && <p className="text-xs text-muted">{details.source_name}</p>}
          {details?.connector_count != null && Number.isInteger(details.connector_count) && details.connector_count > 0 && (
            <p className="text-xs text-muted">Published sockets: {details.connector_count}</p>
          )}
          <ul className="space-y-1">
            {pageConnectors.map((connector, index) => <li key={index}>
              {publicWebUrl(connector.source_url)
                ? <><span>{connectorInventoryText(connector)}</span>{' · '}<SourceLink st={st} url={connector.source_url} name={details?.source_name} scope="Connector reference" /></>
                : connectorInventoryText(connector)}
            </li>)}
          </ul>
        </section>
      )}

      {st.tariff_details && (tariffText || conditions.length > 0) && (
        <section className="space-y-1.5 text-sm text-fg-soft" aria-label="Charging tariff">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Charging tariff</h3>
          {tariffText && <p className={priceStale ? 'text-xs text-muted' : 'whitespace-pre-line'}>{tariffText}</p>}
          {conditions.length > 0 && <ul className="list-disc space-y-1 pl-4">
            {conditions.map((condition) => <li key={condition}>{condition}</li>)}
          </ul>}
          {publicWebUrl(st.tariff_details.source_url) && <div className="inline-flex min-h-11 items-center text-xs"><SourceLink st={st} url={st.tariff_details.source_url} name={charge?.source} scope="Tariff reference" /></div>}
        </section>
      )}

      {charge && (
        <div className="text-sm">
          <div className="mb-0.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted">
            <Plug size={12} /> Charging claim
          </div>
          <p className="text-fg-soft">{chargeSummary}</p>
          <div className="mt-0.5 text-xs text-muted">
            <SourceLink st={st} url={charge.url} name={charge.source} scope="Charging reference" />
          </div>
        </div>
      )}

      {parking && (
        <div className="text-sm">
          <div className="mb-0.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted">
            <SquareParking size={12} /> Parking claim
          </div>
          <p className="text-fg-soft">{parking.summary}</p>
          <div className="mt-0.5 text-xs text-muted">
            <SourceLink st={st} url={parking.url} name={parking.source} scope="Parking reference" />
          </div>
        </div>
      )}

      {st.access?.note && (
        <div className="flex items-start gap-2 text-xs text-muted">
          <ShieldCheck size={13} className="mt-0.5 flex-none" />
          <span>
            <span className="font-medium text-fg-soft">{st.access.label}.</span> {st.access.note}
          </span>
        </div>
      )}

      {st.insight && (!priceStale || !isTariffOrFreeClaim(st.insight)) && <p className="text-xs leading-relaxed text-muted">{st.insight}</p>}

      {photoLinks.length > 0 && (
        <section className="space-y-1 text-xs text-muted" aria-label="Source photos">
          <h3 className="font-semibold uppercase tracking-wide">Source photos</h3>
          {photoLinks.map((photo, index) => <div key={`${photo.href}:${index}`}>
            {photo.caption && <p>{photo.caption}</p>}
            <div className="inline-flex min-h-11 items-center"><Ext href={photo.href}>View photo at {sourceName(photo.href, photo.source)}</Ext></div>
          </div>)}
        </section>
      )}

      {corr.count >= 2 && (
        <div className="flex items-start gap-2 rounded-lg border border-[color-mix(in_oklab,var(--brand)_30%,transparent)] bg-[color-mix(in_oklab,var(--brand)_10%,transparent)] px-2.5 py-2 text-xs">
          <ShieldCheck size={14} className="mt-0.5 flex-none text-brand-strong" />
          <span className="text-fg-soft">
            <span className="font-semibold">Corroboration: {corr.count} independent sources</span>{' '}
            {priceStale ? 'agree on location (cached price hidden while data is stale)' : 'agree on price & location'}
            {corr.families.length ? ` (${corr.families.join(', ')})` : ''}.
            This does not verify live availability.
          </span>
        </div>
      )}

      {sources.length > 0 && (
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">
            Public sources ({sources.length})
          </div>
          <ul className="space-y-1.5">
            {sources.map((s, i) => (
              <motion.li
                key={i}
                className="text-xs"
                initial={reduceMotion ? { opacity: 0 } : { opacity: 0, x: -4 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ duration: 0.14, delay: Math.min(i, 6) * 0.025 }}
              >
                <SourceLink st={st} url={s.url} name={s.name} scope="General reference" />
                {s.evidence && (!priceStale || !isTariffOrFreeClaim(s.evidence)) && <div className="mt-0.5 text-muted">{s.evidence}</div>}
                {(s.attribution || s.license) && (
                  <div className="mt-0.5 text-muted">
                    {s.attribution ? <>Attribution: {s.attribution}</> : null}
                    {s.attribution && s.license ? ' · ' : null}
                    {s.license ? <Ext href={s.license_url}>{s.license}</Ext> : null}
                  </div>
                )}
                {s.transformation && (
                  <div className="mt-0.5 text-muted">Transformation: {s.transformation}</div>
                )}
                {s.source_last_updated && (
                  <div className="mt-0.5 text-muted">
                    Source updated: {s.source_last_updated}
                  </div>
                )}
                {s.source_published_at && (
                  <div className="mt-0.5 text-muted">
                    Feed published: {s.source_published_at}
                  </div>
                )}
                {s.source_fetched_at && (
                  <div className="mt-0.5 text-muted">
                    Retrieved: {s.source_fetched_at}
                  </div>
                )}
              </motion.li>
            ))}
          </ul>
        </div>
      )}
    </motion.div>
  )
}
