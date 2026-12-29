import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

const PATH = `${ROOT}/${WS}/1-1.json`

test('mod.deliver-inflight: a send in flight holds its claim until it settles', async ($, on) => {
  let release = () => {}
  const w = world(on, { holdSubmit: new Promise<void>(r => (release = r)) })
  await start($)
  entry(w, '1-1.json', { text: 'hello', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.files.has(PATH)).toBe(false)
  expect(w.files.has(`${PATH}.sending`)).toBe(true)
  expect(w.submits).toEqual([])

  release()
  await w.clock.settle()
  expect(w.submits).toEqual(['hello'])
  expect(w.files.has(`${PATH}.sending`)).toBe(false)
  expect(w.files.has(`${PATH}.done`)).toBe(true)
})

test('mod.deliver-inflight: a failed send settles as .failed, not .done', async ($, on) => {
  const w = world(on, { failRun: true })
  await start($)
  entry(w, '1-1.json', { text: '/nope', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.files.has(`${PATH}.failed`)).toBe(true)
  expect(w.files.has(`${PATH}.sending`)).toBe(false)
  expect(w.files.has(`${PATH}.done`)).toBe(false)
})

test('mod.deliver-inflight: a lost claim writes no marker', async ($, on) => {
  const w = world(on, { failRemove: true })
  await start($)
  entry(w, '1-1.json', { text: 'hello', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect([...w.files.keys()].filter(k => /\.(sending|done|failed)$/.test(k))).toEqual([])
})
