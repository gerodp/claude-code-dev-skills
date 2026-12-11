import { describe, expect, test } from 'claude-code/testing'

import { decide } from './band'

const DAY = 86_400_000
const NOW = Date.parse('2026-06-30T12:00:00Z')
const at = (daysAgo: number) => new Date(NOW - daysAgo * DAY).toISOString()
const base = {
  now: NOW,
  intervalDays: 7,
  state: null,
  launch: null,
  snoozedUntil: null,
  acknowledged: null,
}

describe('decide', () => {
  const cases: Array<[string, Partial<Parameters<typeof decide>[0]>, ReturnType<typeof decide>]> = [
    ['never run', {}, { kind: 'due', days: null }],
    ['run 10 days ago', { state: { last_run: { at: at(10) } } }, { kind: 'due', days: 10 }],
    ['run 3 days ago', { state: { last_run: { at: at(3) } } }, null],
    ['interval from options', { intervalDays: 2, state: { last_run: { at: at(3) } } }, { kind: 'due', days: 3 }],
    ['snoozed', { snoozedUntil: NOW + DAY }, null],
    ['snooze over', { snoozedUntil: NOW - 1 }, { kind: 'due', days: null }],
    [
      'running',
      { launch: { status: 'running', started_at: at(0.01), resume: 'cd x && claude --resume a' } },
      { kind: 'running', resume: 'cd x && claude --resume a' },
    ],
    [
      'running for too long counts as gone',
      { launch: { status: 'running', started_at: at(1), resume: 'r' }, state: { last_run: { at: at(1) } } },
      null,
    ],
    [
      'report ready',
      { launch: { status: 'done', session_id: 'a', report: '/s/r.html', resume: 'r' } },
      { kind: 'ready', report: '/s/r.html', resume: 'r', sessionId: 'a' },
    ],
    [
      'report already acknowledged',
      { acknowledged: 'a', launch: { status: 'done', session_id: 'a', report: '/s/r.html', resume: 'r' }, state: { last_run: { at: at(0) } } },
      null,
    ],
    [
      'failed',
      { launch: { status: 'failed', session_id: 'b', log: '/s/run.log', resume: 'r' } },
      { kind: 'failed', log: '/s/run.log', resume: 'r', sessionId: 'b' },
    ],
  ]

  for (const [name, input, expected] of cases) {
    test(name, async () => {
      expect(decide({ ...base, ...input })).toEqual(expected)
    })
  }
})
