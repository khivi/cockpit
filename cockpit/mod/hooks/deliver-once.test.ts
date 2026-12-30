import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

test('mod.deliver-once: an entry is removed, then sent once', async ($, on) => {
  const w = world(on)
  await start($)
  entry(w, '1-1.json', { text: 'hello\nworld', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual(['hello\nworld'])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(false)

  await w.clock.advance(2_000)
  expect(w.submits).toEqual(['hello\nworld'])
})

test('mod.deliver-once: a rejected claim sends nothing', async ($, on) => {
  const w = world(on, { failRemove: true })
  await start($)
  entry(w, '1-1.json', { text: 'hello', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual([])
})

test('mod.deliver-once: a send that throws settles as .failed', async ($, on) => {
  const w = world(on, { failRun: true })
  await start($)
  entry(w, '1-1.json', { text: '/nope', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(false)
  expect(w.files.has(`${ROOT}/${WS}/1-1.json.failed`)).toBe(true)
})
