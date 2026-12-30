import { expect, test } from 'claude-code/testing'

import { ROOT, start, world, WS } from './testkit'

const PATH = `${ROOT}/${WS}/1-1.json`

function put(w: ReturnType<typeof world>, text: string, wait_idle: boolean) {
  const expires_at = w.clock.now() / 1000 + 60
  w.files.set(PATH, JSON.stringify({ v: 1, wait_idle, text, tag: 't', expires_at }))
}

test('mod.deliver-submit: a dropped prompt is a failed send', async ($, on) => {
  const w = world(on, { dropSubmit: 'blocked by a hook' })
  await start($)
  put(w, 'hello', false)

  await w.clock.advance(2_000)
  expect(w.files.has(`${PATH}.failed`)).toBe(true)
  expect(w.files.has(`${PATH}.sending`)).toBe(false)
})

test('mod.deliver-submit: a queued /cockpit-diff apply keeps its claim until the prompt entered', async ($, on) => {
  let release = () => {}
  const w = world(on, { holdSubmit: new Promise<void>(r => (release = r)) })
  await start($)
  put(w, '/cockpit-diff apply', false)

  await w.clock.advance(2_000)
  expect(w.files.has(`${PATH}.sending`)).toBe(true)
  release()
  await w.clock.settle()
  expect(w.submits).toHaveLength(1)
  expect(w.files.has(`${PATH}.sending`)).toBe(false)
})

test('mod.deliver-submit: a dropped queued /cockpit-diff apply is a failed send', async ($, on) => {
  const w = world(on, { dropSubmit: 'refused' })
  await start($)
  put(w, '/cockpit-diff apply', false)

  await w.clock.advance(2_000)
  expect(w.files.has(`${PATH}.failed`)).toBe(true)
})
