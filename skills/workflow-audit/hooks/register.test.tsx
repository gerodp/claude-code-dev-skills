import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'
import type { Engine } from 'claude-code/testing'

const DAY = 86_400_000
const NOW = Date.parse('2026-06-30T12:00:00Z')
const DIR = '/home/u/.local/share/workflow-audit'
const BAND = {
  plugin: 'workflow-audit',
  component: 'AbovePrompt',
  props: {
    hasSurvey: false,
    isCollapsed: false,
    isWorking: false,
    maxRows: 6,
    bodyColumns: 100,
    scroll: { offset: 0, bodyRows: 6 },
    view: {},
  },
} as const

type Files = Record<string, unknown>

// The world beneath the mod: a clock, a store, HOME, and the state files.
function world(on: On, files: Files, store = {}) {
  const clock = mock.clock(on, { now: NOW })
  mock.store(on, store)
  mock.env(on, { HOME: '/home/u' })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('fs.read', (_, e) => {
    if (!(e.path in files)) throw new Error(`ENOENT: ${e.path}`)
    return { value: JSON.stringify(files[e.path]) }
  })
  return clock
}

const start = ($: Engine, isInteractive = true) =>
  $.session.start({ cwd: '/', surface: isInteractive ? 'terminal' : null, isInteractive })

test('an overdue audit gets a band with Run and Snooze', async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - 9 * DAY).toISOString() } } })
  await start($)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /9 days ago/ }))?.text).toContain('9 days ago')
    expect(await ui.find({ type: 'Button', key: 'run' })).toBeDefined()
    expect(await ui.find({ type: 'Button', key: 'snooze' })).toBeDefined()
    await ui.unmount()
  }
})

test('a recent audit draws nothing', async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - DAY).toISOString() } } })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()
})

test('a headless session draws nothing', async ($, on) => {
  world(on, {})
  await start($, false)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()
})

test('the band shows once a day across sessions', async ($, on) => {
  world(on, {}, { shownOn: '2026-06-30' })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()
})

test('Snooze hides the band for 7 days, across sessions', async ($, on) => {
  const clock = world(on, {})
  await start($)
  let ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'snooze' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()

  await clock.advance(2 * DAY)
  await start($)
  ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()

  await clock.advance(6 * DAY)
  await start($)
  ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'run' })).toBeDefined()
  await ui.unmount()
})

test('Run launches the dedicated session and the band follows it to the report', async ($, on) => {
  const files: Files = {}
  const clock = world(on, files)
  const runs: string[][] = []
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    files[`${DIR}/launch.json`] = { status: 'running', started_at: new Date(NOW).toISOString(), resume: 'cd d && claude --resume s1' }
    return {
      value: {
        exitCode: 0,
        stdout: JSON.stringify({ launched: true, session_id: 's1', resume: 'cd d && claude --resume s1' }),
        stderr: '',
        isStdoutTruncated: false,
        isStderrTruncated: false,
      },
    }
  })
  const copied: string[] = []
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: { isCopied: true } }
  })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'run' })

  expect(runs).toHaveLength(1)
  expect(runs[0]?.slice(-4)).toEqual(['--state-dir', DIR, 'launch', '--json'])
  expect(await ui.find({ type: 'Text', text: /running/ })).toBeDefined()
  await ui.press({ key: 'copy' })
  expect(copied).toEqual(['cd d && claude --resume s1'])

  files[`${DIR}/launch.json`] = {
    status: 'done', session_id: 's1', report: `${DIR}/reports/r.html`, resume: 'cd d && claude --resume s1',
  }
  await clock.advance(60_000)
  expect(await ui.find({ type: 'Link' })).toBeDefined()
  await ui.press({ key: 'close' })
  expect(await ui.find({ type: 'Link' })).toBeUndefined()
  await ui.unmount()
})

test('an interval below one day counts as one day', { options: { intervalDays: 0 } }, async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - 60_000).toISOString() } } })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Button', key: 'run' })).toBeUndefined()
  await ui.unmount()
})

// A row of the band that never takes more than one line: a flat Box, no column.
function isOneRow(el: unknown): boolean {
  const node = el as { type?: string; props?: Record<string, unknown>; children?: unknown[] }
  if (node.type !== 'Box' || node.props?.flexDirection === 'column') return false
  return !(node.children ?? []).some(c => typeof c === 'object' && c !== null && (c as { type?: string }).type === 'Box')
}

test('every state of the band is one row', async ($, on) => {
  const files: Files = {}
  world(on, files)
  const states: Array<[string, Files]> = [
    ['due', {}],
    ['running', { [`${DIR}/launch.json`]: { status: 'running', started_at: new Date(NOW).toISOString(), resume: 'r' } }],
    ['ready', { [`${DIR}/launch.json`]: { status: 'done', session_id: 'a', report: `${DIR}/reports/r.html`, resume: 'r' } }],
    ['failed', { [`${DIR}/launch.json`]: { status: 'failed', session_id: 'b', log: `${DIR}/run.log`, resume: 'r' } }],
  ]
  for (const [name, state] of states) {
    for (const key of Object.keys(files)) delete files[key]
    Object.assign(files, state)
    await start($)
    const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
    expect([name, isOneRow(await ui.drawn())]).toEqual([name, true])
    await ui.unmount()
  }
})
