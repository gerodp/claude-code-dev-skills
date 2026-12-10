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
type Platform = 'macos' | 'linux' | 'windows'

// The world beneath the mod: a clock, a store, the environment, the platform
// and the state files.
function world(on: On, files: Files, store = {}, platform: Platform = 'macos', env: Record<string, string> = { HOME: '/home/u' }) {
  const clock = mock.clock(on, { now: NOW })
  mock.store(on, store)
  mock.env(on, env)
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.info', () => ({ value: { platform } as never }))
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
  expect(await ui.find({ type: 'Button', key: 'open' })).toBeDefined()
  await ui.press({ key: 'close' })
  expect(await ui.find({ type: 'Button', key: 'open' })).toBeUndefined()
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

const REPORT = `${DIR}/reports/r.html`
const STATES: Array<[string, Files]> = [
  ['due', {}],
  ['running', { [`${DIR}/launch.json`]: { status: 'running', started_at: new Date(NOW).toISOString(), resume: 'r' } }],
  ['ready', { [`${DIR}/launch.json`]: { status: 'done', session_id: 'a', report: REPORT, resume: 'r' } }],
  ['failed', { [`${DIR}/launch.json`]: { status: 'failed', session_id: 'b', log: `${DIR}/run.log`, resume: 'r' } }],
]

type Node = { type?: string; props?: Record<string, unknown>; children?: unknown[] }
function nodes(el: unknown): Node[] {
  if (typeof el !== 'object' || el === null) return []
  const node = el as Node
  return [node, ...(node.children ?? []).flatMap(nodes)]
}

// Draws the band in each state and hands its tree to check.
async function eachState($: Engine, files: Files, check: (name: string, drawn: unknown) => void) {
  for (const [name, state] of STATES) {
    for (const key of Object.keys(files)) delete files[key]
    Object.assign(files, state)
    await start($)
    const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
    check(name, await ui.drawn())
    await ui.unmount()
  }
}

test('every state of the band is one row', async ($, on) => {
  const files: Files = {}
  world(on, files)
  await eachState($, files, (name, drawn) => expect([name, isOneRow(drawn)]).toEqual([name, true]))
})

test('the band text is light gray in every state', async ($, on) => {
  const files: Files = {}
  world(on, files)
  await eachState($, files, (name, drawn) => {
    const colors = nodes(drawn).filter(n => n.type === 'Text').map(n => n.props?.color)
    expect([name, colors.length > 0 && colors.every(c => c === '#b8b8b8')]).toEqual([name, true])
  })
})

test('the band closes with [X] and opens files with buttons, not links', async ($, on) => {
  const files: Files = {}
  world(on, files)
  await eachState($, files, (name, drawn) => {
    const all = nodes(drawn)
    expect([name, all.some(n => n.type === 'Link')]).toEqual([name, false])
    const close = all.find(n => n.type === 'Button' && n.props?.key === 'close')
    if (close) expect([name, close.props?.label]).toEqual([name, 'X'])
  })
})

test('every state has a [?] button', async ($, on) => {
  const files: Files = {}
  world(on, files)
  await eachState($, files, (name, drawn) => {
    const help = nodes(drawn).find(n => n.type === 'Button' && n.props?.key === 'help')
    expect([name, help?.props?.label]).toEqual([name, '?'])
  })
})

test('[?] explains the band in full in the transcript, not in a toast', async ($, on) => {
  world(on, {})
  const logs: string[] = []
  const toasts: string[] = []
  on('ui.log', (_, e) => {
    logs.push(e.text)
    return { value: undefined }
  })
  on('ui.toast', (_, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'help' })
  expect(toasts).toEqual([])
  expect(logs).toHaveLength(3)
  const text = logs.join('\n')
  expect(text).toMatch(/transcripts/)
  expect(text).toMatch(/HTML report to \/home\/u\/\.local\/share\/workflow-audit/)
  expect(text).toMatch(/at least 7 days old/)
  expect(logs.every(line => line.length < 400)).toBe(true)
  await ui.unmount()
})

function answerRuns(on: On, runs: string[][], stdout: object, missing: string[] = []) {
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    if (missing.includes(e.argv[0] ?? '')) throw new Error(`spawn ${e.argv[0]} ENOENT`)
    return {
      value: { exitCode: 0, stdout: JSON.stringify(stdout), stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
    }
  })
}

test('open report opens it in the browser through the script', async ($, on) => {
  world(on, { [`${DIR}/launch.json`]: { status: 'done', session_id: 'a', report: REPORT, resume: 'r' } })
  const runs: string[][] = []
  answerRuns(on, runs, { opened: true, path: REPORT })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'open' })
  expect(runs).toHaveLength(1)
  expect(runs[0]?.[0]).toBe('python3')
  expect(runs[0]?.slice(-5)).toEqual(['--state-dir', DIR, 'open', REPORT, '--json'])
  await ui.unmount()
})

const WIN_DIR = 'D:\\Data\\workflow-audit'
const WIN_ENV = { USERPROFILE: 'C:\\Users\\u', LOCALAPPDATA: 'D:\\Data' }

// The test host is not Windows, so its files cannot be read here: these drive
// Run from the band an absent state draws, and check how the script is called.
test('on Windows the state is in LOCALAPPDATA and the script runs with py -3', async ($, on) => {
  world(on, {}, {}, 'windows', WIN_ENV)
  const runs: string[][] = []
  answerRuns(on, runs, { launched: true, session_id: 's1', resume: 'r' })
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'run' })
  expect(runs[0]?.slice(0, 2)).toEqual(['py', '-3'])
  expect(runs[0]?.slice(-4)).toEqual(['--state-dir', WIN_DIR, 'launch', '--json'])
  await ui.unmount()
})

test('on Windows without the py launcher the script runs with python', async ($, on) => {
  world(on, {}, {}, 'windows', WIN_ENV)
  const runs: string[][] = []
  answerRuns(on, runs, { launched: true, session_id: 's1', resume: 'r' }, ['py'])
  await start($)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  await ui.press({ key: 'run' })
  expect(runs.map(argv => argv[0])).toEqual(['py', 'python'])
  await ui.unmount()
})
