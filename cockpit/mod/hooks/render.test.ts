import { expect, test } from 'claude-code/testing'

import { start, world } from './testkit'

const band = JSON.stringify({ action: '🔔 #9 2 unresolved threads', text: '\x1b[38;5;243m🤖 Opus\x1b[0m   📁 repo\n\x1b[1;38;5;91m◫ PE-1\x1b[0m   LINE2', toasts: true })

test('mod.render: AbovePrompt draws only while an action is set', async ($, on) => {
  const w = world(on)
  w.footers.push('{"text":"LINE-TEXT"}')
  await start($)
  expect(JSON.stringify(await $.ui.render({ component: 'AbovePrompt', surface: 'terminal', props: { hasSurvey: false } } as any))).not.toContain('🔔')

  w.footers.push(band)
  await w.clock.advance(30_000)
  const drawn = JSON.stringify(await $.ui.render({ component: 'AbovePrompt', surface: 'terminal', props: { hasSurvey: false } } as any))
  expect(drawn).toContain('2 unresolved threads')
  expect(drawn).not.toContain('LINE-TEXT')
})

test('mod.render: the footer text leads StatusLine and keeps its colour and icons', async ($, on) => {
  const w = world(on)
  w.footers.push(band)
  let seen = ''
  on('ui.render', { component: 'StatusLine' }, (_: any, e: any, next: any) => {
    seen = e.props.text
    return next(e)
  })
  await start($)
  await $.ui.render({ component: 'StatusLine', surface: 'terminal', props: { text: 'USAGE' } } as any)
  expect(seen).toContain('\x1b[1;38;5;91m◫ PE-1\x1b[0m')
  expect(seen).toContain('🤖 Opus')
  expect(seen.indexOf('🤖 Opus')).toBeLessThan(seen.indexOf('◫ PE-1'))
  expect(seen.indexOf('LINE2')).toBeLessThan(seen.indexOf('USAGE'))
})
