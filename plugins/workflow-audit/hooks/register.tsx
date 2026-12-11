import { atom, read, update } from 'claude-code'
import type { EngineInterface as Engine, Register, RenderSurface } from 'claude-code'

import type { Band } from '../types'
import { decide } from './band'
import type { AuditState, Launch } from './band'

const band = atom({ plugin: 'workflow-audit', key: 'band' } as const, null as Band | null)

const DAY = 86_400_000
const SNOOZE_DAYS = 7
const POLL_MS = 30_000
const GRAY = '#b8b8b8'

// The timer with which the session that ran the audit follows it. A reload
// stops it; the first session to start after the audit ends then shows it.
let poll: { cancel: () => void } | null = null

async function isWindows($: Engine): Promise<boolean> {
  return (await $.session.info()).platform === 'windows'
}

// Same default as workflow_audit.py: outside ~/.claude, which Claude Code
// protects from unattended writes.
async function stateDir($: Engine): Promise<string> {
  const custom = await $.env.get('WORKFLOW_AUDIT_DIR')
  if (custom) return custom
  if (await isWindows($)) {
    const local = await $.env.get('LOCALAPPDATA')
    return `${local || `${await $.env.get('USERPROFILE')}\\AppData\\Local`}\\workflow-audit`
  }
  const xdg = await $.env.get('XDG_DATA_HOME')
  const home = await $.env.get('HOME')
  return `${xdg || `${home}/.local/share`}/workflow-audit`
}

// Windows installs Python as the py launcher or as python; python3 elsewhere.
async function runScript($: Engine, args: string[]) {
  const pythons = (await isWindows($)) ? [['py', '-3'], ['python']] : [['python3']]
  const argv = [`${$.plugin.root}/scripts/workflow_audit.py`, '--state-dir', await stateDir($), ...args]
  let failure: unknown
  for (const python of pythons) {
    try {
      return await $.process.run([...python, ...argv], { timeoutMs: 30_000 })
    } catch (error) {
      failure = error // this interpreter is not installed: try the next one
    }
  }
  throw failure
}

async function readJson<T>($: Engine, path: string): Promise<T | null> {
  try {
    return JSON.parse(await $.fs.read(path)) as T
  } catch {
    return null // not written yet, or being rewritten: the next look reads it
  }
}

// Each band shows in one session only. A new session claims what it would show
// with a conditional write to the store, and only the one whose write lands
// draws it: claiming the reminder postpones the next one, claiming an outcome
// marks it seen. A running audit shows only in the session that started it,
// which follows it here past whoever claimed its outcome.
type Mode = 'start' | 'follow'

async function refresh($: Engine, intervalDays: number, mode: Mode): Promise<Band | null> {
  const dir = await stateDir($)
  const now = await $.clock.now()
  const seen = await $.store.get('acknowledged', { isVersioned: true })
  const snoozed = await $.store.get('snoozedUntil', { isVersioned: true })
  const found = decide({
    now,
    intervalDays,
    state: await readJson<AuditState>($, `${dir}/state.json`),
    launch: await readJson<Launch>($, `${dir}/launch.json`),
    snoozedUntil: Number(snoozed.value ?? 0) || null,
    acknowledged: mode === 'follow' ? null : ((seen.value as string | undefined) ?? null),
  })
  let next: Band | null = null
  if (found?.kind === 'ready' || found?.kind === 'failed') {
    if (mode === 'follow') {
      await $.store.set('acknowledged', found.sessionId)
      next = found
    } else {
      next = (await $.store.set('acknowledged', found.sessionId, { ifVersion: seen.version })).isSet ? found : null
    }
  } else if (found?.kind === 'due' && mode === 'start') {
    const until = now + SNOOZE_DAYS * DAY
    next = (await $.store.set('snoozedUntil', until, { ifVersion: snoozed.version })).isSet ? found : null
  } else if (found?.kind === 'running' && mode === 'follow') {
    next = found
  }
  await update($, band, () => next)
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
  const next = await refresh($, intervalDays, 'follow')
  if (next?.kind === 'running') return
  poll?.cancel()
  poll = null
  if (next?.kind === 'ready') $.ui.toast('Workflow audit: the report is ready')
  if (next?.kind === 'failed') $.ui.toast('Workflow audit: the dedicated session failed')
}

async function runAudit($: Engine, intervalDays: number): Promise<void> {
  try {
    const { stdout, stderr } = await runScript($, ['launch', '--json'])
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

// The script opens it with the system's browser, the same on every platform.
async function openFile($: Engine, path: string): Promise<void> {
  try {
    const { stdout, stderr } = await runScript($, ['open', path, '--json'])
    const out = JSON.parse(stdout || '{}') as { opened?: boolean; reason?: string }
    if (!out.opened) $.ui.toast(`Workflow audit: could not open ${path}: ${out.reason ?? stderr.trim()}`)
  } catch (error) {
    $.ui.toast(`Workflow audit: could not open ${path}: ${String(error)}`)
  }
}

async function copyCommand($: Engine, text: string, surface: RenderSurface): Promise<void> {
  const copied = await $.ui.copy({ text, surface })
  $.ui.toast(copied.isCopied ? 'Copied: paste it in a terminal to join the audit session' : text)
}

// A toast box holds three short lines; the transcript holds the whole text,
// drawn as a dim notice the model never sees.
async function help($: Engine, intervalDays: number): Promise<void> {
  const lines = [
    'Workflow audit: reads your local Claude Code transcripts since the last audit and reports what is new, ' +
      'worse, better or resolved: blocked commands, repeated setup, sleep-polling, slow hooks, long sessions, cost.',
    `Run audit starts it in a separate claude -p session, which writes an HTML report to ${await stateDir($)}. ` +
      'open report opens it in the browser; Copy resume copies the command that rejoins that session.',
    `This band shows in one session only: when the last audit is at least ${intervalDays} days old (Days ` +
      `between audits, in /config), again ${SNOOZE_DAYS} days later if it is not run, and when an audit ends. ` +
      'X hides it.',
  ]
  for (const line of lines) $.ui.log(line)
}

async function dismiss($: Engine): Promise<void> {
  await update($, band, () => null)
}

export const register: Register = (on, options) => {
  // The script skips a run less than a day after the last one, so a shorter
  // interval would offer a button that does nothing.
  const intervalDays = Math.max(1, Number(options.intervalDays ?? 7))

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    if (e.isInteractive) await refresh($, intervalDays, 'start')
    return started
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const current = await read($, band)
    if (e.props.hasSurvey || current === null) {
      return next(e)
    }
    const { Box, Button, Text } = $.ui.resolve(e)
    // One line in every state: a flat row, its light gray text cut rather than wrapped.
    const label = (text: string) => (
      <Text color={GRAY} wrap="truncate-end">
        {text}
      </Text>
    )
    const copyResume = (resume: string) => (
      <Button key="copy" label="Copy resume" onPress={press => copyCommand($, resume, press.surface)} />
    )
    const openButton = (name: string, path: string) => (
      <Button key="open" label={name} onPress={() => openFile($, path)} />
    )
    const closeButton = <Button key="close" label="X" onPress={() => dismiss($)} />
    const helpButton = <Button key="help" label="?" onPress={() => help($, intervalDays)} />

    if (current.kind === 'due') {
      const since = current.days === null ? 'never run' : `last run ${current.days} days ago`
      return (
        <Box>
          {label(`Workflow audit: ${since} `)}
          <Button key="run" label="Run audit" onPress={() => runAudit($, intervalDays)} />
          {label(' ')}
          {helpButton}
          {label(' ')}
          {closeButton}
        </Box>
      )
    }
    if (current.kind === 'running') {
      return (
        <Box>
          {label('Workflow audit running in a dedicated session ')}
          {copyResume(current.resume)}
          {label(' ')}
          {helpButton}
        </Box>
      )
    }
    if (current.kind === 'ready') {
      return (
        <Box>
          {label('Workflow audit ready ')}
          {openButton('open report', current.report)}
          {label(' ')}
          {copyResume(current.resume)}
          {label(' ')}
          {helpButton}
          {label(' ')}
          {closeButton}
        </Box>
      )
    }
    return (
      <Box>
        {label('Workflow audit failed ')}
        {openButton('open log', current.log)}
        {label(' ')}
        {helpButton}
        {label(' ')}
        {closeButton}
      </Box>
    )
  })
}
