import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

test('mod.deliver-ask-expiry: a busy ask waits, and is never sent once expired', async ($, on) => {
  const w = world(on)
  await start($)
  await $.session.state({ status: 'busy' })
  entry(w, '1-1.json', { wait_idle: true, text: 'review my branch', expiresInS: 5 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(true)

  await w.clock.advance(6_000)
  await $.session.state({ status: 'idle' })
  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
})

test('mod.deliver-ask-expiry: an idle session gets a fresh ask', async ($, on) => {
  const w = world(on)
  await start($)
  await $.session.state({ status: 'idle' })
  entry(w, '1-1.json', { wait_idle: true, text: 'review my branch', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual(['review my branch'])
})

test('mod.deliver-ask-expiry: a busy prompt seed still goes in mid-turn', async ($, on) => {
  const w = world(on)
  await start($)
  await $.session.state({ status: 'busy' })
  entry(w, '1-1.json', { text: 'task body', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual(['task body'])
})
