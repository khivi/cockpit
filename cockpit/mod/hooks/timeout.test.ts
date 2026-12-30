import { expect, test } from 'claude-code/testing'

import { start, TYPED, world } from './testkit'

test('mod.commands: new gets the long timeout, other subcommands keep 20s', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0
  w.timeouts.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-new', args: 'feat-y' })
  await $.command.run({ ...TYPED, command: 'cockpit-close', args: 'feat-x' })

  expect(w.timeouts).toEqual([600_000, 20_000])
})
