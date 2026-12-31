import { motion, useReducedMotion } from 'framer-motion'
import { Ban, Check, Clock, MapPin, ShieldAlert } from 'lucide-react'
import type { DecisionLevel, Station } from '../types'
import { DECISION_META, displayDecisionLevel } from '../lib/format'
import { popIn, quickEase } from '../lib/motion'
import { STALE_FRESHNESS_MESSAGE } from '../lib/staleFreshness'

const ICONS: Record<DecisionLevel, typeof Check> = {
  go: Check,
  check: Clock,
  verify: ShieldAlert,
  lead: MapPin,
  avoid: Ban,
}

export function DecisionPill({ st }: { st: Station }) {
  const reduceMotion = useReducedMotion()
  const stale = st.stale_projected === true
  const level: DecisionLevel = stale ? 'verify' : displayDecisionLevel(st)
  const meta = DECISION_META[level]
  const decision = !stale && st.decision?.level === level ? st.decision : null
  const label = stale ? 'Verify on site' : decision?.label || meta.label
  const title = stale ? STALE_FRESHNESS_MESSAGE : decision?.reason || ''
  const Icon = ICONS[level]
  return (
    <motion.span
      className={`pill ${meta.cls}`}
      data-stale-decision={stale ? 'true' : undefined}
      title={title}
      variants={popIn(Boolean(reduceMotion), 0.96)}
      initial="hidden"
      animate="show"
      transition={quickEase}
    >
      <motion.span
        className="grid"
        animate={reduceMotion ? undefined : { scale: level === 'go' ? [1, 1.12, 1] : 1 }}
        transition={{ duration: 0.42, ease: [0.2, 0, 0, 1] }}
      >
        <Icon size={13} strokeWidth={2.6} />
      </motion.span>
      {label}
    </motion.span>
  )
}
