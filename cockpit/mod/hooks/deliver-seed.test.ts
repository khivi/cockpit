import { expect, test } from 'claude-code/testing'

import { ROOT, start, world, WS } from './testkit'

const BODY = Array.from(
  { length: 300 },
  (_, i) => `line ${i}\t"double" 'single' $HOME \`tick\` naïve – 日本語 ✓ \\n\n`,
).join('')

// The daemon's `<time_ns>-<pid>.json` names, written back to back.
function seed(w: ReturnType<typeof world>, texts: string[]) {
  const at = w.clock.now() / 1000 + 600
  texts.forEach((text, i) => {
    const name = `${1766950000123456789n + BigInt(i)}-4242.json`
    w.files.set(`${ROOT}/${WS}/${name}`, JSON.stringify({ v: 1, wait_idle: false, text, tag: 'seed', expires_at: at }))
  })
}

test('mod.deliver-seed: a 20 KB body reaches prompt.submit byte-identical', async ($, on) => {
  expect(new TextEncoder().encode(BODY).length).toBeGreaterThan(20_000)
  const w = world(on)
  await start($)
  seed(w, [BODY])

  await w.clock.advance(2_000)
  expect(w.submits).toHaveLength(1)
  expect(w.submits[0] === BODY).toBe(true)
})

test('mod.deliver-seed: /color, prefix, body run in order, the body once and while busy', async ($, on) => {
  const w = world(on)
  await start($)
  seed(w, [
    '/color cyan',
    '/session-coordination',
    BODY,
  ])

  await w.clock.advance(2_000)
  expect(w.commands).toEqual([{ command: 'color', args: 'cyan' }])
  expect(w.submits).toEqual([])

  await w.clock.advance(2_000)
  expect(w.commands.map(c => c.command)).toEqual(['color', 'session-coordination'])
  expect(w.submits).toEqual([])
  await $.session.state({ status: 'busy' })

  await w.clock.advance(2_000)
  expect(w.submits).toHaveLength(1)
  expect(w.submits[0] === BODY).toBe(true)

  await w.clock.advance(6_000)
  expect(w.submits).toHaveLength(1)
  expect(w.commands).toHaveLength(2)
})
