import { expect, test } from 'claude-code/testing'

import { start, world } from './testkit'

const count = (runs: string[][], verb: string) => runs.filter(r => r.includes(verb)).length

test('mod.refresh: the footer refresh does not spawn a stash', async ($, on) => {
  const w = world(on)
  await start($)
  expect(count(w.runs, 'stash')).toBe(1)
  expect(count(w.runs, 'footer')).toBe(1)

  await w.clock.advance(30_000)
  expect(count(w.runs, 'footer')).toBe(2)
  expect(count(w.runs, 'stash')).toBe(1)
})

test('mod.refresh: Stop runs the pill write, then next, then the footer refresh', async ($, on) => {
  const w = world(on)
  on('classic.Stop', () => ({}))
  await start($)
  w.runs.length = 0
  await $.classic.Stop({ hook_event_name: 'Stop' } as any)
  expect(count(w.runs, 'stop')).toBe(1)
  expect(count(w.runs, 'footer')).toBe(1)
  expect(count(w.runs, 'stash')).toBe(0)
})

test('mod.refresh: StopFailure ends the turn the same way Stop does', async ($, on) => {
  const w = world(on)
  on('classic.StopFailure', () => ({}))
  await start($)
  w.runs.length = 0
  await $.classic.StopFailure({ hook_event_name: 'StopFailure', error: 'server_error' } as any)
  expect(count(w.runs, 'stop')).toBe(1)
  expect(count(w.runs, 'footer')).toBe(1)
})

test('mod.restamp: a model change re-stashes on the next footer tick, once', async ($, on) => {
  const w = world(on)
  await start($)
  w.model = 'Sonnet'
  await w.clock.advance(30_000)
  const stashes = w.runs.filter(r => r.includes('stash'))
  expect(stashes.length).toBe(2)
  await w.clock.advance(30_000)
  expect(w.runs.filter(r => r.includes('stash')).length).toBe(2)
})
