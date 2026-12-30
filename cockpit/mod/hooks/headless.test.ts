import { expect, test } from 'claude-code/testing'

import { entry, ROOT, start, world, WS } from './testkit'

test('mod.headless: a non-interactive session neither polls nor writes pills', async ($, on) => {
  const w = world(on)
  on('classic.Stop', () => ({}))
  on('classic.PermissionRequest', () => ({}))
  await start($, false)
  entry(w, '1-1.json', { text: 'hello', expiresInS: 60 })

  await w.clock.advance(4_000)
  await $.session.state({ status: 'busy' } as any)
  await $.classic.PermissionRequest({ hook_event_name: 'PermissionRequest', tool_name: 'Bash' } as any)
  await $.classic.Stop({ hook_event_name: 'Stop' } as any)

  expect(w.submits).toEqual([])
  expect(w.files.has(`${ROOT}/${WS}/1-1.json`)).toBe(true)
  expect(w.runs.filter(r => r.includes('state') || r.includes('stop') || r.includes('dir'))).toEqual([])
})
