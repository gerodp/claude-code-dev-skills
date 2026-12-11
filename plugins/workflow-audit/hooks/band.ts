import type { Band } from '../types'

const DAY = 86_400_000
// A dedicated session still "running" after this long died without saying so.
const RUNNING_LIMIT = 6 * 60 * 60 * 1000

// What workflow_audit.py writes: state.json and launch.json in its state directory.
export type AuditState = { last_run?: { at?: string; report?: string } }
export type Launch = {
  status?: string
  session_id?: string
  started_at?: string
  report?: string | null
  resume?: string
  log?: string
}

export type Inputs = {
  now: number
  intervalDays: number
  state: AuditState | null
  launch: Launch | null
  snoozedUntil: number | null
  /** The session id of the last dedicated session whose outcome the person closed. */
  acknowledged: string | null
}

/** What the band shows, or null for nothing. */
export function decide(i: Inputs): Band | null {
  const launch = i.launch ?? {}
  const started = Date.parse(launch.started_at ?? '')
  const resume = launch.resume ?? ''
  const isRunning = launch.status === 'running' || launch.status === 'starting'
  if (isRunning && i.now - started < RUNNING_LIMIT) {
    return { kind: 'running', resume }
  }
  const sessionId = launch.session_id ?? ''
  if (sessionId !== '' && sessionId !== i.acknowledged) {
    if (launch.status === 'done' && launch.report) {
      return { kind: 'ready', report: launch.report, resume, sessionId }
    }
    if (launch.status === 'failed') {
      return { kind: 'failed', log: launch.log ?? '', resume, sessionId }
    }
  }
  if (i.snoozedUntil !== null && i.now < i.snoozedUntil) {
    return null
  }
  const last = Date.parse(i.state?.last_run?.at ?? '')
  if (Number.isNaN(last)) {
    return { kind: 'due', days: null }
  }
  const days = Math.floor((i.now - last) / DAY)
  return days >= i.intervalDays ? { kind: 'due', days } : null
}
