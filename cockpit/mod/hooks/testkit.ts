import type { CommandRunInput } from 'claude-code'
import { mock } from 'claude-code/testing'

// The engine beneath the mod, in memory: a queue dir, the CLI's answers, and
// a record of what the mod sent. Handlers take `any`: the mock's hook and `$`
// shapes differ from EngineInterface, so each one narrows the fields it reads.
export const ROOT = '/runtime/deliver'
export const WS = 'WS-1'

// Fields the engine stamps on a typed slash command.
export const TYPED: Pick<CommandRunInput, 'origin' | 'presentation'> = {
  origin: { kind: 'composer' },
  presentation: { isFullscreen: false, columns: 80 },
}

export type World = {
  files: Map<string, string>
  runs: string[][]
  timeouts: (number | undefined)[]
  reads: string[]
  submits: string[]
  commands: { command: string; args: string }[]
  registered: string[]
  clock: ReturnType<typeof mock.clock>
  status: 'idle' | 'busy'
  model: string
  toasts: { text: string; key?: string }[]
  footers: string[]
}

let current: World | undefined

export function world(
  on: any,
  opts: {
    status?: 'idle' | 'busy'
    failRemove?: boolean
    refuseCommand?: string
    failRun?: boolean
    holdSubmit?: Promise<void>
    dropSubmit?: string
    env?: Record<string, string>
  } = {},
): World {
  const w: World = {
    files: new Map(),
    runs: [],
    timeouts: [],
    reads: [],
    submits: [],
    commands: [],
    registered: [],
    clock: mock.clock(on, { now: 1_000_000_000 }),
    status: opts.status ?? 'idle',
    model: 'Opus',
    toasts: [],
    footers: [],
  }
  mock.env(on, { CMUX_WORKSPACE_ID: WS, COCKPIT_ARGV: '["py","-P","-m","cockpit.cli"]', ...opts.env })
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  on('session.state', (_: any, e: any) => ({ status: e.status }))
  on('command.register', (_: any, e: any) => {
    if (e.name === opts.refuseCommand) throw new Error(`"/${e.name}" refused: it is the user's /${e.name}`)
    w.registered.push(e.name)
    return { value: { command: e.name } }
  })
  on('session.id', () => ({ value: 'S1' }))
  on('session.cwd', () => ({ value: '/work/tree' }))
  on('session.model', () => ({ value: w.model }))
  on('session.usage', () => ({ value: { startedAt: 0, context: { window: 200000 }, rateLimits: [] } }))
  on('session.info', () => ({ value: { transcriptPath: '/t.jsonl', state: { status: w.status } } }))
  on('state.get', () => ({ value: { value: 'default', version: 1 } }))
  on('process.run', (_: any, e: any) => {
    w.runs.push([...e.argv])
    w.timeouts.push(e.init?.timeoutMs)
    let stdout = ''
    if (e.argv.includes('dir')) stdout = `${ROOT}\n`
    else if (e.argv.includes('footer')) stdout = w.footers.shift() ?? '{}'
    return { value: { exitCode: 0, stdout, stderr: '' } }
  })
  on('fs.exists', (_: any, e: any) => ({
    value: [...w.files.keys()].some(k => k.startsWith(`${e.path}/`)),
  }))
  on('fs.list', (_: any, e: any) => ({
    value: [...w.files.keys()]
      .filter(k => k.startsWith(`${e.path}/`) && !k.slice(e.path.length + 1).includes('/'))
      .map(k => ({ name: k.slice(e.path.length + 1), kind: 'file' })),
  }))
  on('fs.read', (_: any, e: any) => {
    w.reads.push(e.path)
    return { value: w.files.get(e.path) ?? '' }
  })
  on('fs.remove', (_: any, e: any) => {
    if (opts.failRemove || !w.files.delete(e.path)) throw new Error('ENOENT')
    return { value: undefined }
  })
  on('fs.rename', (_: any, e: any) => {
    const text = w.files.get(e.from)
    if (opts.failRemove || text === undefined) throw new Error('ENOENT')
    w.files.delete(e.from)
    w.files.set(e.to, text)
    return { value: undefined }
  })
  on('fs.write', (_: any, e: any) => {
    w.files.set(e.path, e.text)
    return { value: undefined }
  })
  on('ui.toast', (_: any, e: any) => {
    w.toasts.push({ text: e.text, key: e.key })
    return { value: undefined }
  })
  on('prompt.submit', async (_: any, e: any) => {
    await opts.holdSubmit
    if (opts.dropSubmit) return { drop: opts.dropSubmit }
    w.submits.push(e.text)
    return { text: e.text }
  })
  on('command.run', (_: any, e: any) => {
    if (opts.failRun) throw new Error('unknown command')
    w.commands.push({ command: e.command, args: e.args })
    return { text: '' }
  })
  current = w
  return w
}

export function entry(w: World, name: string, body: { text: string; expiresInS: number; wait_idle?: boolean }) {
  const expires_at = w.clock.now() / 1000 + body.expiresInS
  w.files.set(`${ROOT}/${WS}/${name}`, JSON.stringify({ v: 1, wait_idle: body.wait_idle ?? false, text: body.text, tag: 't', expires_at }))
}

export async function start($: any, isInteractive = true) {
  await $.session.start({ cwd: '/work/tree', surface: 'terminal', isInteractive })
  // session.start does not await its first footer refresh.
  await current?.clock.settle()
}
