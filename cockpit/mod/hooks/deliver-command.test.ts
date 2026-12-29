import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

test('mod.deliver-command: a command entry runs only while the session is idle', async ($, on) => {
  const w = world(on)
  await start($)
  await $.session.state({ status: 'busy' })
  entry(w, '1-1.json', { text: '/color red', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.commands).toEqual([])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(true)

  await $.session.state({ status: 'idle' })
  await w.clock.advance(2_000)
  expect(w.commands).toEqual([{ command: 'color', args: 'red' }])
  expect(w.submits).toEqual([])
})

test('mod.deliver-command: a waiting command holds the prompt queued behind it', async ($, on) => {
  const w = world(on)
  await start($)
  await $.session.state({ status: 'busy' })
  entry(w, '1-1.json', { text: '/color red', expiresInS: 60 })
  entry(w, '2-1.json', { text: 'task body', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
})
