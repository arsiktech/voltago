import type { Station } from '../types'
import { cardCautions, parkingText } from '../lib/stationPresentation'
import { tariffNotes, tariffWindowText } from '../lib/format'
import { STALE_FRESHNESS_MESSAGE } from '../lib/staleFreshness'

/** Always available, including while optional source details are loading or offline. */
export function StationConditions({ st }: { st: Station }) {
  const stale = st.stale_projected === true
  const cautions = cardCautions(st).filter(item => !['Time-limited price', 'Paid parking', 'Limited parking'].includes(item.label))
  const notes = stale ? [] : tariffNotes(st)
  const window = stale ? null : tariffWindowText(st)
  return <section className="mt-3 space-y-2 border-t border-border pt-3 text-xs text-muted" aria-label="Access, parking and price conditions">
    {stale && <p data-stale-notice className="font-medium text-fg-soft">{STALE_FRESHNESS_MESSAGE}</p>}
    {cautions.length > 0 && <ul className="space-y-2">
      {cautions.map(item => <li key={item.label}><strong className="font-semibold text-fg-soft">{item.label}. </strong>{item.detail}</li>)}
    </ul>}
    <p data-route-fact="parking"><strong className="font-semibold text-fg-soft">Parking: </strong>{parkingText(st)}
      {!stale && st.parking?.note && !parkingText(st).includes(st.parking.note) && ` · ${st.parking.note}`}</p>
    {st.access?.label && <p>Access: {st.access.label}</p>}
    {window && <p>{window}</p>}
    {notes.length > 0 && <ul className="list-disc space-y-1 pl-4">{notes.map(note => <li key={note}>{note}</li>)}</ul>}
  </section>
}
