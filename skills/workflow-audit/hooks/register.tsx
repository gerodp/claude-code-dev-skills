import { atom, read, update } from 'claude-code'
import type { EngineInterface as Engine, Register, RenderSurface } from 'claude-code'

import type { Band } from '../types'
import { decide } from './band'
import type { AuditState, Launch } from './band'

const band = atom({ plugin: 'workflow-audit', key: 'band' } as const, null as Band | null)

const DAY = 86_400_000
const SNOOZE_DAYS = 7
const POLL_MS = 30_000

// The timer that follows a running dedicated session; a reload stops it and
// the next session start picks the session up again.
let poll: { cancel: () => void } | null = null

// Same default as workflow_audit.py: outside ~/.claude, which Claude Code
// protects from unattended writes.
async function stateDir($: Engine): Promise<string> {
  const custom = await $.env.get('WORKFLOW_AUDIT_DIR')
  if (custom) return custom
  const xdg = await $.env.get('XDG_DATA_HOME')
  const home = await $.env.get('HOME')
  return `${xdg || `${home}/.local/share`}/workflow-audit`
}

async function readJson<T>($: Engine, path: string): Promise<T | null> {
  try {
    return JSON.parse(await $.fs.read(path)) as T
  } catch {
    return null // not written yet, or being rewritten: the next look reads it
  }
}

async function refresh($: Engine, intervalDays: number, isSessionStart: boolean): Promise<Band | null> {
  const dir = await stateDir($)
  const now = await $.clock.now()
  let next = decide({
    now,
    intervalDays,
    state: await readJson<AuditState>($, `${dir}/state.json`),
    launch: await readJson<Launch>($, `${dir}/launch.json`),
    snoozedUntil: Number((await $.store.get('snoozedUntil')) ?? 0) || null,
    acknowledged: ((await $.store.get('acknowledged')) as string | undefined) ?? null,
  })
  if (next?.kind === 'due' && isSessionStart) {
    // At most once a day across sessions: the first session of the day claims it.
    const today = new Date(now).toISOString().slice(0, 10)
    const held = await $.store.get('shownOn', { isVersioned: true })
    const claimed =
      held.value !== today && (await $.store.set('shownOn', today, { ifVersion: held.version })).isSet
    if (!claimed) next = null
  }
  await update($, band, () => next)
  if (next?.kind === 'running') follow($, intervalDays)
  return next
}

// While the dedicated session runs, look at launch.json until it ends.
function follow($: Engine, intervalDays: number): void {
  if (poll !== null) return
  poll = $.clock.every(POLL_MS, () => {
    void step($, intervalDays)
  })
}

async function step($: Engine, intervalDays: number): Promise<void> {
  const next = await refresh($, intervalDays, false)
  if (next?.kind === 'running') return
  poll?.cancel()
  poll = null
  if (next?.kind === 'ready') $.ui.toast('Workflow audit: the report is ready')
  if (next?.kind === 'failed') $.ui.toast('Workflow audit: the dedicated session failed')
}

async function runAudit($: Engine, intervalDays: number): Promise<void> {
  const dir = await stateDir($)
  const script = `${$.plugin.root}/scripts/workflow_audit.py`
  try {
    const { stdout, stderr } = await $.process.run(['python3', script, '--state-dir', dir, 'launch', '--json'], {
      timeoutMs: 30_000,
    })
    const out = JSON.parse(stdout || '{}') as { launched?: boolean; reason?: string; resume?: string }
    if (!out.launched) {
      $.ui.toast(`Workflow audit not started: ${out.reason ?? stderr.trim()}`)
      return
    }
    const running: Band = { kind: 'running', resume: out.resume ?? '' }
    await update($, band, () => running)
    $.ui.toast('Workflow audit started in a dedicated session')
    follow($, intervalDays)
  } catch (error) {
    $.ui.toast(`Workflow audit could not start: ${String(error)}`)
  }
}

async function copyCommand($: Engine, text: string, surface: RenderSurface): Promise<void> {
  const copied = await $.ui.copy({ text, surface })
  $.ui.toast(copied.isCopied ? 'Copied: paste it in a terminal to join the audit session' : text)
}

async function snooze($: Engine): Promise<void> {
  await $.store.set('snoozedUntil', (await $.clock.now()) + SNOOZE_DAYS * DAY)
  await update($, band, () => null)
}

async function close($: Engine, sessionId: string): Promise<void> {
  await $.store.set('acknowledged', sessionId)
  await update($, band, () => null)
}

export const register: Register = (on, options) => {
  // The script skips a run less than a day after the last one, so a shorter
  // interval would offer a button that does nothing.
  const intervalDays = Math.max(1, Number(options.intervalDays ?? 7))

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    if (e.isInteractive) await refresh($, intervalDays, true)
    return started
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const current = await read($, band)
    if (e.props.hasSurvey || current === null) {
      return next(e)
    }
    const { Box, Button, Link, Text } = $.ui.resolve(e)
    // One line in every state: a flat row, its text cut rather than wrapped.
    const copyResume = (resume: string) => (
      <Button key="copy" label="Copy resume" onPress={press => copyCommand($, resume, press.surface)} />
    )
    const closeButton = (sessionId: string) => (
      <Button key="close" label="Close" onPress={() => close($, sessionId)} />
    )

    if (current.kind === 'due') {
      const since = current.days === null ? 'never run' : `last run ${current.days} days ago`
      return (
        <Box>
          <Text dimColor wrap="truncate-end">Workflow audit: {since} </Text>
          <Button key="run" label="Run audit" onPress={() => runAudit($, intervalDays)} />
          <Text> </Text>
          <Button key="snooze" label={`Snooze ${SNOOZE_DAYS} days`} onPress={() => snooze($)} />
        </Box>
      )
    }
    if (current.kind === 'running') {
      return (
        <Box>
          <Text dimColor wrap="truncate-end">Workflow audit running in a dedicated session </Text>
          {copyResume(current.resume)}
        </Box>
      )
    }
    if (current.kind === 'ready') {
      return (
        <Box>
          <Text wrap="truncate-end">Workflow audit ready: </Text>
          <Link href={`file://${current.report}`} label="open report" />
          <Text> </Text>
          {copyResume(current.resume)}
          <Text> </Text>
          {closeButton(current.sessionId)}
        </Box>
      )
    }
    return (
      <Box>
        <Text color="yellow" wrap="truncate-end">Workflow audit failed: </Text>
        <Link href={`file://${current.log}`} label="open log" />
        <Text> </Text>
        {closeButton(current.sessionId)}
      </Box>
    )
  })
}
