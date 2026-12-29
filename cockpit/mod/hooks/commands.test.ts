import { expect, test } from 'claude-code/testing'

import { start, TYPED, world } from './testkit'

const ARGV = ['py', '-P', '-m', 'cockpit.cli']

test('mod.commands: each command runs only its own subcommand, as argv', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'cockpit-broadcast', args: `--dry 'a; $(rm -rf ~) "b"'` })
  await $.command.run({ ...TYPED, command: 'cockpit-close', args: 'feat-x --dry-run' })
  await $.command.run({ ...TYPED, command: 'cockpit-nudge', args: `mute --reason 'it'\\''s noisy'` })
  await $.command.run({ ...TYPED, command: 'cockpit-diff', args: '--branch' })
  await $.command.run({ ...TYPED, command: 'cockpit-new', args: 'feat-y -- do; this' })

  expect(w.runs).toEqual([
    [...ARGV, 'broadcast', '--dry', '--', 'a; $(rm -rf ~) "b"'],
    [...ARGV, 'close', 'feat-x', '--dry-run'],
    [...ARGV, 'nudge', 'mute', '--reason', "it's noisy"],
    [...ARGV, 'diff', '--branch'],
    [...ARGV, 'new', 'feat-y', '--', 'do;', 'this'],
  ])
  expect(w.submits).toEqual([])
})

test('mod.commands: another command passes through untouched', async ($, on) => {
  const w = world(on)
  await start($)
  w.runs.length = 0

  await $.command.run({ ...TYPED, command: 'compact', args: '' })
  expect(w.runs).toEqual([])
  expect(w.commands).toEqual([{ command: 'compact', args: '' }])
})
