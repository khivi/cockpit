import type { EngineInterface, Register } from 'claude-code'

// The mod holds no cockpit logic: every hook runs `$COCKPIT_ARGV <sub> ...`
// with an argv list, never a shell string, and the CLI writes every cell and pill.

const POLL_MS = 2_000
const FOOTER_MS = 30_000
const RUN_TIMEOUT_MS = 20_000
const NEW_TIMEOUT_MS = 600_000 // engine maximum; git fetch + worktree add + workspace wait

type Footer = { action: string; text: string; short: string }
type Pr = { number: number; ci?: string; review?: string; state?: string }
type Entry = { v?: number; wait_idle?: boolean; text?: string; expires_at?: number }
type Ran = { exitCode: number; stdout: string; stderr: string }

const COMMANDS = [
  {
    name: 'cockpit-new',
    sub: 'new',
    description: 'Create a git worktree + workspace for a new branch, existing PR, or ticket.',
    argumentHint: '<branch|PR|url> | --pr N | --branch X [--repo R] [--context [<text>]] [-- <text...>]',
  },
  {
    name: 'cockpit-close',
    sub: 'close',
    description: 'Queue a worktree + workspace teardown for the daemon (defaults to this one).',
    argumentHint: '[branch|slug|path] [--force] [--dry-run]',
  },
  {
    name: 'cockpit-broadcast',
    sub: 'broadcast',
    description: 'Send a line of text to every idle Claude session cockpit knows about.',
    argumentHint: '[--dry] [--repo NAME | --worktree PATH] <message>',
  },
  {
    name: 'cockpit-nudge',
    sub: 'nudge',
    description: "Inspect or change cockpit's nudge mutes and snoozes for this branch's PR.",
    argumentHint: 'mute|unmute|snooze|wake|list|status|clear|lock|unlock [--until 2h] [--reason ...]',
  },
  {
    name: 'cockpit-diff',
    sub: 'diff',
    description: "Open this worktree's diff in cmux's viewer, or address the notes left in it.",
    argumentHint: 'apply | [--branch|--staged|--unstaged|--last-turn] [--base REF]',
  },
] as const

const SUBS: Record<string, string> = Object.fromEntries(COMMANDS.map(c => [c.name, c.sub]))

const NEW_CONTEXT_PROMPT = (args: string, topic: string) => `Run \`cockpit new\` with the Bash tool to start a new workspace, then paste its stdout verbatim.

The arguments are: ${args}

${
  topic
    ? `They contain \`--context\` with the focus \`${topic}\`. Replace both with \`--context '<hand-over>'\`, where the hand-over is what the new workspace needs from this session about that focus, written by you before the Bash call.`
    : 'They contain a bare \`--context\`. Replace it with \`--context \'<hand-over>\'\`, where the hand-over is what the new workspace needs from this session, written by you before the Bash call.'
} Pass every other token as typed. Quote free text (the hand-over, anything after \`--\`) in single quotes, each embedded \`'\` written as \`'\\''\`.

Select, don't summarize. Carry only what the new workspace cannot re-derive from its repo: the goal in a sentence, decisions made and why, approaches ruled out, open questions and what blocks them, and exact identifiers (PR numbers, ticket keys, URLs, file paths, error strings). Leave out file contents, diffs, command output and unrelated topics. Mark unchecked claims as unverified. Never carry a credential, token or personal data; name the env var instead. One honest line beats padding when there is little to hand over.

If no \`--repo\` was typed, the source names no repo, and the work belongs in another configured repo, add \`--repo <name>\`. The seeded prompt runs in the new workspace, not here; after reporting the result, stop.`

const DIFF_APPLY_PROMPT = `Address the line notes a reviewer left on this worktree's diff, in this order:

1. Run \`cockpit diff --comments\` with the Bash tool to read them. Each prints as \`file:line — remark\`.
2. Address every one, in this worktree.
3. Run \`cockpit diff --ack\` once they are addressed.

\`--ack\` retires the notes and closes the diff tab, and it is not reversible. If you cannot action a note, say so and do not ack. The notes never reach GitHub: do not reply on the PR.`

let argv: string[] = ['cockpit']
let workspace = ''
let queues: string[] = []
let interactive = true
let root = ''
let footer: Footer = { action: '', text: '', short: '' }
let idle = true
let delivering = false
let stamped = ''
// undefined: nothing recorded yet, so the next poll records without a toast.
let lastPr: Pr | null | undefined
const expired = new Set<string>()

function parseArgv(raw: string | undefined): string[] {
  if (!raw) return ['cockpit']
  try {
    const parsed: unknown = JSON.parse(raw)
    if (Array.isArray(parsed) && parsed.length > 0 && parsed.every(p => typeof p === 'string')) {
      return parsed as string[]
    }
  } catch {}
  return ['cockpit']
}

// POSIX-shell word splitting with quotes and backslashes, and no expansion:
// `$(...)`, `;` and globs arrive as literal characters.
function splitWords(input: string): string[] {
  const words: string[] = []
  let word = ''
  let inWord = false
  let quote: '' | "'" | '"' = ''
  for (let i = 0; i < input.length; i++) {
    const c = input.charAt(i)
    const after = input.charAt(i + 1)
    if (quote === "'") {
      if (c === "'") quote = ''
      else word += c
    } else if (quote === '"') {
      if (c === '"') quote = ''
      else if (c === '\\' && after !== '' && '"\\$`'.includes(after)) {
        word += after
        i++
      } else word += c
    } else if (c === "'" || c === '"') {
      quote = c
      inWord = true
    } else if (c === '\\' && after !== '') {
      word += after
      i++
      inWord = true
    } else if (/\s/.test(c)) {
      if (inWord) words.push(word)
      word = ''
      inWord = false
    } else {
      word += c
      inWord = true
    }
  }
  if (inWord) words.push(word)
  return words
}

// `cockpit broadcast` takes one message: keep its leading flags, join the rest.
function broadcastWords(words: string[]): string[] {
  let i = 0
  while (i < words.length) {
    const word = words[i]
    if (word === '--dry') i += 1
    else if ((word === '--repo' || word === '--worktree') && i + 1 < words.length) i += 2
    else break
  }
  const rest = words.slice(words[i] === '--' ? i + 1 : i)
  return rest.length ? [...words.slice(0, i), '--', rest.join(' ')] : words.slice(0, i)
}

// undefined: no `--context`; '': bare; else the topic the hand-over should focus on.
function contextTopic(words: string[]): string | undefined {
  const i = words.indexOf('--context')
  if (i === -1 || words.slice(0, i).includes('--')) return undefined
  const value = words[i + 1]
  return value === undefined || value.startsWith('-') ? '' : value
}

async function run($: EngineInterface, args: string[], init: { stdin?: string; cwd?: string; timeoutMs?: number } = {}): Promise<Ran> {
  try {
    return await $.process.run([...argv, ...args], { timeoutMs: RUN_TIMEOUT_MS, ...init })
  } catch (err) {
    return { exitCode: -1, stdout: '', stderr: String(err) }
  }
}

async function stash($: EngineInterface, data: Record<string, unknown>): Promise<void> {
  const sid = await $.session.id()
  await run($, ['mod', 'stash', '--sid', sid], { stdin: JSON.stringify(data) })
}

function toastChanges($: EngineInterface, prev: Pr, pr: Pr): void {
  const key = `pr-${pr.number}`
  const say = (text: string) => $.ui.toast(text, { place: 'bar', key })
  const failing = (ci?: string) => (ci ?? '').startsWith('failed')
  if (failing(pr.ci) && !failing(prev.ci)) say(`CI failing on #${pr.number}`)
  if (pr.review !== prev.review) {
    if (pr.review === 'APPROVED') say(`#${pr.number} approved`)
    else if (pr.review === 'CHANGES_REQUESTED') say(`#${pr.number} changes requested`)
  }
  if (pr.state !== prev.state && (pr.state === 'MERGED' || pr.state === 'CLOSED')) {
    say(`#${pr.number} ${pr.state.toLowerCase()}`)
  }
}

function trackPr($: EngineInterface, parsed: { pr?: Pr | null; toasts?: boolean }): void {
  const pr = parsed.pr && typeof parsed.pr.number === 'number' ? parsed.pr : null
  const prev = lastPr
  lastPr = pr
  if (prev && pr && prev.number === pr.number && parsed.toasts !== false) toastChanges($, prev, pr)
}

const stampKey = (sid: string, model: string, transcriptPath: string): string =>
  JSON.stringify([sid, model, transcriptPath])

// `/model` and `/clear` fire no session.start, so the footer tick re-stashes on change.
async function restamp($: EngineInterface, sid: string): Promise<void> {
  const [info, model] = await Promise.all([$.session.info(), $.session.model()])
  const key = stampKey(sid, model, info.transcriptPath)
  if (key === stamped) return
  stamped = key
  await stash($, { model, transcript_path: info.transcriptPath })
}

async function refresh($: EngineInterface): Promise<void> {
  const [sid, cwd] = await Promise.all([$.session.id(), $.session.cwd()])
  await restamp($, sid)
  const ran = await run($, ['mod', 'footer', '--cwd', cwd, '--sid', sid])
  if (ran.exitCode !== 0) return
  try {
    const parsed = JSON.parse(ran.stdout)
    footer = {
      action: String(parsed.action ?? ''),
      text: String(parsed.text ?? ''),
      short: String(parsed.short ?? ''),
    }
    trackPr($, parsed)
  } catch {
    return
  }
  $.ui.invalidate('ui.render')
}

// A command.run hook holds the turn a submit would wait on, so the prompt goes
// out from a timer once the hook has returned.
function later($: EngineInterface, text: string): void {
  $.clock.after(0, () => void $.prompt.submit({ text }).catch(() => {}))
}

// A dropped prompt never entered: throw so a queued send is marked failed.
async function submit($: EngineInterface, text: string, wait?: false): Promise<void> {
  const result = await $.prompt.submit(wait === false ? { text, wait } : { text })
  if (result.drop !== undefined) throw new Error(`prompt dropped: ${result.drop}`)
}

// `queued`: reached from the queue, outside any command turn, so the prompt is
// awaited and the entry stays claimed until it has entered.
async function handle($: EngineInterface, sub: string, args: string, queued = false): Promise<{ text: string }> {
  const words = sub === 'broadcast' ? broadcastWords(splitWords(args)) : splitWords(args)
  const topic = sub === 'new' ? contextTopic(words) : undefined
  const prompt = topic !== undefined ? NEW_CONTEXT_PROMPT(args, topic) : sub === 'diff' && words.length === 1 && words[0] === 'apply' ? DIFF_APPLY_PROMPT : undefined
  if (prompt !== undefined) {
    if (queued) await submit($, prompt)
    else later($, prompt)
    return { text: topic !== undefined ? 'cockpit: writing the hand-over for the new workspace' : 'cockpit: addressing the diff notes' }
  }
  const cwd = await $.session.cwd()
  const ran = await run($, [sub, ...words], { cwd, timeoutMs: sub === 'new' ? NEW_TIMEOUT_MS : RUN_TIMEOUT_MS })
  const out = `${ran.stdout}${ran.stderr}`.trim()
  return { text: out || `cockpit ${sub} exited ${ran.exitCode}` }
}

const isCommand = (text: string): boolean => text.trimStart().startsWith('/')

async function send($: EngineInterface, entry: Entry): Promise<void> {
  const text = entry.text ?? ''
  if (!isCommand(text)) {
    await submit($, text, entry.wait_idle ? undefined : false)
    return
  }
  const body = text.trimStart().slice(1)
  const gap = body.search(/\s/)
  const command = gap === -1 ? body : body.slice(0, gap)
  const args = gap === -1 ? '' : body.slice(gap + 1).trim()
  const sub = SUBS[command]
  if (sub) await handle($, sub, args, true)
  else await $.command.run({ command, args })
}

// At most once: the entry is renamed to `.sending` before it is sent, and a
// rejected rename means another poll took it.
// Expired entries stay for the daemon to prune.
async function poll($: EngineInterface): Promise<void> {
  if (delivering || !root || !queues.length) return
  delivering = true
  try {
    for (const queue of queues) if (await drain($, `${root}/${queue}`)) return
  } finally {
    delivering = false
  }
}

// True when this poll is spent: an entry went out, or one is held for idle.
async function drain($: EngineInterface, dir: string): Promise<boolean> {
  if (!(await $.fs.exists(dir))) return false
  const names = (await $.fs.list(dir))
    .filter((f: { name: string; kind: string }) => f.kind === 'file' && f.name.endsWith('.json'))
    .map((f: { name: string }) => f.name)
    .sort()
  for (const seen of expired) if (seen.startsWith(`${dir}/`) && !names.includes(seen.slice(dir.length + 1))) expired.delete(seen)
  const now = await $.clock.now()
  for (const name of names) {
    const path = `${dir}/${name}`
    if (expired.has(path)) continue
    let entry: Entry
    try {
      entry = JSON.parse(await $.fs.read(path))
    } catch {
      continue
    }
    if (typeof entry.expires_at !== 'number') continue
    if (entry.expires_at * 1000 <= now) {
      expired.add(path)
      continue
    }
    // A command (`/` text) or a `wait_idle` entry waits for idle and holds the
    // queue behind it, so order holds and it is re-checked against its expiry.
    // A seed goes in mid-turn.
    if ((entry.wait_idle || isCommand(entry.text ?? '')) && !idle) return true
    // Renaming the entry to `.sending` is the claim: one poll wins, a loser
    // writes nothing. The claim holds the daemon's confirm off until the
    // outcome is known; a submit can wait out a whole turn.
    const sending = `${path}.sending`
    try {
      await $.fs.rename(path, sending)
    } catch {
      return true
    }
    // The settle renames the claim to its one terminal state, which the daemon reads.
    try {
      await send($, entry)
    } catch (err) {
      await $.fs.rename(sending, `${path}.failed`).catch(() => {})
      throw err
    }
    await $.fs.rename(sending, `${path}.done`).catch(() => {})
    return true
  }
  return false
}

// Shared by Stop and StopFailure: StopFailure (an API error ended the turn) has no
// background_tasks, so `mod stop` sets idle= there too.
async function endTurn<R>($: EngineInterface, e: object, next: () => Promise<R>): Promise<R> {
  if (!interactive) return next()
  const [sid, cwd] = await Promise.all([$.session.id(), $.session.cwd()])
  await run($, ['mod', 'stop', '--sid', sid, '--cwd', cwd], { stdin: JSON.stringify(e) })
  const result = await next()
  await refresh($)
  return result
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const result = await next(e)
    expired.clear()
    lastPr = undefined
    const [rawArgv, ws, surface, deliverId, limuxId, info, mode, model, sid] = await Promise.all([
      $.env.get('COCKPIT_ARGV'),
      $.env.get('CMUX_WORKSPACE_ID'),
      $.env.get('CMUX_SURFACE_ID'),
      $.env.get('COCKPIT_DELIVER_ID'),
      $.env.get('LIMUX_WORKSPACE_ID'),
      $.session.info(),
      $.state.get({ plugin: 'engine', key: 'mode' }),
      $.session.model(),
      $.session.id(),
    ])
    argv = parseArgv(rawArgv)
    // A headless `claude -p` inherits the parent's workspace id; it must not drain its queue or write its pills.
    interactive = e.isInteractive
    workspace = interactive ? (ws ?? '') : ''
    // limux gives no CMUX_WORKSPACE_ID: poll the spawn-set id (else the cmux workspace) and limux's own id; pills stay on CMUX_WORKSPACE_ID.
    // A spawn's seeds queue under `<workspace>/<surface>`, so a second session split into the workspace cannot claim them.
    const own = workspace && surface ? `${workspace}/${surface}` : ''
    queues = interactive ? [...new Set([own, deliverId || workspace, limuxId].filter((q): q is string => !!q))] : []
    idle = (info.state?.status ?? 'idle') === 'idle'
    // A user command of the same name (an old `cockpit setup` copy) makes
    // register throw; it must cost that one command, not the band and queue.
    const registered = COMMANDS.map(async c => {
      try {
        await $.command.register({
          name: c.name,
          description: c.description,
          argumentHint: c.argumentHint,
          immediate: true,
        })
      } catch {}
    })
    stamped = stampKey(sid, model, info.transcriptPath)
    const stashed = stash($, {
      model,
      transcript_path: info.transcriptPath,
      permission_mode: mode.value,
    })
    if (queues.length) {
      const ran = await run($, ['mod', 'dir'])
      root = ran.exitCode === 0 ? ran.stdout.trim() : ''
      if (root) $.clock.every(POLL_MS, () => void poll($).catch(() => {}))
    }
    $.clock.every(FOOTER_MS, () => void refresh($).catch(() => {}))
    void refresh($).catch(() => {})
    await Promise.all([...registered, stashed])
    return result
  })

  on('session.measure', async ($, e, next) => {
    const result = await next(e)
    await stash($, { usage: e })
    return result
  })

  on('state.set', { plugin: 'engine', key: 'mode' }, async ($, e, next) => {
    const result = await next(e)
    await stash($, { permission_mode: e.value })
    return result
  })

  on('session.state', async ($, e, next) => {
    idle = e.status === 'idle'
    if (e.status === 'busy' && workspace) await run($, ['mod', 'state', 'busy'])
    return next(e)
  })

  on('classic.PermissionRequest', async ($, e, next) => {
    if (workspace) await run($, ['mod', 'state', 'waiting', '--tool', String(e.tool_name ?? '')])
    return next(e)
  })

  on('classic.Stop', ($, e, next) => endTurn($, e, () => next(e)))
  on('classic.StopFailure', ($, e, next) => endTurn($, e, () => next(e)))

  on('command.run', async ($, e, next) => {
    const sub = SUBS[e.command]
    if (!sub) return next(e)
    return handle($, sub, e.args)
  })

  // Above the prompt only while my own PR needs me.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey || !footer.action) return next(e)
    const { Text } = $.ui.resolve(e)
    return <Text color="yellow">{footer.action}</Text>
  })

  // Our two lines first; `text` alone holds SGR and OSC 8, so other plugins
  // and the engine still draw the rest through `next`.
  on('ui.render', { component: 'StatusLine' }, (_$, e, next) => {
    if (!footer.text) return next(e)
    const text = [footer.text, e.props.text].filter(Boolean).join('\n')
    return next({ ...e, props: { ...e.props, text } })
  })

  on('ui.render', { component: 'BesidePrompt' }, async ($, e, next) => {
    if (!footer.short) return next(e)
    const { Text } = $.ui.resolve(e)
    return <Text dimColor>{footer.short}</Text>
  })
}
