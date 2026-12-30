import { expect, test } from 'claude-code/testing'

import { entry, start, TYPED, world } from './testkit'

test('mod.commands-turn: a bare --context submits a prompt instead of running the CLI', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-new', args: 'feat-z --context --repo svc' })
  await w.clock.settle()
  expect(w.runs).toEqual([])
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('feat-z --context --repo svc')
})

test('mod.commands-turn: a valued --context submits a prompt focused on it', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-new', args: `feat-z --context 'the auth refactor'` })
  await w.clock.settle()
  expect(w.runs).toEqual([])
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('the auth refactor')
  expect(w.submits[0]).toContain('focus')
})

test('mod.commands-turn: cockpit-diff apply submits the notes procedure', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-diff', args: 'apply' })
  await w.clock.settle()
  expect(w.runs).toEqual([])
  expect(w.submits.length).toBe(1)
  expect(w.submits[0]).toContain('cockpit diff --comments')
  expect(w.submits[0]).toContain('cockpit diff --ack')
})

test('mod.commands-turn: a queued /cockpit-diff apply goes to the handler, not the engine', async ($, on) => {
  const w = world(on)
  await start($)
  entry(w, '1-1.json', { text: '/cockpit-diff apply', expiresInS: 60 })

  await w.clock.advance(2_000)
  await w.clock.settle()
  expect(w.commands).toEqual([])
  expect(w.submits.length).toBe(1)
})
