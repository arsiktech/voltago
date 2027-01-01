import { motion, useReducedMotion } from 'framer-motion'
import { Ban, Check, Clock, MapPin, ShieldAlert } from 'lucide-react'
import type { DecisionLevel, Station } from '../types'
import { DECISION_META, displayDecisionLevel, isTariffDecisionLabel, isTariffOrFreeClaim } from '../lib/format'
import { popIn, quickEase } from '../lib/motion'

const ICONS: Record<DecisionLevel, typeof Check> = {
  go: Check,
  check: Clock,
  verify: ShieldAlert,
  lead: MapPin,
  avoid: Ban,
}

export function DecisionPill({ st }: { st: Station }) {
  const reduceMotion = useReducedMotion()
  const level = displayDecisionLevel(st)
  const meta = DECISION_META[level]
  const decision = st.decision?.level === level ? st.decision : null
  const priceStale = st.price_stale === true
  const rawLabel = decision?.label || meta.label
  const staleTariffLabel = priceStale && isTariffDecisionLabel(rawLabel)
  const label = staleTariffLabel ? (level === 'lead' ? DECISION_META.verify.label : meta.label) : rawLabel
  const title = decision?.reason && (!priceStale || (!staleTariffLabel && !isTariffOrFreeClaim(decision.reason)))
    ? decision.reason
    : ''
  const Icon = ICONS[level]
  return (
    <motion.span
      className={`pill ${meta.cls}`}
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
