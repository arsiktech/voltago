import { useId, useLayoutEffect, useRef, useState } from 'react'
import { SearchBar } from './SearchBar'
import { FeedbackButton } from './FeedbackButton'
import { useTheme } from '../hooks/useTheme'
import { useQuery } from '@tanstack/react-query'
import { getJSON } from '../lib/api'
import { publicWebUrl } from '../lib/format'
import type { GeocodeResult } from '../types'
import {
  DEFAULT_RADIUS_KM,
  RADIUS_OPTIONS_KM,
  STATE_LABEL,
  areaText,
  clockText,
  searchArea,
  type CellState,
  type MatrixCell,
  type MatrixColumn,
  type MatrixLocation,
  type MatrixResponse,
} from '../lib/sourceMatrix'
import './SourceMatrix.css'

function Clock({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{clockText(value)}</dd>
    </div>
  )
}

function CellDetail({ id, column, location, cell }: { id: string; column: MatrixColumn; location: MatrixLocation; cell: MatrixCell }) {
  const fetch = column.last_fetch
  const heading = useRef<HTMLHeadingElement>(null)
  useLayoutEffect(() => {
    // Reveal the selected source and its state without moving focus out of the grid.
    heading.current?.scrollIntoView({ block: 'nearest' })
  }, [column.id, location.id])
  return (
    <section id={id} className="matrix-detail" aria-labelledby={`${id}-title`} aria-live="polite">
      <h2 ref={heading} id={`${id}-title`}>
        {column.label} · {location.name}
      </h2>
      <p className={`matrix-chip matrix-${cell.state}`}>{STATE_LABEL[cell.state]}</p>
      {cell.reason && <p>{cell.reason}</p>}
      <dl>
        <Clock label="Source last fetched" value={fetch?.at} />
        {fetch && fetch.parts > 1 && <Clock label={`Oldest of ${fetch.parts} files`} value={fetch.oldest_part_at} />}
        {fetch && fetch.failed_parts > 0 && (
          <div>
            <dt>Failed fetches</dt>
            <dd>
              {fetch.failed_parts} of {fetch.parts} files, using an older cached copy
            </dd>
          </div>
        )}
      </dl>
      {cell.candidate && (
        <p>
          This source lists “{cell.candidate.name}” {cell.candidate.distance_m} m away, but it did not pass the identity
          checks, so it is not treated as the same location.
        </p>
      )}
      {cell.entries?.map((entry, index) => (
        <dl key={index}>
          <Clock label="Listing fetched" value={entry.clocks?.fetched_at} />
          <Clock label="Published by source" value={entry.clocks?.published_at} />
          <Clock label="Updated at source" value={entry.clocks?.source_last_updated} />
          {Object.entries(entry)
            .filter(([key]) => key !== 'clocks')
            .map(([key, value]) => (
              <div key={key}>
                <dt>{key.replaceAll('_', ' ')}</dt>
                <dd>
                  {(() => {
                    const href = typeof value === 'string' ? publicWebUrl(value) : null
                    return href ? (
                      <a href={href} target="_blank" rel="noopener noreferrer">
                        {String(value)}
                      </a>
                    ) : (
                      String(value)
                    )
                  })()}
                </dd>
              </div>
            ))}
        </dl>
      ))}
      {cell.state === 'not_listed' && (
        <p>This source covers this area, and its latest snapshot does not list this location.</p>
      )}
    </section>
  )
}

export function MatrixTable({ data }: { data: MatrixResponse }) {
  const detailId = useId()
  const opener = useRef<HTMLButtonElement | null>(null)
  const [selected, setSelected] = useState<{ location: string; column: string } | null>(null)
  const location = data.locations.find((item) => item.id === selected?.location)
  const column = data.columns.find((item) => item.id === selected?.column)
  return (
    <div onKeyDown={(event) => {
      if (event.key === 'Escape' && selected) {
        event.stopPropagation()
        setSelected(null)
        opener.current?.focus()
      }
    }}>
      <div className="matrix-scroll" role="region" aria-label="Location by source coverage" tabIndex={0}>
        <table className="matrix-table">
          <thead>
            <tr>
              <th scope="col">Location</th>
              {data.columns.map((col) => (
                <th scope="col" key={col.id} title={col.degraded ?? undefined}>
                  {col.label}
                  {col.degraded ? ' (stale)' : ''}
                  <span className="matrix-fetch">fetched {col.last_fetch ? col.last_fetch.at.slice(0, 10) : 'unknown'}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.locations.map((loc) => (
              <tr key={loc.id}>
                <th scope="row">
                  <span className="matrix-name">{loc.name}</span>
                  <span className="matrix-address">{[loc.address, loc.city].filter(Boolean).join(' · ')}</span>
                </th>
                {data.columns.map((col) => {
                  const cell = loc.cells[col.id]
                  const active = selected?.location === loc.id && selected.column === col.id
                  return (
                    <td key={col.id}>
                      <button
                        type="button"
                        className={`matrix-cell matrix-${cell.state}${active ? ' is-active' : ''}`}
                        aria-label={`${col.label}: ${STATE_LABEL[cell.state]} at ${loc.name}`}
                        aria-pressed={active}
                        aria-controls={active ? detailId : undefined}
                        onClick={(event) => {
                          opener.current = event.currentTarget
                          setSelected(active ? null : { location: loc.id, column: col.id })
                        }}
                      />
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {location && column && <CellDetail id={detailId} column={column} location={location} cell={location.cells[column.id]} />}
    </div>
  )
}

export default function SourceMatrix() {
  const { theme } = useTheme()
  const [query, setQuery] = useState('')
  const [place, setPlace] = useState<GeocodeResult | null>(null)
  const [radiusKm, setRadiusKm] = useState(DEFAULT_RADIUS_KM)
  const area = place ? searchArea(place, radiusKm) : null
  const bbox = area?.bbox ?? null
  const choosePlace = (result: GeocodeResult) => {
    setRadiusKm(DEFAULT_RADIUS_KM)
    setPlace(result)
  }
  const matrix = useQuery({
    queryKey: ['location-sources', bbox],
    queryFn: ({ signal }) => getJSON<MatrixResponse>(`/api/location-sources?bbox=${bbox}`, 20000, signal),
    enabled: Boolean(bbox),
  })
  return (
    <main className="matrix-page">
      <header className="matrix-header">
        <div>
          <a className="inline-flex min-h-11 items-center gap-2 text-sm font-semibold underline underline-offset-4" href="/">
            <span aria-hidden="true">←</span> Charger map
          </a>
          <h1>Charger source coverage</h1>
          <p>
            Which public sources list each charging location. A cell shows coverage, not availability, price or whether
            charging is free.
          </p>
        </div>
        <FeedbackButton theme={theme} />
      </header>
      <div className="matrix-search" role="search" aria-label="Source coverage">
        <label htmlFor="matrix-query">Address or place</label>
        <SearchBar
          inputId="matrix-query"
          value={place ? place.label : query}
          onChange={(value) => {
            setPlace(null)
            setQuery(value)
          }}
          onPlaceSelect={choosePlace}
        />
        {area && !area.fromPlace && (
          <>
            <label htmlFor="matrix-radius">Search radius</label>
            <select id="matrix-radius" value={radiusKm} onChange={(event) => setRadiusKm(Number(event.target.value))}>
              {RADIUS_OPTIONS_KM.map((km) => (
                <option key={km} value={km}>
                  {km} km
                </option>
              ))}
            </select>
          </>
        )}
      </div>
      <ul className="matrix-legend" aria-label="Cell states">
        {(Object.keys(STATE_LABEL) as CellState[]).map((state) => (
          <li key={state}>
            <span className={`matrix-cell matrix-${state}`} aria-hidden="true" /> {STATE_LABEL[state]}
          </li>
        ))}
      </ul>
      {matrix.isPending && bbox && <p role="status">Loading sources…</p>}
      {matrix.isError && (
        <div role="alert">
          The coverage table could not be loaded.{' '}
          <button type="button" className="min-h-11 px-2 font-semibold underline" disabled={matrix.isFetching}
            onClick={() => void matrix.refetch()}>Retry coverage</button>
        </div>
      )}
      {area && matrix.data && matrix.data.locations.length === 0 && (
        <p role="status">No charging locations are known in {areaText(area)}.</p>
      )}
      {area && matrix.data && matrix.data.locations.length > 0 && (
        <>
          <p className="matrix-meta" role="status">
            {matrix.data.locations.length} locations nearest first in {areaText(area)}
            {area.capped ? ', the largest area one search covers' : ''}
            {matrix.data.truncated ? ' (more exist; search closer to narrow)' : ''}.{' '}
            {matrix.data.generated_at
              ? `Data built ${matrix.data.generated_at.slice(0, 16).replace('T', ' ')} UTC.`
              : 'Data build time unknown.'}
          </p>
          <MatrixTable key={bbox} data={matrix.data} />
        </>
      )}
    </main>
  )
}
