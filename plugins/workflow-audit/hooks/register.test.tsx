import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'
import type { Engine } from 'claude-code/testing'

const DAY = 86_400_000
const NOW = Date.parse('2026-06-30T12:00:00Z')
const DIR = '/home/u/.local/share/workflow-audit'
const REPORT = `${DIR}/reports/r.html`
const RESUME = 'cd d && claude --resume s1'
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
type World = {
  store?: Record<string, unknown>
  platform?: 'macos' | 'linux' | 'windows'
  env?: Record<string, string>
  missing?: string[] // interpreters that are not installed
}

// An audit that ended also moved last_run to that moment.
const DONE: Files = {
  [`${DIR}/state.json`]: { last_run: { at: new Date(NOW).toISOString(), report: REPORT } },
  [`${DIR}/launch.json`]: { status: 'done', session_id: 'a', report: REPORT, resume: RESUME },
}
const FAILED: Files = { [`${DIR}/launch.json`]: { status: 'failed', session_id: 'b', log: `${DIR}/run.log`, resume: RESUME } }
const RUNNING: Files = {
  [`${DIR}/launch.json`]: { status: 'running', started_at: new Date(NOW).toISOString(), session_id: 's1', resume: RESUME },
}

// The world beneath the mod: a clock, a store, the environment, the platform,
// the state files, and the script, whose launch writes a running launch.json.
function world(on: On, files: Files, w: World = {}) {
  const clock = mock.clock(on, { now: NOW })
  mock.store(on, w.store ?? {})
  mock.env(on, w.env ?? { HOME: '/home/u' })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.info', () => ({ value: { platform: w.platform ?? 'macos' } as never }))
  on('fs.read', (_, e) => {
    if (!(e.path in files)) throw new Error(`ENOENT: ${e.path}`)
    return { value: JSON.stringify(files[e.path]) }
  })
  const runs: string[][] = []
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    if ((w.missing ?? []).includes(e.argv[0] ?? '')) throw new Error(`spawn ${e.argv[0]} ENOENT`)
    let out: object = { opened: true }
    if (e.argv.includes('launch')) {
      Object.assign(files, RUNNING)
      out = { launched: true, session_id: 's1', resume: RESUME }
    }
    return {
      value: { exitCode: 0, stdout: JSON.stringify(out), stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
    }
  })
  return { clock, runs }
}

const start = ($: Engine, isInteractive = true) =>
  $.session.start({ cwd: '/', surface: isInteractive ? 'terminal' : null, isInteractive })

const mount = ($: Engine) => $.ui.mount({ ...BAND, surface: 'terminal' })

type Node = { type?: string; props?: Record<string, unknown>; children?: unknown[] }
function nodes(el: unknown): Node[] {
  if (typeof el !== 'object' || el === null) return []
  const node = el as Node
  return [node, ...(node.children ?? []).flatMap(nodes)]
}

// The keys of the buttons a new session draws: none when it draws no band.
async function newSession($: Engine): Promise<string[]> {
  await start($)
  const ui = await mount($)
  const keys = nodes(await ui.drawn())
    .filter(n => n.type === 'Button')
    .map(n => String(n.props?.key))
  await ui.unmount()
  return keys
}

test('an overdue audit gets a band with Run, [?] and [X]', async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - 9 * DAY).toISOString() } } })
  await start($)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /9 days ago/ }))?.text).toContain('9 days ago')
    for (const key of ['run', 'help', 'close']) expect(await ui.find({ type: 'Button', key })).toBeDefined()
    expect(await ui.find({ type: 'Button', key: 'snooze' })).toBeUndefined()
    await ui.unmount()
  }
})

test('a recent audit draws nothing', async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - DAY).toISOString() } } })
  expect(await newSession($)).toEqual([])
})

test('a headless session draws nothing', async ($, on) => {
  world(on, {})
  await start($, false)
  const ui = await mount($)
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()
})

test('the reminder shows in one session, and again 7 days later if the audit is not run', async ($, on) => {
  const { clock } = world(on, {})
  expect(await newSession($)).toContain('run')
  expect(await newSession($)).toEqual([])
  await clock.advance(6 * DAY)
  expect(await newSession($)).toEqual([])
  await clock.advance(DAY)
  expect(await newSession($)).toContain('run')
})

test('the session that runs the audit follows it to the report, and no other shows it', async ($, on) => {
  const files: Files = {}
  const { clock, runs } = world(on, files)
  const copied: string[] = []
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: { isCopied: true } }
  })
  await start($)
  const ui = await mount($)
  await ui.press({ key: 'run' })

  expect(runs).toHaveLength(1)
  expect(runs[0]?.slice(-4)).toEqual(['--state-dir', DIR, 'launch', '--json'])
  expect(await ui.find({ type: 'Text', text: /running/ })).toBeDefined()
  await ui.press({ key: 'copy' })
  expect(copied).toEqual([RESUME])

  files[`${DIR}/launch.json`] = { status: 'done', session_id: 's1', report: REPORT, resume: RESUME }
  await clock.advance(60_000)
  expect(await ui.find({ type: 'Button', key: 'open' })).toBeDefined()
  await ui.unmount()
  expect(await newSession($)).toEqual([])
})

test('a running audit draws nothing in a session that did not start it', async ($, on) => {
  world(on, { ...RUNNING })
  expect(await newSession($)).toEqual([])
})

test('an audit that ended unseen shows in the first new session only', async ($, on) => {
  world(on, { ...DONE })
  expect(await newSession($)).toContain('open')
  expect(await newSession($)).toEqual([])
})

test('[X] hides the band', async ($, on) => {
  world(on, { ...DONE })
  await start($)
  const ui = await mount($)
  await ui.press({ key: 'close' })
  expect(await ui.find({ type: 'Button' })).toBeUndefined()
  await ui.unmount()
})

test('an interval below one day counts as one day', { options: { intervalDays: 0 } }, async ($, on) => {
  world(on, { [`${DIR}/state.json`]: { last_run: { at: new Date(NOW - 60_000).toISOString() } } })
  expect(await newSession($)).toEqual([])
})

// A row of the band that never takes more than one line: a flat Box, no column.
function isOneRow(el: unknown): boolean {
  const node = el as Node
  if (node.type !== 'Box' || node.props?.flexDirection === 'column') return false
  return !(node.children ?? []).some(c => typeof c === 'object' && c !== null && (c as Node).type === 'Box')
}

// Draws the band in each of its states and hands each tree to check.
async function eachState($: Engine, files: Files, check: (name: string, drawn: unknown) => void) {
  await start($)
  const ui = await mount($)
  check('due', await ui.drawn())
  await ui.press({ key: 'run' })
  check('running', await ui.drawn())
  await ui.unmount()
  for (const [name, state] of [['ready', DONE], ['failed', FAILED]] as const) {
    for (const key of Object.keys(files)) delete files[key]
    Object.assign(files, state)
    await start($)
    const shown = await mount($)
    check(name, await shown.drawn())
    await shown.unmount()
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
  const ui = await mount($)
  await ui.press({ key: 'help' })
  expect(toasts).toEqual([])
  expect(logs).toHaveLength(3)
  const text = logs.join('\n')
  expect(text).toMatch(/transcripts/)
  expect(text).toMatch(/HTML report to \/home\/u\/\.local\/share\/workflow-audit/)
  expect(text).toMatch(/one session/)
  expect(text).toMatch(/at least 7 days old/)
  expect(text).toMatch(/again 7 days later/)
  expect(logs.every(line => line.length < 400)).toBe(true)
  await ui.unmount()
})

test('open report opens it in the browser through the script', async ($, on) => {
  const { runs } = world(on, { ...DONE })
  await start($)
  const ui = await mount($)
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
  const { runs } = world(on, {}, { platform: 'windows', env: WIN_ENV })
  await start($)
  const ui = await mount($)
  await ui.press({ key: 'run' })
  expect(runs[0]?.slice(0, 2)).toEqual(['py', '-3'])
  expect(runs[0]?.slice(-4)).toEqual(['--state-dir', WIN_DIR, 'launch', '--json'])
  await ui.unmount()
})

test('on Windows without the py launcher the script runs with python', async ($, on) => {
  const { runs } = world(on, {}, { platform: 'windows', env: WIN_ENV, missing: ['py'] })
  await start($)
  const ui = await mount($)
  await ui.press({ key: 'run' })
  expect(runs.map(argv => argv[0])).toEqual(['py', 'python'])
  await ui.unmount()
})
