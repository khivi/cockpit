import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

test('mod.deliver-expiry: an expired entry is neither sent nor deleted', async ($, on) => {
  const w = world(on)
  await start($)
  entry(w, '1-1.json', { text: 'stale', expiresInS: -1 })
  entry(w, '2-1.json', { text: 'fresh', expiresInS: 60 })

  await w.clock.advance(2_000)
  expect(w.submits).toEqual(['fresh'])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(true)

  await w.clock.advance(4_000)
  expect(w.submits).toEqual(['fresh'])
})

test('mod.deliver-expiry: an expired entry is read once, then skipped', async ($, on) => {
  const w = world(on)
  await start($)
  entry(w, '1-1.json', { text: 'stale', expiresInS: -1 })

  await w.clock.advance(6_000)
  expect(w.reads.filter(p => p.endsWith('/1-1.json'))).toHaveLength(1)
})
