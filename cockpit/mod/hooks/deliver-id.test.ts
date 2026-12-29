import { expect, test } from 'claude-code/testing'

import { ROOT, start, world, WS } from './testkit'

const ID = 'DELIVER-1'

test('mod.deliver-id: COCKPIT_DELIVER_ID wins over CMUX_WORKSPACE_ID for polling', async ($, on) => {
  const w = world(on, { env: { COCKPIT_DELIVER_ID: ID } })
  await start($)
  const at = w.clock.now() / 1000 + 60
  w.files.set(`${ROOT}/${WS}/1-1.json`, JSON.stringify({ v: 1, text: 'ws', tag: 't', expires_at: at }))
  w.files.set(`${ROOT}/${ID}/1-1.json`, JSON.stringify({ v: 1, text: 'seed', tag: 't', expires_at: at }))

  await w.clock.advance(4_000)
  expect(w.submits).toEqual(['seed'])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(true)
})

test('mod.deliver-id: without CMUX_WORKSPACE_ID it polls the spawn id and writes no pills', async ($, on) => {
  const w = world(on, { env: { COCKPIT_DELIVER_ID: ID, CMUX_WORKSPACE_ID: '' } })
  on('classic.PermissionRequest', () => ({}))
  await start($)
  const at = w.clock.now() / 1000 + 60
  w.files.set(`${ROOT}/${ID}/1-1.json`, JSON.stringify({ v: 1, text: 'seed', tag: 't', expires_at: at }))

  await w.clock.advance(2_000)
  await $.session.state({ status: 'busy' } as any)
  await $.classic.PermissionRequest({ hook_event_name: 'PermissionRequest', tool_name: 'Bash' } as any)
  expect(w.submits).toEqual(['seed'])
  expect(w.runs.filter(r => r.includes('state'))).toEqual([])
})

test('mod.deliver-id: a limux session polls LIMUX_WORKSPACE_ID alongside the spawn id', async ($, on) => {
  const w = world(on, { env: { COCKPIT_DELIVER_ID: ID, CMUX_WORKSPACE_ID: '', LIMUX_WORKSPACE_ID: 'LIMUX-1' } })
  await start($)
  const at = w.clock.now() / 1000 + 60
  w.files.set(`${ROOT}/${ID}/1-1.json`, JSON.stringify({ v: 1, text: 'seed', tag: 't', expires_at: at }))
  w.files.set(`${ROOT}/LIMUX-1/1-1.json`, JSON.stringify({ v: 1, text: 'later', tag: 't', expires_at: at }))

  await w.clock.advance(8_000)
  expect(w.submits.sort()).toEqual(['later', 'seed'])
  expect(w.runs.filter(r => r.includes('state'))).toEqual([])
})
