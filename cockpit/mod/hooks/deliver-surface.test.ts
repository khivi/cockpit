import { expect, test } from 'claude-code/testing'

import { ROOT, start, world, WS } from './testkit'

const SURFACE = 'SURF-A'

test('mod.deliver-surface: polls its own surface dir and the bare workspace dir, not another surface', async ($, on) => {
  const w = world(on, { env: { CMUX_SURFACE_ID: SURFACE } })
  await start($)
  const at = w.clock.now() / 1000 + 60
  const entry = (text: string) => JSON.stringify({ v: 1, text, tag: 't', expires_at: at })
  w.files.set(`${ROOT}/${WS}/${SURFACE}/1-1.json`, entry('mine'))
  w.files.set(`${ROOT}/${WS}/SURF-B/1-1.json`, entry('theirs'))
  w.files.set(`${ROOT}/${WS}/2-1.json`, entry('shared'))

  await w.clock.advance(8_000)
  expect(w.submits.sort()).toEqual(['mine', 'shared'])
  expect(w.files.has(`${ROOT}/${WS}/SURF-B/1-1.json`)).toBe(true)
})
