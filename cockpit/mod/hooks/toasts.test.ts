import { expect, test } from 'claude-code/testing'

import { start, world } from './testkit'

const footer = (pr: object | null, toasts = true) => JSON.stringify({ pr, toasts })
const pr = (over: object = {}) => ({ number: 7, ci: 'passed', review: 'REVIEW_REQUIRED', state: 'OPEN', ...over })

test('mod.toast-transition: each change toasts once and an unchanged poll does not', async ($, on) => {
  const w = world(on)
  w.footers.push(footer(pr()))
  await start($)
  w.footers.push(footer(pr({ ci: 'failed:1' })), footer(pr({ ci: 'failed:1' })))
  await w.clock.advance(30_000)
  await w.clock.advance(30_000)
  expect(w.toasts).toEqual([{ text: 'CI failing on #7', key: 'pr-7' }])

  w.footers.push(footer(pr({ ci: 'failed:1', review: 'APPROVED' })))
  await w.clock.advance(30_000)
  w.footers.push(footer(pr({ ci: 'failed:1', review: 'CHANGES_REQUESTED' })))
  await w.clock.advance(30_000)
  w.footers.push(footer(pr({ ci: 'failed:1', review: 'CHANGES_REQUESTED', state: 'MERGED' })))
  await w.clock.advance(30_000)
  expect(w.toasts.map(t => t.text)).toEqual([
    'CI failing on #7',
    '#7 approved',
    '#7 changes requested',
    '#7 merged',
  ])
})

test('mod.toast-first-poll: the first poll records without a toast, and a new PR number re-records', async ($, on) => {
  const w = world(on)
  w.footers.push(footer(pr({ ci: 'failed:2', review: 'APPROVED', state: 'MERGED' })))
  await start($)
  expect(w.toasts).toEqual([])

  w.footers.push(footer(pr({ number: 8, ci: 'failed:1' })))
  await w.clock.advance(30_000)
  expect(w.toasts).toEqual([])
})

test('mod.toast-off: mod_toasts false means no toast', async ($, on) => {
  const w = world(on)
  w.footers.push(footer(pr(), false))
  await start($)
  w.footers.push(footer(pr({ ci: 'failed:1', state: 'MERGED' }), false))
  await w.clock.advance(30_000)
  expect(w.toasts).toEqual([])
})
