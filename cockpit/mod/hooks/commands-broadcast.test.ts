import { expect, test } from 'claude-code/testing'

import { start, TYPED, world } from './testkit'

const ARGV = ['py', '-P', '-m', 'cockpit.cli', 'broadcast']

test('mod.commands-broadcast: leading flags stay flags and the rest is one message', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-broadcast', args: 'hello world' })
  await $.command.run({ ...TYPED, command: 'cockpit-broadcast', args: '--dry --repo svc /compact now' })
  await $.command.run({ ...TYPED, command: 'cockpit-broadcast', args: `--worktree /w -- -x 'y z'` })

  expect(w.runs).toEqual([
    [...ARGV, '--', 'hello world'],
    [...ARGV, '--dry', '--repo', 'svc', '--', '/compact now'],
    [...ARGV, '--worktree', '/w', '--', '-x y z'],
  ])
})
