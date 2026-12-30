import { expect, test } from 'claude-code/testing'

import { entry, start, world } from './testkit'

test('mod.commands-clash: a refused command name leaves the rest of the mod running', async ($, on) => {
  const w = world(on, { refuseCommand: 'cockpit-new' })
  await start($)

  expect(w.registered).toEqual(['cockpit-close', 'cockpit-broadcast', 'cockpit-nudge', 'cockpit-diff'])
  expect(w.runs.some(r => r.includes('footer'))).toBe(true)

  entry(w, '1-1.json', { text: 'hello', expiresInS: 60 })
  await w.clock.advance(2000)
  await w.clock.settle()
  expect(w.submits).toEqual(['hello'])
})
