# Changelog

## [8.0.1](https://github.com/khivi/cockpit/compare/v8.0.0...v8.0.1) (2026-12-31)


### Bug Fixes

* **sidebar:** never close a user's workspace when dissolving a fold ([#783](https://github.com/khivi/cockpit/issues/783)) ([a075e82](https://github.com/khivi/cockpit/commit/a075e82b5fb55061d0e374db1a43af0fc837f451))

## [8.0.0](https://github.com/khivi/cockpit/compare/v7.1.3...v8.0.0) (2026-12-31)


### ⚠ BREAKING CHANGES

* the statusLine, hooks and commands that `cockpit setup` wrote to ~/.claude are removed and replaced by the mod. Re-run `cockpit setup`.
* `cockpit nudge forget` is now `cockpit nudge clear`. A muted PR's merged worktree now autocloses; `cockpit nudge lock` is the only hold.
* repaint nudge mute/unmute at once and drop the PR argument ([#734](https://github.com/khivi/cockpit/issues/734))
* **config:** a config still using a retired top-level key is silently ignored instead of failing at startup.
* a config leaving skills.review unset previously seeded the built-in /review in every auto-spawned review worktree; it now seeds cockpit's own review prose. Set "skills": {"review": "/review"} to keep the old behaviour. orphan_nudge_grace_hours is no longer read; preflight ignores the leftover key rather than failing, so an existing config needs no edit.
* **spawn:** gate the ticket prompt on the repo provider, drop superseded ticket keys ([#356](https://github.com/khivi/cockpit/issues/356))

### Features

* append-only action log of sends, skips, teardowns and spawns ([#618](https://github.com/khivi/cockpit/issues/618)) ([58712b5](https://github.com/khivi/cockpit/commit/58712b551a244070806a99bd7acc1f244fe72b69))
* append-only actions.jsonl log of sends, skips, teardowns and spawns ([58712b5](https://github.com/khivi/cockpit/commit/58712b551a244070806a99bd7acc1f244fe72b69))
* **broadcast:** queue a line for a busy session under --worktree ([#677](https://github.com/khivi/cockpit/issues/677)) ([87f60a9](https://github.com/khivi/cockpit/commit/87f60a9eacbf45b9d9211fa45757ca01e976e6e1))
* **broadcast:** scope the fan-out to one repo with --repo ([#442](https://github.com/khivi/cockpit/issues/442)) ([90ad7a4](https://github.com/khivi/cockpit/commit/90ad7a4bfed6549c9d060a764cb1f364af377c6e))
* **cli:** add cockpit broadcast to send text to every idle session ([#321](https://github.com/khivi/cockpit/issues/321)) ([805fcc8](https://github.com/khivi/cockpit/commit/805fcc858d62bbb837be02ee78064aba4017eb40))
* **cli:** add cockpit config inspect and sanitize externally-authored cell text ([#484](https://github.com/khivi/cockpit/issues/484)) ([16030dd](https://github.com/khivi/cockpit/commit/16030dd8f5218effd2f2920e08211efdd063ded5))
* **cli:** add read-only cockpit status for parked repos and queued retries ([#617](https://github.com/khivi/cockpit/issues/617)) ([9370053](https://github.com/khivi/cockpit/commit/937005386dabe92be254e7345cd2e2037958ab85))
* **close:** warn when a server is still listening from the worktree ([#627](https://github.com/khivi/cockpit/issues/627)) ([55742cb](https://github.com/khivi/cockpit/commit/55742cb7965a4bd18af0fed834373d5049771104))
* **cmux:** confirm a seeded first turn lands, and re-deliver the ones that don't ([#497](https://github.com/khivi/cockpit/issues/497)) ([74bec06](https://github.com/khivi/cockpit/commit/74bec0677a6511124707b4ebad929aaa0df4f33d))
* **cmux:** fold CI into the sidebar PR pill ([#403](https://github.com/khivi/cockpit/issues/403)) ([f987b9f](https://github.com/khivi/cockpit/commit/f987b9f50f1089a1d150d3eccf2bdf2209b64c50))
* **cmux:** fold coworker reviews into one bottom sidebar group ([#284](https://github.com/khivi/cockpit/issues/284)) ([d6b6267](https://github.com/khivi/cockpit/commit/d6b6267f7395a77c7a1f1732cc0a09a169efb6f2))
* **cmux:** fold stacked PRs into one sidebar group ([#281](https://github.com/khivi/cockpit/issues/281)) ([f3c38ea](https://github.com/khivi/cockpit/commit/f3c38ea0444acbe4e87ab481d639dbc2dfb45891))
* cockpit watch --setup runs setup before the daemon ([#753](https://github.com/khivi/cockpit/issues/753)) ([6b4ff7e](https://github.com/khivi/cockpit/commit/6b4ff7e1657572e60d6f0f018f7b4fb611480efa))
* **colors:** theme-safe /color hues, and tint the footer's repo name ([#774](https://github.com/khivi/cockpit/issues/774)) ([a6ead74](https://github.com/khivi/cockpit/commit/a6ead74cd191d4ca6b51c17e05300beba2e35793))
* **commands:** ship /cockpit-nudge and hide the config-invoked shims from usage ([#448](https://github.com/khivi/cockpit/issues/448)) ([45a3020](https://github.com/khivi/cockpit/commit/45a3020b5bb19e18d81039d0073be17a834beef0))
* **config:** orgs — a load-time defaults layer for many-small-repos setups ([#293](https://github.com/khivi/cockpit/issues/293)) ([8dd8b2b](https://github.com/khivi/cockpit/commit/8dd8b2bcc1c1c8c8858faed32336ca9f81d22601))
* **config:** unify ticket field names across providers, and correct the docs ([#353](https://github.com/khivi/cockpit/issues/353)) ([e93bdb1](https://github.com/khivi/cockpit/commit/e93bdb1c61b73b211eaa474e396115600cbd7e45))
* **cycle:** update stale approved/snoozed PR branches server-side ([#432](https://github.com/khivi/cockpit/issues/432)) ([07d4f7b](https://github.com/khivi/cockpit/commit/07d4f7b9bae766668b9d646c5f43c09b0a6fd742))
* **dev:** sandboxed dev runs, a --dry daemon mode, and machine-local runtime state ([#391](https://github.com/khivi/cockpit/issues/391)) ([15e2587](https://github.com/khivi/cockpit/commit/15e25876340fb7ebfe65c06cb306b97d1790e9bf))
* **diff:** fall back to --unstaged on a trunk branch with no PR ([#551](https://github.com/khivi/cockpit/issues/551)) ([ee73c94](https://github.com/khivi/cockpit/commit/ee73c943d7ff80a8fa3485055b414c49d97c2e5d))
* **diff:** open the viewer as a tab and retire it on --ack ([#535](https://github.com/khivi/cockpit/issues/535)) ([03d389e](https://github.com/khivi/cockpit/commit/03d389e6821d9b95fdb36692c8a78ee0ea6ccc55))
* **diff:** review from inside the workspace, not the dashboard ([#486](https://github.com/khivi/cockpit/issues/486)) ([18df334](https://github.com/khivi/cockpit/commit/18df33405c56d55032d95faa5aaaa4ad9fd1020e))
* **diff:** ship cockpit diff as /cockpit-diff, replacing the skill ([#488](https://github.com/khivi/cockpit/issues/488)) ([7daafe0](https://github.com/khivi/cockpit/commit/7daafe04a546101aadb2afaffd8d70df17cd6ebc))
* **gh:** add self_approval_only so a reviewed PR shows approved only on my approval ([#768](https://github.com/khivi/cockpit/issues/768)) ([4aed346](https://github.com/khivi/cockpit/commit/4aed34628aa3203ed2e42204d68c1c393a8aa1da))
* **gh:** state the API host per call so enterprise repos render their PRs ([#553](https://github.com/khivi/cockpit/issues/553)) ([9b5319d](https://github.com/khivi/cockpit/commit/9b5319dac5af6d0a8c004cf2c0132ffb81b12942))
* give `cockpit broadcast` a single-worktree scope, and stop the suite reaching the live machine ([#478](https://github.com/khivi/cockpit/issues/478)) ([eff9db8](https://github.com/khivi/cockpit/commit/eff9db8545960d09f0664d0515969cb1d36aedd7))
* hand-off sessions report back, and no duplicate workspace on a held worktree ([#746](https://github.com/khivi/cockpit/issues/746)) ([ba645f7](https://github.com/khivi/cockpit/commit/ba645f76d74e2540dc47cbe8448fcb59fcf7bc93))
* **idle-gate:** refuse sends while a permission dialog is up ([#630](https://github.com/khivi/cockpit/issues/630)) ([38ce612](https://github.com/khivi/cockpit/commit/38ce612820b76a158c8122f48b15d70470cd0fa3))
* **idle-pill:** track dialog state from more Claude Code hooks ([#656](https://github.com/khivi/cockpit/issues/656)) ([3a06a0a](https://github.com/khivi/cockpit/commit/3a06a0aedac7125d5d545a5fb28a1cb3f1f800da))
* key the flat render cells by worktree, and expand {repo} in sidebar_tag ([#446](https://github.com/khivi/cockpit/issues/446)) ([816d22a](https://github.com/khivi/cockpit/commit/816d22aa497498eb2300a0a32821bbdd124b2d95))
* landing page at cockpit.khivi.com ([#755](https://github.com/khivi/cockpit/issues/755)) ([6331659](https://github.com/khivi/cockpit/commit/6331659b43ad5775c880fbecdae150e83f277162))
* name sidebar folds and stack headers by the repo's sidebar_tag ([#473](https://github.com/khivi/cockpit/issues/473)) ([4c405f3](https://github.com/khivi/cockpit/commit/4c405f318bcc481b3b3d724ccf65c584127ffbbd))
* name the owning repo in the TUI header and the cmux sidebar ([#444](https://github.com/khivi/cockpit/issues/444)) ([73203d9](https://github.com/khivi/cockpit/commit/73203d989e9e6a4eac29dd165ba396a8ff519fbd))
* **new:** bare --context picks the target repo ([#671](https://github.com/khivi/cockpit/issues/671)) ([bcbe5ad](https://github.com/khivi/cockpit/commit/bcbe5ad60c7fc335c507e915509d28e5fa98eb89))
* **nudge:** add cockpit nudge lock/unlock wrapping git worktree lock ([#709](https://github.com/khivi/cockpit/issues/709)) ([27f0000](https://github.com/khivi/cockpit/commit/27f0000524b621fb8a067a58c1308ef8f6a47ca9))
* **nudge:** add snooze/wake to the cockpit nudge CLI ([#462](https://github.com/khivi/cockpit/issues/462)) ([75d5cbb](https://github.com/khivi/cockpit/commit/75d5cbb1b9212507750aa2165085e2465225875f))
* **nudge:** wake a snoozed review when the author pushes ([#528](https://github.com/khivi/cockpit/issues/528)) ([c2156a0](https://github.com/khivi/cockpit/commit/c2156a02b03869e5de74d6bb38be66acb733540c))
* **ports:** show who holds the ports a repo declares ([#629](https://github.com/khivi/cockpit/issues/629)) ([562a8b5](https://github.com/khivi/cockpit/commit/562a8b58ea6a5f0d0cfb62d79536332a07853155))
* **preflight:** gate startup on the cmux verbs and capabilities cockpit needs ([#324](https://github.com/khivi/cockpit/issues/324)) ([4cfeb67](https://github.com/khivi/cockpit/commit/4cfeb6767e7a0fb6101ab939f411587224029435))
* **prompts:** leave the first-turn plan behind as an untracked plan.md ([#482](https://github.com/khivi/cockpit/issues/482)) ([32a486a](https://github.com/khivi/cockpit/commit/32a486ae49f11169a56cf52ad7df9044ac92f524))
* replace the Claude Code statusLine, hooks and commands with a cockpit mod ([#761](https://github.com/khivi/cockpit/issues/761)) ([76cb2ce](https://github.com/khivi/cockpit/commit/76cb2ce102561eb289e35f49bc026127f91b4792))
* resume conversations on respawn, show dev-server ports and 7-day usage ([#681](https://github.com/khivi/cockpit/issues/681)) ([358d118](https://github.com/khivi/cockpit/commit/358d1181f1b9c255e83d9d0aa0f94c008fc28e3f))
* seed review spawns from bundled prose, and drop the orphan nudge ([#490](https://github.com/khivi/cockpit/issues/490)) ([9e6d9db](https://github.com/khivi/cockpit/commit/9e6d9db7bd4f8305791395f806002883c21d5617))
* **setup:** ship /cockpit-broadcast as a bundled slash command ([#328](https://github.com/khivi/cockpit/issues/328)) ([a2ae576](https://github.com/khivi/cockpit/commit/a2ae57648bb6f2022bb8b23e9a21fa8723fb06d9))
* **setup:** turn off cmux's native sidebar PR row, restore it on teardown ([#575](https://github.com/khivi/cockpit/issues/575)) ([fd0f522](https://github.com/khivi/cockpit/commit/fd0f522459110770c15886c8efaa7636a1ba274d))
* show git worktree lock as a 🔒 pill and refuse to close a locked worktree ([#705](https://github.com/khivi/cockpit/issues/705)) ([e30c301](https://github.com/khivi/cockpit/commit/e30c3010e19729e60b19de1728c6d17dbb638708))
* show the review-thread ratio even when every thread is handled ([#450](https://github.com/khivi/cockpit/issues/450)) ([59bc7f8](https://github.com/khivi/cockpit/commit/59bc7f8f442621995401ce5b21a3f1f062cfddc2))
* **sidebar:** 💤 snoozed folds, grouped under their org's reviews ([#659](https://github.com/khivi/cockpit/issues/659)) ([6665e8b](https://github.com/khivi/cockpit/commit/6665e8bbcfd53afd8ed814984a9e175710cfa43d))
* **sidebar:** create the reviews and snoozed folds collapsed ([#347](https://github.com/khivi/cockpit/issues/347)) ([06d048d](https://github.com/khivi/cockpit/commit/06d048d6bf9d53c68975f9b2095405bd0b4ffa09))
* **sidebar:** fold snoozed PRs per repo instead of per org ([#644](https://github.com/khivi/cockpit/issues/644)) ([6bd371e](https://github.com/khivi/cockpit/commit/6bd371e76a8502cc129a38692386964db8d2b96f))
* **sidebar:** keep loose workspaces above folds and show slow-tick progress ([#663](https://github.com/khivi/cockpit/issues/663)) ([8173ffa](https://github.com/khivi/cockpit/commit/8173ffaea70b0af128823ef304e391c5d27635a0))
* **sidebar:** key the coworker-review fold by org and fold a lone review ([#310](https://github.com/khivi/cockpit/issues/310)) ([a72abdd](https://github.com/khivi/cockpit/commit/a72abddf8d924001dc70670d32d984f05eef0f60))
* **sidebar:** render the PR as a cockpit pill, not cmux's native row ([#394](https://github.com/khivi/cockpit/issues/394)) ([2543379](https://github.com/khivi/cockpit/commit/254337982ee34049fa4ac03261512a0c4e1f7ac1))
* **sidebar:** sink a snoozed stacked-PR chain to the bottom ([#337](https://github.com/khivi/cockpit/issues/337)) ([660f64c](https://github.com/khivi/cockpit/commit/660f64c0f32e37f2bf57ca670e85f8dd53c33218))
* **spawn:** add auto_prompt to start daemon-opened sessions unprompted ([#736](https://github.com/khivi/cockpit/issues/736)) ([94cd1e6](https://github.com/khivi/cockpit/commit/94cd1e69ac18a9063c9961ba100bc3fd2642d817))
* **spawn:** deliver seed bodies through a /cockpit-seed command token ([#566](https://github.com/khivi/cockpit/issues/566)) ([5c338c9](https://github.com/khivi/cockpit/commit/5c338c9052c7136281e180fbbffaa32ea2eeb36e))
* **spawn:** deny_tools config and keep review PRs' MCP servers off ([#620](https://github.com/khivi/cockpit/issues/620)) ([422504d](https://github.com/khivi/cockpit/commit/422504d697943800fbe510d959dcce27a1b3a4b8))
* **spawn:** fold --context-text into an optional-value --context ([#332](https://github.com/khivi/cockpit/issues/332)) ([7580ed4](https://github.com/khivi/cockpit/commit/7580ed4225009f3d6e161e7bf92cb41301ed2ced))
* **spawn:** make --context select what the new workspace needs ([#542](https://github.com/khivi/cockpit/issues/542)) ([5210677](https://github.com/khivi/cockpit/commit/52106771a309d32a7fb14b57098d12d6c543dee9))
* **spawn:** make auto_prompt false start every session blank ([#740](https://github.com/khivi/cockpit/issues/740)) ([4854332](https://github.com/khivi/cockpit/commit/48543328ef5c3993103d7f0d8c4f9f6bdac51330))
* **spawn:** match the session's /color to the repo's sidebar tint ([#727](https://github.com/khivi/cockpit/issues/727)) ([7e6b11c](https://github.com/khivi/cockpit/commit/7e6b11cf5ebf98f8e3a30d8690c8f2ee3718f772))
* **stacks:** head a stack with its tip, nest it one level ([#290](https://github.com/khivi/cockpit/issues/290)) ([1bb1921](https://github.com/khivi/cockpit/commit/1bb1921fd502f34f63117dbae7f0ba49d3bb7ee1))
* **statusline:** show running background agents, shells and monitors ([#726](https://github.com/khivi/cockpit/issues/726)) ([bebd6c2](https://github.com/khivi/cockpit/commit/bebd6c25081939f486c2af8efb0c976053b515d3))
* **statusline:** show the repo's sidebar tag as the repo segment icon ([#667](https://github.com/khivi/cockpit/issues/667)) ([b2dcdf4](https://github.com/khivi/cockpit/commit/b2dcdf42b430f5faf5a0f26351599ca849341d3a))
* **tickets:** inbox_states names the ticket inbox's own filter ([#503](https://github.com/khivi/cockpit/issues/503)) ([675b012](https://github.com/khivi/cockpit/commit/675b012c49417cb17e23c79caa64680c77950e1f))
* **tickets:** keep the inbox open when enter starts a ticket ([#533](https://github.com/khivi/cockpit/issues/533)) ([6530574](https://github.com/khivi/cockpit/commit/653057406a23fec252e6890de74c041cd644b64d))
* **tickets:** render a Trello card by its card number ([#458](https://github.com/khivi/cockpit/issues/458)) ([ef9829f](https://github.com/khivi/cockpit/commit/ef9829f9840c86b228f5f4cb333067b94caa74a8))
* **tickets:** resolve provider credentials per org, keep them out of spawned sessions ([#299](https://github.com/khivi/cockpit/issues/299)) ([a5c9ea0](https://github.com/khivi/cockpit/commit/a5c9ea0b28b2533ec28a0a825bff7b6f3a9387e5))
* **tickets:** route a ticket to exactly one repo, or refuse ([#518](https://github.com/khivi/cockpit/issues/518)) ([eb51b02](https://github.com/khivi/cockpit/commit/eb51b02c1b0a8f7abb60e34bfaffe9997d5f5a58))
* **tickets:** route a ticket to its repo by project/keys/board ([#304](https://github.com/khivi/cockpit/issues/304)) ([6ee4e98](https://github.com/khivi/cockpit/commit/6ee4e985c5eb9faf56a51919d85e27713f9c1e21))
* **tickets:** show where an inbox ticket will land, and ask when it's ambiguous ([#520](https://github.com/khivi/cockpit/issues/520)) ([ca39e03](https://github.com/khivi/cockpit/commit/ca39e0372c62b7e84ccfac4be2da312a4c9a8d36))
* **tickets:** tell a session which tracker and MCP server its repo files against ([#555](https://github.com/khivi/cockpit/issues/555)) ([335e47f](https://github.com/khivi/cockpit/commit/335e47fbf6b5a0f75e15a4543b44552123001d7b))
* **tui:** a ticket inbox for work with no worktree yet ([#499](https://github.com/khivi/cockpit/issues/499)) ([cae94d8](https://github.com/khivi/cockpit/commit/cae94d892efefd441f73461147ef96016c1d6937))
* **tui:** add `A` to ask a repo's snoozed fold ([#428](https://github.com/khivi/cockpit/issues/428)) ([084b8bf](https://github.com/khivi/cockpit/commit/084b8bf44cb312b7447a887ade538025cd68661c))
* **tui:** add a What's new menu entry and a once-per-upgrade toast ([#469](https://github.com/khivi/cockpit/issues/469)) ([66e3fb7](https://github.com/khivi/cockpit/commit/66e3fb75571bb483825cf3a07deb697a170fef77))
* **tui:** add b brief — what needs you and what changed since yesterday ([#632](https://github.com/khivi/cockpit/issues/632)) ([057d48b](https://github.com/khivi/cockpit/commit/057d48b97ec01b7f6e7632ce3de77b5d0a2a6b8b))
* **tui:** add FEATURES.md and make it reachable from the dashboard ([#382](https://github.com/khivi/cockpit/issues/382)) ([3364b11](https://github.com/khivi/cockpit/commit/3364b11191c4780be766296ccd245bf2617d8d00))
* **tui:** align row status glyphs and let a snooze supersede a mute ([#319](https://github.com/khivi/cockpit/issues/319)) ([883abc5](https://github.com/khivi/cockpit/commit/883abc5f1b8d4dff76e8dea23c632e967d5b508c))
* **tui:** ask a session or a whole repo with `a`, read PR diffs with `d` ([#378](https://github.com/khivi/cockpit/issues/378)) ([8988860](https://github.com/khivi/cockpit/commit/8988860bd170a7a3257a33f585eb8c019f56b914))
* **tui:** bind sync to s, drop it from the menu ([#410](https://github.com/khivi/cockpit/issues/410)) ([8ee6509](https://github.com/khivi/cockpit/commit/8ee65095427120a2c11a4ab1dab0f6ac92e4750a))
* **tui:** check an org's ticket setup from the inbox, and move it to T ([#557](https://github.com/khivi/cockpit/issues/557)) ([0a5cdeb](https://github.com/khivi/cockpit/commit/0a5cdeb704d4b70fe93866bcebe7e9d1598c3dfb))
* **tui:** close the worktree when the cmux sidebar X is clicked ([#360](https://github.com/khivi/cockpit/issues/360)) ([13f06f6](https://github.com/khivi/cockpit/commit/13f06f6c3b316a1fa6401b5b40716f642c6356d1))
* **tui:** collapse each repo's snoozed rows behind a z-toggled fold ([#380](https://github.com/khivi/cockpit/issues/380)) ([26440c5](https://github.com/khivi/cockpit/commit/26440c593e6a30d653e1c244e107913139ddf414))
* **tui:** Day shows others' activity and Trello card numbers ([#675](https://github.com/khivi/cockpit/issues/675)) ([01fff58](https://github.com/khivi/cockpit/commit/01fff58f6b2ab1adb7f24406f425b1f5e01b2308))
* **tui:** deliver the diff viewer's comments into the row's session ([#422](https://github.com/khivi/cockpit/issues/422)) ([56f2c37](https://github.com/khivi/cockpit/commit/56f2c37adba5cd7f528df565660dbaf84a187394))
* **tui:** explain the tick countdowns on hover ([#345](https://github.com/khivi/cockpit/issues/345)) ([3f8158e](https://github.com/khivi/cockpit/commit/3f8158e4d0bed2dc34983962347ef3cd414d06cb))
* **tui:** fold H into h — the hidden row expands, unhide is one key ([#279](https://github.com/khivi/cockpit/issues/279)) ([9e4a246](https://github.com/khivi/cockpit/commit/9e4a24658c0f0953e9e9c180721e97fefcdb7fdc))
* **tui:** fold, prune and link the Day view ([#673](https://github.com/khivi/cockpit/issues/673)) ([8258ba4](https://github.com/khivi/cockpit/commit/8258ba4f4a42c29b29fca0b82fe4994d5ccefd48))
* **tui:** fold, prune and link the Day view; drop removed orgs' inboxes ([8258ba4](https://github.com/khivi/cockpit/commit/8258ba4f4a42c29b29fca0b82fe4994d5ccefd48))
* **tui:** give the ticks glyphs and stop the menu reading as a hyperlink ([#474](https://github.com/khivi/cockpit/issues/474)) ([6a7b174](https://github.com/khivi/cockpit/commit/6a7b1744a4819e2303aa094aba4e35528c517585))
* **tui:** header menu replaces the footer's palette hint, keys explain on hover ([#399](https://github.com/khivi/cockpit/issues/399)) ([f3b69d9](https://github.com/khivi/cockpit/commit/f3b69d9345b337363c24d5627e83161190baaff8))
* **tui:** indent stacked PRs; keep the cmux group header its own row ([#285](https://github.com/khivi/cockpit/issues/285)) ([fdd260d](https://github.com/khivi/cockpit/commit/fdd260d60e2d3e850abfb2e2aa68028cd613fb36))
* **tui:** make the repo grouping read as a hierarchy ([#307](https://github.com/khivi/cockpit/issues/307)) ([c9ff131](https://github.com/khivi/cockpit/commit/c9ff131267fc13d3010f51377b44b2ed3662fcf2))
* **tui:** move sync and output to the command palette ([#396](https://github.com/khivi/cockpit/issues/396)) ([0609d27](https://github.com/khivi/cockpit/commit/0609d27852b424d71a43f8b417d6e046411269c1))
* **tui:** open PRs, CI, tickets and authors from the table with a click ([#438](https://github.com/khivi/cockpit/issues/438)) ([bd8e00b](https://github.com/khivi/cockpit/commit/bd8e00b37248ebcf0cea441a9526a3b85f54b0e1))
* **tui:** open the ask box on a lead-in when diff comments are pending ([#434](https://github.com/khivi/cockpit/issues/434)) ([8e04d3c](https://github.com/khivi/cockpit/commit/8e04d3c2c2981d155bb990c576ab17ce960735c4))
* **tui:** open the PR diff in the row's own workspace ([#398](https://github.com/khivi/cockpit/issues/398)) ([67f308b](https://github.com/khivi/cockpit/commit/67f308b062c61315de5dc326c4824b8ac5e79058))
* **tui:** queue an ask refused by a busy session until it is idle ([#570](https://github.com/khivi/cockpit/issues/570)) ([cb85495](https://github.com/khivi/cockpit/commit/cb854958fa7f2e1f1a75d06c889882a3e741ab7a))
* **tui:** reorder the top bar and link the running version ([#471](https://github.com/khivi/cockpit/issues/471)) ([00d9103](https://github.com/khivi/cockpit/commit/00d910378c7364fe37ea6dff6ff501cfda8ce8f0))
* **tui:** rework the brief into the Day view on d ([#669](https://github.com/khivi/cockpit/issues/669)) ([17efd00](https://github.com/khivi/cockpit/commit/17efd006710c8369bf6b8ea30ca63d08accd90e2))
* **tui:** show 👓 on coworker PR rows ([#713](https://github.com/khivi/cockpit/issues/713)) ([b9dd04f](https://github.com/khivi/cockpit/commit/b9dd04fcca3fc211e0d7060500f6def8073d4a96))
* **tui:** show 👓 on snoozed coworker PR rows ([#718](https://github.com/khivi/cockpit/issues/718)) ([81e59a0](https://github.com/khivi/cockpit/commit/81e59a0622dfe3c06fe9cc389396015150c34b9f))
* **tui:** show each session's latest answer in the wait column ([#679](https://github.com/khivi/cockpit/issues/679)) ([9d4088d](https://github.com/khivi/cockpit/commit/9d4088d800224daa438c721dc89b4a00495d2325))
* **tui:** show failed background spawns and why ([#624](https://github.com/khivi/cockpit/issues/624)) ([ca3bac8](https://github.com/khivi/cockpit/commit/ca3bac89dfc1e26a1c3e1abe6d1e2fb08a7ed6c6))
* **tui:** show per-worktree Claude Code spend ([#344](https://github.com/khivi/cockpit/issues/344)) ([07ca7b8](https://github.com/khivi/cockpit/commit/07ca7b8d01905a271b0c0ce7bf55cfc7fededd3d))
* **tui:** show the ticket check's progress, and let esc cancel it ([#559](https://github.com/khivi/cockpit/issues/559)) ([92459d3](https://github.com/khivi/cockpit/commit/92459d33e7de9b03e1870356a5b0f8e5afb33f9e))
* **tui:** sink parked repos in the new-workspace picker, un-park on spawn ([#358](https://github.com/khivi/cockpit/issues/358)) ([18cddfb](https://github.com/khivi/cockpit/commit/18cddfbd5893a86644b80721854c6389eea24ae3))
* **tui:** sink reviews and snoozed rows below the active queue ([#317](https://github.com/khivi/cockpit/issues/317)) ([bb7e64c](https://github.com/khivi/cockpit/commit/bb7e64c84698f97ea8cc250820981df5e0415b6c))
* **tui:** snooze a PR until someone comments or approves ([#312](https://github.com/khivi/cockpit/issues/312)) ([65fc93a](https://github.com/khivi/cockpit/commit/65fc93a05987178f9a4140aaf62dc984da002c49))
* **tui:** surface pending diff-viewer comments and auto-focus after sending them ([#480](https://github.com/khivi/cockpit/issues/480)) ([4b043c1](https://github.com/khivi/cockpit/commit/4b043c176254304c6b52e215410ac47121cae3f5))
* **tui:** ticket state column honours configured dev/merge-done states ([#707](https://github.com/khivi/cockpit/issues/707)) ([0ba3afd](https://github.com/khivi/cockpit/commit/0ba3afd807da84a30069100d19898c02d18e7e16))
* **tui:** wake the fast tick on cmux workspace events ([#325](https://github.com/khivi/cockpit/issues/325)) ([32205e7](https://github.com/khivi/cockpit/commit/32205e7b56eceba9c9cae0541ed2e2279623b8f0))


### Bug Fixes

* address Entire review findings on merged PRs ([#764](https://github.com/khivi/cockpit/issues/764)) ([16408f5](https://github.com/khivi/cockpit/commit/16408f54d1ed15e18c72f7044f14e3fda4fa9c86))
* **autoclose:** defer teardown while the session is mid-turn or awaiting permission ([#651](https://github.com/khivi/cockpit/issues/651)) ([ef523eb](https://github.com/khivi/cockpit/commit/ef523eb9d36cddc51884af6bee2f37699f456bc3))
* **autoclose:** fetch a merged PR head missing locally before the merge check ([#744](https://github.com/khivi/cockpit/issues/744)) ([d762a9c](https://github.com/khivi/cockpit/commit/d762a9c1c1f069bafe658aeab48f6b1ef80cd743))
* **autoclose:** reap merged worktrees that are behind the PR head ([#732](https://github.com/khivi/cockpit/issues/732)) ([0b324cd](https://github.com/khivi/cockpit/commit/0b324cd3d64b2257e2ee9d3221cf78806f23ff7f))
* **broadcast:** mark fan-out lines so receiving sessions do not relay them ([#723](https://github.com/khivi/cockpit/issues/723)) ([35ca555](https://github.com/khivi/cockpit/commit/35ca555632fffa58963184793468b6c6ab8cc072))
* **cache:** ignore a PR stamp the worktree has left ([#583](https://github.com/khivi/cockpit/issues/583)) ([37e5e1d](https://github.com/khivi/cockpit/commit/37e5e1d2e1bfaf698fb3432f00b2f86f95e40252))
* **cache:** key flat cells by a path hash, and spec cache.py ([#784](https://github.com/khivi/cockpit/issues/784)) ([215adb7](https://github.com/khivi/cockpit/commit/215adb791feca263cc250fd5150628f19269276e))
* **cache:** prune PR snapshots that left the live list with no worktree ([#633](https://github.com/khivi/cockpit/issues/633)) ([68e8fa5](https://github.com/khivi/cockpit/commit/68e8fa53f1849e90b8294208b40dd38aea06b6f0))
* **cache:** resolve the worktree root before a PR snapshot lookup ([#585](https://github.com/khivi/cockpit/issues/585)) ([19404d7](https://github.com/khivi/cockpit/commit/19404d7c5748439603cf98ac410b174c098b1cff))
* **cache:** seed transcript via the shared project slug ([#770](https://github.com/khivi/cockpit/issues/770)) ([bc935dd](https://github.com/khivi/cockpit/commit/bc935ddd6c9a71471379d1e80c4fdf48a5c217a5))
* **capabilities:** require only capability ids that gate a real feature ([#377](https://github.com/khivi/cockpit/issues/377)) ([fda1428](https://github.com/khivi/cockpit/commit/fda142842ec07869666695def3a7a3751f896934))
* **ci:** require tagged commit on main before release and publish ([#607](https://github.com/khivi/cockpit/issues/607)) ([c95a7ad](https://github.com/khivi/cockpit/commit/c95a7ad7fa1d670bd45c92c6b79d6da8ec9a5d35))
* **ci:** skip the release auto-merge when no release PR was opened ([#647](https://github.com/khivi/cockpit/issues/647)) ([570ef95](https://github.com/khivi/cockpit/commit/570ef95bc34da335778c627416e7b80d41b83a4c))
* **close:** stop counting the base branch's commits as local work ([#362](https://github.com/khivi/cockpit/issues/362)) ([7b85b63](https://github.com/khivi/cockpit/commit/7b85b639d31ca2a6c4b0195a6066ebe6efa3ffde))
* **cmux:** force-close a workspace cmux 0.65 refuses for a live process ([#586](https://github.com/khivi/cockpit/issues/586)) ([b72cff0](https://github.com/khivi/cockpit/commit/b72cff085ca31f64d8674f77a5f526d3f9541aaa))
* **cmux:** never close a fold member cmux picked as the group anchor ([#590](https://github.com/khivi/cockpit/issues/590)) ([c148f0c](https://github.com/khivi/cockpit/commit/c148f0c235cd2267acba3c645d6ff7c97531b8a5))
* **cmux:** park a lone coworker review at the bottom of the sidebar ([#286](https://github.com/khivi/cockpit/issues/286)) ([a9b0603](https://github.com/khivi/cockpit/commit/a9b060332112ab3493446380ac035e8e6008ee4d))
* **cmux:** press Enter again after /color so the slash menu cannot swallow the submit ([#741](https://github.com/khivi/cockpit/issues/741)) ([ad824cd](https://github.com/khivi/cockpit/commit/ad824cde7cf273c6324315b8fbc063f74dcd734b))
* **cmux:** wait for an async --force close before reporting failure ([#592](https://github.com/khivi/cockpit/issues/592)) ([3ce458d](https://github.com/khivi/cockpit/commit/3ce458d6c62b88ce836302ee030bda52dad60c87))
* **cmux:** write the idle pill again, and re-assert it on the fast tick ([#430](https://github.com/khivi/cockpit/issues/430)) ([62032d8](https://github.com/khivi/cockpit/commit/62032d8d5d5b42349bb86d52b8355d68cb4cdcf1))
* collapse send text to one line (`cmux.one_line`). `cmux send` ([8988860](https://github.com/khivi/cockpit/commit/8988860bd170a7a3257a33f585eb8c019f56b914))
* **commands:** narrow slash-command Bash grants and make them user-invoked ([#600](https://github.com/khivi/cockpit/issues/600)) ([4c0d554](https://github.com/khivi/cockpit/commit/4c0d554744762d6d4322470be1b8f9feb57ff1a3))
* **commands:** single-quote free text in slash-command templates ([#588](https://github.com/khivi/cockpit/issues/588)) ([f2d2a30](https://github.com/khivi/cockpit/commit/f2d2a30c5c5591f63b85b7c7cb363f61317adcc6))
* **config:** drop old-name config errors and fail on documented keys nothing reads ([#625](https://github.com/khivi/cockpit/issues/625)) ([701fd35](https://github.com/khivi/cockpit/commit/701fd35e9e6d15a7a3ffe3f851ee1fc85563adb3))
* **cycle:** back off a background spawn that keeps failing ([#623](https://github.com/khivi/cockpit/issues/623)) ([44673e1](https://github.com/khivi/cockpit/commit/44673e1396dfe3eca2b59a84a4cd6624bdfac0db))
* **cycle:** keep review folds when a cycle can't reach GitHub ([#349](https://github.com/khivi/cockpit/issues/349)) ([7eb6656](https://github.com/khivi/cockpit/commit/7eb665657c895b3b1e0c744da8b1c9874028552e))
* **cycle:** muted PR holds its worktree against autoclose ([#581](https://github.com/khivi/cockpit/issues/581)) ([3e3d33a](https://github.com/khivi/cockpit/commit/3e3d33a26584b12a0f041f484042506aa377b08a))
* **cycle:** never autoclose a worktree whose branch has an OPEN PR ([#294](https://github.com/khivi/cockpit/issues/294)) ([ce6429f](https://github.com/khivi/cockpit/commit/ce6429f17be84d78573a26f07d1fd473dd618f58))
* declare MIT license in package metadata ([#466](https://github.com/khivi/cockpit/issues/466)) ([db24567](https://github.com/khivi/cockpit/commit/db24567839fbedeab1ed6d8f8985730c2e32f68b))
* **deps:** cap textual below 9 ([#524](https://github.com/khivi/cockpit/issues/524)) ([2294d84](https://github.com/khivi/cockpit/commit/2294d8444d8251da284eb0fa29881aced7061ba4))
* **diff:** focus the diff pane cockpit opens ([#507](https://github.com/khivi/cockpit/issues/507)) ([67a075e](https://github.com/khivi/cockpit/commit/67a075e4d5ce69e0a590e9238102cfdfbe598c83))
* drain queued closes for owner/name repos and keep delete_branch ([#697](https://github.com/khivi/cockpit/issues/697)) ([fad401e](https://github.com/khivi/cockpit/commit/fad401e65b57783085f51c6cba2111d7ea209dc8))
* drop the Linear MCP pre-flight and heal a wiped pidfile dir ([#351](https://github.com/khivi/cockpit/issues/351)) ([201acdb](https://github.com/khivi/cockpit/commit/201acdb71af842586ede09768f0e7aa3b9f53b12))
* **gh:** collapse PRs sharing a head branch to one ([#408](https://github.com/khivi/cockpit/issues/408)) ([fd51647](https://github.com/khivi/cockpit/commit/fd516475f768d0d0b117e280c6b0eee33b9ead80))
* **gh:** ignore foreign fork PRs in the head-branch join ([#601](https://github.com/khivi/cockpit/issues/601)) ([1404cb9](https://github.com/khivi/cockpit/commit/1404cb903ed6971984c016391491864aedde51e8))
* **gh:** ignore workflow runs a later run superseded ([#665](https://github.com/khivi/cockpit/issues/665)) ([3e6c3a8](https://github.com/khivi/cockpit/commit/3e6c3a8e5748e574e23e37bdced9059d5e005b67))
* **gh:** stop the deep merged-branch fetch asking for a pre-epoch date ([#522](https://github.com/khivi/cockpit/issues/522)) ([87cc5bb](https://github.com/khivi/cockpit/commit/87cc5bb27a664849424e5c46ff3fa59d0b9cc16e))
* **gh:** surface review_prs fetch failures and close nightly coverage gaps ([#579](https://github.com/khivi/cockpit/issues/579)) ([67280ea](https://github.com/khivi/cockpit/commit/67280ea76067cff20e89f4a705d931f391767aeb))
* **git:** fail closed when dirty state is unknown before destructive ops ([#614](https://github.com/khivi/cockpit/issues/614)) ([6abdf8c](https://github.com/khivi/cockpit/commit/6abdf8cc916bef1becc2c6c1b4d865ab6a3020a1))
* **git:** stop PR fetch from overwriting a diverged local branch ([#606](https://github.com/khivi/cockpit/issues/606)) ([92d517c](https://github.com/khivi/cockpit/commit/92d517c9c9c50111686c1e147afaf47b87a1c7e5))
* **git:** time out hung network git calls ([#594](https://github.com/khivi/cockpit/issues/594)) ([4bbcb24](https://github.com/khivi/cockpit/commit/4bbcb246ad9a3cda7334453bc3a4affb2f160057))
* harden cockpit against untrusted PR, fork and same-name inputs ([#695](https://github.com/khivi/cockpit/issues/695)) ([931363e](https://github.com/khivi/cockpit/commit/931363e24259f3120bb83077430f281f1982552e))
* **hooks:** install only the two hooks with a reader ([#339](https://github.com/khivi/cockpit/issues/339)) ([77e4ddd](https://github.com/khivi/cockpit/commit/77e4ddd92fadee1b5eb09bab4f516b48fc5acf92))
* **idle:** withhold idle= while a background agent runs; widen pending-choice markers ([#568](https://github.com/khivi/cockpit/issues/568)) ([f2a1ef0](https://github.com/khivi/cockpit/commit/f2a1ef036e1bf1321104e8e582d97c84104fc2b9))
* **log:** log a repeated skip once until its reason changes ([#621](https://github.com/khivi/cockpit/issues/621)) ([42ba4ab](https://github.com/khivi/cockpit/commit/42ba4abdbaa9928cbccb3813810aba6030f748eb))
* never report a refused ff-only merge as an advance ([#515](https://github.com/khivi/cockpit/issues/515)) ([845dfec](https://github.com/khivi/cockpit/commit/845dfec05068db6395fa200baf787142518c41b8))
* **nudge:** key prefs per repo and resolve the snooze payload by nwo ([#323](https://github.com/khivi/cockpit/issues/323)) ([e4fa850](https://github.com/khivi/cockpit/commit/e4fa85047026de640dd4f88aa90fce0c7f8758d7))
* **nudge:** name the verb and tell 'no PR' from 'gh failed' when the PR can't be inferred ([#653](https://github.com/khivi/cockpit/issues/653)) ([fc4fd4a](https://github.com/khivi/cockpit/commit/fc4fd4a4d17ca2e58e6c1233fc604bf6e6bbede2))
* **nudge:** self-heal idle pill when cmux reports no claude_code state ([#460](https://github.com/khivi/cockpit/issues/460)) ([658fa0f](https://github.com/khivi/cockpit/commit/658fa0f15265b367b86a3a3e49d584992eb90e67))
* **nudge:** stop the idle self-heal writing a pill mid-turn ([#540](https://github.com/khivi/cockpit/issues/540)) ([ea0e6d6](https://github.com/khivi/cockpit/commit/ea0e6d68014a493351114f828ceb7fe57fb11702))
* **nudge:** warn when a CLI snooze lands below a stack's tip ([#530](https://github.com/khivi/cockpit/issues/530)) ([6ee1b1c](https://github.com/khivi/cockpit/commit/6ee1b1c8a66a83befbc9e9ddfdf50530353b5502))
* **pills:** show the approved pill when GitHub reports no review decision ([#492](https://github.com/khivi/cockpit/issues/492)) ([e9777b3](https://github.com/khivi/cockpit/commit/e9777b334027d47c3c338e77d747d955f1f593b7))
* **preflight:** warn on an unset credential for every ticket provider ([#388](https://github.com/khivi/cockpit/issues/388)) ([103e63c](https://github.com/khivi/cockpit/commit/103e63c5192f76e7afc60d867ac8430b087bcd4d))
* **prompts:** frame PR comment and CI text as data in the push-authorized prompt ([#599](https://github.com/khivi/cockpit/issues/599)) ([f164c93](https://github.com/khivi/cockpit/commit/f164c93315f6e48653adac9f93147db9865eaf24))
* **release:** match release-please's tag format to tag.yml's ([#302](https://github.com/khivi/cockpit/issues/302)) ([0d1649c](https://github.com/khivi/cockpit/commit/0d1649ccf46efc0e7183054818d6e4f1ccf3ecc0))
* rename nudge forget to clear, and stop mute holding merged worktrees ([#751](https://github.com/khivi/cockpit/issues/751)) ([bad2c2f](https://github.com/khivi/cockpit/commit/bad2c2f2e89f3890c42ac2b23a4554dd06df5d1d))
* repaint nudge mute/unmute at once and drop the PR argument ([#734](https://github.com/khivi/cockpit/issues/734)) ([7054a9e](https://github.com/khivi/cockpit/commit/7054a9ee6853db54e118fc99ec32d8754f95be47))
* **setup:** pin brew installs to the unversioned opt/ interpreter ([#649](https://github.com/khivi/cockpit/issues/649)) ([b54f681](https://github.com/khivi/cockpit/commit/b54f6810f81da85f17570bea887131d17d05ccb0))
* **sidebar:** drop the tag separator after an emoji tag ([#464](https://github.com/khivi/cockpit/issues/464)) ([4e86098](https://github.com/khivi/cockpit/commit/4e86098ec77c27a0846b342751c7423f261bf2d2))
* **sidebar:** fold a snoozed stack into the snoozed pile ([#420](https://github.com/khivi/cockpit/issues/420)) ([231268d](https://github.com/khivi/cockpit/commit/231268de608bf54d6653cd687c411177959a1b07))
* **sidebar:** give fold anchors a live shell so cmux stops reaping them ([#401](https://github.com/khivi/cockpit/issues/401)) ([d429269](https://github.com/khivi/cockpit/commit/d42926983c36a53595fbaa7c2df16b86834d36a4))
* **sidebar:** keep folds through a restart and re-title stale anchors ([#661](https://github.com/khivi/cockpit/issues/661)) ([4429872](https://github.com/khivi/cockpit/commit/4429872264d2e63bf610d8bec72113b5740f3ea0))
* **sidebar:** restore a lost trailing fold on the fast tick ([#426](https://github.com/khivi/cockpit/issues/426)) ([3bd33aa](https://github.com/khivi/cockpit/commit/3bd33aa459b55ae1cc156f02d302c621ffd3abac))
* **sidebar:** sink a snoozed stack below the trailing folds ([#418](https://github.com/khivi/cockpit/issues/418)) ([11fa1dd](https://github.com/khivi/cockpit/commit/11fa1dda71ffd54a4a53b8ab02ddcc7225714866))
* snooze snapshots live PR state so a just-posted review cannot wake it ([#750](https://github.com/khivi/cockpit/issues/750)) ([e462c02](https://github.com/khivi/cockpit/commit/e462c0270bf769e67fe7c62753efa22e78080472))
* **spawn:** accept GitHub Enterprise URLs and show TUI spawn failures ([#720](https://github.com/khivi/cockpit/issues/720)) ([879c78c](https://github.com/khivi/cockpit/commit/879c78cd864508dfe5c2ca74db82ffb5373df109))
* **spawn:** classify Linear and Jira issue URLs as ticket sources ([#341](https://github.com/khivi/cockpit/issues/341)) ([1de2a1d](https://github.com/khivi/cockpit/commit/1de2a1dc5c66b6174391052a7dfa0f726350157c))
* **spawn:** don't adopt a worktree cockpit new is still setting up ([#364](https://github.com/khivi/cockpit/issues/364)) ([0a68edf](https://github.com/khivi/cockpit/commit/0a68edfc58205a6f1c6d96968a72b5b6888cbc59))
* **spawn:** gate the ticket prompt on the repo provider, drop superseded ticket keys ([#356](https://github.com/khivi/cockpit/issues/356)) ([67611fe](https://github.com/khivi/cockpit/commit/67611fe52884c2cc962ed9d43f968f9532453c14))
* **spawn:** git-ignore the seeded plan.md so it never blocks a close ([#643](https://github.com/khivi/cockpit/issues/643)) ([8cd29d8](https://github.com/khivi/cockpit/commit/8cd29d8ab1eaa79fb6423f281cafe84dbbaa897b))
* **spawn:** keep a PR tree's project settings and MCP out of review sessions ([#603](https://github.com/khivi/cockpit/issues/603)) ([7d977f7](https://github.com/khivi/cockpit/commit/7d977f7d3137913efbe31b963cd4a27f84640179))
* **spawn:** launch cockpit new through the upgrade-stable interpreter ([#703](https://github.com/khivi/cockpit/issues/703)) ([df35eeb](https://github.com/khivi/cockpit/commit/df35eeb884921d2c1c5f001b7af35969a10e6ccc))
* **spawn:** launch every claude session under env -u for ticket credentials ([#604](https://github.com/khivi/cockpit/issues/604)) ([1562991](https://github.com/khivi/cockpit/commit/156299120ccc023e71f4eacc9379f9f10e04f03b))
* **spawn:** load only user settings on someone else's PR head ([#636](https://github.com/khivi/cockpit/issues/636)) ([2262086](https://github.com/khivi/cockpit/commit/2262086aadfe79fb71ff81be0f3e23c0658edf36))
* **spawn:** report a failed prompt delivery on attach ([#730](https://github.com/khivi/cockpit/issues/730)) ([04fc61f](https://github.com/khivi/cockpit/commit/04fc61fdbf2f174938a793bfd9be61f48e8985c2))
* **spawn:** report a seed body the session received garbled ([#546](https://github.com/khivi/cockpit/issues/546)) ([5e7adca](https://github.com/khivi/cockpit/commit/5e7adcabf00f5bb5eb03125ae3a86cfe743f6cfa))
* **stacks:** stop duplicating and mis-anchoring the cmux stack group ([#297](https://github.com/khivi/cockpit/issues/297)) ([de8ab76](https://github.com/khivi/cockpit/commit/de8ab7606035ae8e6579a00735d1093b23080640))
* **statusline:** pin STARSHIP_CONFIG so a shell's value can't hijack the footer ([#537](https://github.com/khivi/cockpit/issues/537)) ([90cd68f](https://github.com/khivi/cockpit/commit/90cd68facd86c43316ecaefc357c5725be474083))
* **statusline:** raise starship command_timeout so pills stop vanishing ([#355](https://github.com/khivi/cockpit/issues/355)) ([7315c3c](https://github.com/khivi/cockpit/commit/7315c3c66fee331d61ca0eb6d37f4cb4607b3f28))
* **statusline:** restore the two-line footer on macOS ([#544](https://github.com/khivi/cockpit/issues/544)) ([a6675cb](https://github.com/khivi/cockpit/commit/a6675cb2a8af1a8e403ef05426499c75952224e7))
* **teardown:** re-check the dirty tree before a forced worktree removal ([#608](https://github.com/khivi/cockpit/issues/608)) ([4ceb741](https://github.com/khivi/cockpit/commit/4ceb741554d1d6efd9fc3e4fadbc0dcf66744ddf))
* **test:** wait for every idle-pill hook call before asserting ([#635](https://github.com/khivi/cockpit/issues/635)) ([99dd34b](https://github.com/khivi/cockpit/commit/99dd34bb9631b89ac2c91d9d3ccb54ffcae461ab))
* the close drain honours branch ownership and reports its verdict ([#699](https://github.com/khivi/cockpit/issues/699)) ([13a5ea2](https://github.com/khivi/cockpit/commit/13a5ea29eaff3c815b0b2041875ad3f7baed43bf))
* **tickets:** open only http(s) ticket URLs ([#602](https://github.com/khivi/cockpit/issues/602)) ([0446c1b](https://github.com/khivi/cockpit/commit/0446c1b67318b5582dfb1863fcf89011af004bba))
* **tickets:** show the tickets that are actually work to start ([#501](https://github.com/khivi/cockpit/issues/501)) ([5e0c74c](https://github.com/khivi/cockpit/commit/5e0c74c8acb7a75cdc234c6b4db7cd38a454a299))
* **tickets:** treat an empty resolved credential as no credential ([#609](https://github.com/khivi/cockpit/issues/609)) ([9ebc524](https://github.com/khivi/cockpit/commit/9ebc524a302a4f9b21cd21b36557b0d79f67cba9))
* **tui:** brighten the snoozed-row icon tint ([#315](https://github.com/khivi/cockpit/issues/315)) ([6e7d77a](https://github.com/khivi/cockpit/commit/6e7d77a3966116d8faa5dd1b1a810c71e255937a))
* **tui:** drop the first-run welcome toast ([#436](https://github.com/khivi/cockpit/issues/436)) ([96304da](https://github.com/khivi/cockpit/commit/96304da3a1e45aa46bdc0bcef799c17afd3909df))
* **tui:** dry-gate Enter, sanitize ticket tooltip, atomic state writes ([#777](https://github.com/khivi/cockpit/issues/777)) ([05286d9](https://github.com/khivi/cockpit/commit/05286d9229e8bd43a23794e1e67a6b2a7a090475))
* **tui:** expand the hidden row on a single click and on Enter ([#280](https://github.com/khivi/cockpit/issues/280)) ([9ae6714](https://github.com/khivi/cockpit/commit/9ae671425fb18cb558e4348150e6874aedf9bf88))
* **tui:** kick full-cycle on snooze so the sidebar fold lands on the keypress ([#369](https://github.com/khivi/cockpit/issues/369)) ([1918285](https://github.com/khivi/cockpit/commit/19182857c331cac448f61a51eac154857d67d865))
* **tui:** let `f` focus a workspace on limux ([#766](https://github.com/khivi/cockpit/issues/766)) ([2154544](https://github.com/khivi/cockpit/commit/2154544ee6264d7a93bb08a8c892b7db437adcda))
* **tui:** let table columns shrink when their wide values go away ([#701](https://github.com/khivi/cockpit/issues/701)) ([d405779](https://github.com/khivi/cockpit/commit/d405779eb47077305a4998bb39bcde167132971c))
* **tui:** name the gate's reason when ask refuses a row ([#412](https://github.com/khivi/cockpit/issues/412)) ([91d8fa1](https://github.com/khivi/cockpit/commit/91d8fa100b75e3c9cf63b47997d9536505a17ad4))
* **tui:** render hover tooltips as literal text ([#605](https://github.com/khivi/cockpit/issues/605)) ([3a55573](https://github.com/khivi/cockpit/commit/3a55573c1f4459ac80847e9db52a1a78fcce62fa))
* **tui:** repaint mute/snooze on the keypress instead of at cycle end ([#371](https://github.com/khivi/cockpit/issues/371)) ([690aa29](https://github.com/khivi/cockpit/commit/690aa29b2a3601c535868a855d0c5b6ac34ebc38))
* **tui:** show palette entries on an empty ^P and name the parked-repos count ([#389](https://github.com/khivi/cockpit/issues/389)) ([92d8169](https://github.com/khivi/cockpit/commit/92d81690f229c1afdde9182a4955602eb021c26d))
* **tui:** show the h/Hide hint only on repo rows ([#334](https://github.com/khivi/cockpit/issues/334)) ([f7a49d9](https://github.com/khivi/cockpit/commit/f7a49d9f8a734b1731e9352a5aded75b218882a9))
* **tui:** size the ticket inbox's columns explicitly ([#505](https://github.com/khivi/cockpit/issues/505)) ([70c6553](https://github.com/khivi/cockpit/commit/70c65535fcfbba15df075c8d84d97df4f7b3a2f9))
* **tui:** snooze a stacked PR chain as one unit ([#526](https://github.com/khivi/cockpit/issues/526)) ([33a8a46](https://github.com/khivi/cockpit/commit/33a8a46d7c92bd5dce244eadb549037740374488))
* **tui:** strip inherited CMUX_SURFACE_ID from the diff subprocess ([#405](https://github.com/khivi/cockpit/issues/405)) ([6307263](https://github.com/khivi/cockpit/commit/6307263a161b0d2b263983c628a4fde5e64cd41e))
* **tui:** survive the shutdown window instead of crashing on quit ([#476](https://github.com/khivi/cockpit/issues/476)) ([0ded603](https://github.com/khivi/cockpit/commit/0ded603273d01eacb34595ada209d796a39f2386))


### Performance Improvements

* **daemon:** fan out the fast tick's per-worktree cell writes ([#424](https://github.com/khivi/cockpit/issues/424)) ([5259ffa](https://github.com/khivi/cockpit/commit/5259ffa8d8517d60add7e27673eec590731b0a7a))
* **tui:** read PR payloads once per repo per refresh ([#778](https://github.com/khivi/cockpit/issues/778)) ([a347e0d](https://github.com/khivi/cockpit/commit/a347e0d49e4a78880e7e50ca9341b0940cee25dc))


### Documentation

* **agents:** move subsystem rules into path-scoped .claude/rules and compress ([#712](https://github.com/khivi/cockpit/issues/712)) ([58d5ca2](https://github.com/khivi/cockpit/commit/58d5ca2a691033e031b385a58fb9e37635dc75b1))
* **agents:** plans name the spec bullets they add or bump before code ([#683](https://github.com/khivi/cockpit/issues/683)) ([ad481e4](https://github.com/khivi/cockpit/commit/ad481e444a34148b685bac23640d9e282a37d4e7))
* **cmux-surface-audit:** probe the RPC surface and re-bucket feed ([#509](https://github.com/khivi/cockpit/issues/509)) ([a52ac9a](https://github.com/khivi/cockpit/commit/a52ac9a8a7444d3e5cfc6e98a83c5349338a9b94))
* **cockpit-new:** carry open questions, flag unverified claims, never carry secrets in --context ([#654](https://github.com/khivi/cockpit/issues/654)) ([70b39f6](https://github.com/khivi/cockpit/commit/70b39f6b35cb12eadd43d71f9589342b0c36cb7d))
* **config:** note the env -u prefix on every claude launch in credential_env_names ([#611](https://github.com/khivi/cockpit/issues/611)) ([ef8ab95](https://github.com/khivi/cockpit/commit/ef8ab95d34f9fdab382ff421dfde1bdd38da235e))
* correct the count of installed slash commands ([#375](https://github.com/khivi/cockpit/issues/375)) ([5f80c9e](https://github.com/khivi/cockpit/commit/5f80c9e4f51a7a0b6eacc7c6ac70d08fe1f9aee9))
* document .claude/skills/ as repo-local, never an install target ([#513](https://github.com/khivi/cockpit/issues/513)) ([821e5d5](https://github.com/khivi/cockpit/commit/821e5d56448633520806a883cdd7909b7c1893ee))
* drop the 5-12 line cap from the cockpit-new hand-over rule ([9898ee5](https://github.com/khivi/cockpit/commit/9898ee5287316d44c3ab1c8b61e959953886da0b))
* drop the 5–12 line cap from the cockpit-new hand-over rule ([#759](https://github.com/khivi/cockpit/issues/759)) ([9898ee5](https://github.com/khivi/cockpit/commit/9898ee5287316d44c3ab1c8b61e959953886da0b))
* **features:** add a What it costs section ([#407](https://github.com/khivi/cockpit/issues/407)) ([e798fed](https://github.com/khivi/cockpit/commit/e798feda87dd813542cc8045cc8255aac000ae14))
* **features:** name the ticket cache as the exception to nothing-is-stored ([#414](https://github.com/khivi/cockpit/issues/414)) ([60b33f3](https://github.com/khivi/cockpit/commit/60b33f3b0e88f22a5dd7b026dafc867274356416))
* **features:** name the ticket cache TTL where tickets are described ([#416](https://github.com/khivi/cockpit/issues/416)) ([e586e1a](https://github.com/khivi/cockpit/commit/e586e1ad9e09cddc823e40e14380829bc6e16d97))
* fix stale comment references and pin them with a test ([#387](https://github.com/khivi/cockpit/issues/387)) ([a240abb](https://github.com/khivi/cockpit/commit/a240abbd9052409d235a82239efd2639364e5407))
* point the use_cship off-switch at `cockpit setup --reset` ([#494](https://github.com/khivi/cockpit/issues/494)) ([5d9fc88](https://github.com/khivi/cockpit/commit/5d9fc88d85652f8432ae5ed2c7ece31e05fe433a))
* prune AGENTS.md to rule + symbol + directives ([#440](https://github.com/khivi/cockpit/issues/440)) ([3268d0d](https://github.com/khivi/cockpit/commit/3268d0df4ebaaf8d5bf820ce8769fd37b1684aa8))
* PyPI trusted-publishing setup + recovery steps ([#271](https://github.com/khivi/cockpit/issues/271)) ([92244e1](https://github.com/khivi/cockpit/commit/92244e1aa4c937c2e4d8a81d783fbe2e77eb8f75))
* record ACP-driven agents as closed unbuilt ([#762](https://github.com/khivi/cockpit/issues/762)) ([c67da4d](https://github.com/khivi/cockpit/commit/c67da4d74ee17a837460874d1bbe7bc57c7aa30c))
* record the nudge-gate skip reasons in the state-machine diagram ([#385](https://github.com/khivi/cockpit/issues/385)) ([14c5633](https://github.com/khivi/cockpit/commit/14c5633efb5978aca35cc08d90207c6e6948bd69))
* reframe cockpit as the human's join, not an agent orchestrator ([#373](https://github.com/khivi/cockpit/issues/373)) ([8676018](https://github.com/khivi/cockpit/commit/8676018e55f171ace05f9272c400d21e4b6e3563))
* **release:** record why bump-tap has no deployment environment ([#615](https://github.com/khivi/cockpit/issues/615)) ([641954f](https://github.com/khivi/cockpit/commit/641954ffa813eb9a46748644e4e1b9e2782a8766))
* rewrite AGENTS.md for density and one idea per sentence ([#577](https://github.com/khivi/cockpit/issues/577)) ([61a8213](https://github.com/khivi/cockpit/commit/61a8213330241350e3c6fd7ca6e6462c48cffc49))
* rewrite FEATURES.md as a user guide and resync state-machine.md ([#572](https://github.com/khivi/cockpit/issues/572)) ([2dfae37](https://github.com/khivi/cockpit/commit/2dfae375c45bc94df51b9ddef19ab5512b362c05))
* **specs:** lead structurally-asserted bullets with the behaviour they promise ([#548](https://github.com/khivi/cockpit/issues/548)) ([d76bf5e](https://github.com/khivi/cockpit/commit/d76bf5e9f8f0363ba2f41bc264929b7b79e04550))
* **specs:** write spec bullets in an ASD-STE100 subset, and gate it ([#564](https://github.com/khivi/cockpit/issues/564)) ([ad168c1](https://github.com/khivi/cockpit/commit/ad168c1dfdbadfa65086d5a0ef4bd6a6bba973eb))
* surface deny_tools in README and add a mitigation for weakened tests ([#631](https://github.com/khivi/cockpit/issues/631)) ([60601d7](https://github.com/khivi/cockpit/commit/60601d7de10b95bebf31050ea6fafa75e4f12745))
* the cockpit.khivi.com DNS record is DNS-only, not proxied ([#757](https://github.com/khivi/cockpit/issues/757)) ([899bb46](https://github.com/khivi/cockpit/commit/899bb466a6be399294e6ac8f4bdc88bbe1a3dce1))
* **todo:** defer the "main went red after your merge" Day entry ([#716](https://github.com/khivi/cockpit/issues/716)) ([36f24b1](https://github.com/khivi/cockpit/commit/36f24b1470dbff19c7428867941173872cd2c5cb))
* **todo:** evaluate tuicr as a better diff viewer ([#622](https://github.com/khivi/cockpit/issues/622)) ([7508515](https://github.com/khivi/cockpit/commit/7508515eba79e337d60394fa629082228d1194dc))
* **todo:** lmux as a backend ([#687](https://github.com/khivi/cockpit/issues/687)) ([a409b86](https://github.com/khivi/cockpit/commit/a409b86de7288446f6806165a079638d2570a154))
* **todo:** queue the two cockpit-app port candidates ([#342](https://github.com/khivi/cockpit/issues/342)) ([15292bb](https://github.com/khivi/cockpit/commit/15292bb596423c815a062027d5035c50d3a363c3))
* **todo:** zellij as a third workspace backend ([#685](https://github.com/khivi/cockpit/issues/685)) ([a11929a](https://github.com/khivi/cockpit/commit/a11929a2a463e620ee89e1526fdcc42927e8b813))
* trim README Use section to cockpit watch ([#574](https://github.com/khivi/cockpit/issues/574)) ([043c437](https://github.com/khivi/cockpit/commit/043c437df94f77f0e7067c802bc47b9686630ee5))

## [7.1.3](https://github.com/khivi/cockpit/compare/v7.1.2...v7.1.3) (2026-12-31)


### Bug Fixes

* **cache:** key flat cells by a path hash, and spec cache.py ([#784](https://github.com/khivi/cockpit/issues/784)) ([215adb7](https://github.com/khivi/cockpit/commit/215adb791feca263cc250fd5150628f19269276e))

## [7.1.2](https://github.com/khivi/cockpit/compare/v7.1.1...v7.1.2) (2026-12-31)


### Bug Fixes

* **tui:** dry-gate Enter, sanitize ticket tooltip, atomic state writes ([#777](https://github.com/khivi/cockpit/issues/777)) ([05286d9](https://github.com/khivi/cockpit/commit/05286d9229e8bd43a23794e1e67a6b2a7a090475))

## [7.1.1](https://github.com/khivi/cockpit/compare/v7.1.0...v7.1.1) (2026-12-31)


### Performance Improvements

* **tui:** read PR payloads once per repo per refresh ([#778](https://github.com/khivi/cockpit/issues/778)) ([a347e0d](https://github.com/khivi/cockpit/commit/a347e0d49e4a78880e7e50ca9341b0940cee25dc))

## [7.1.0](https://github.com/khivi/cockpit/compare/v7.0.0...v7.1.0) (2026-12-30)


### Features

* **colors:** theme-safe /color hues, and tint the footer's repo name ([#774](https://github.com/khivi/cockpit/issues/774)) ([a6ead74](https://github.com/khivi/cockpit/commit/a6ead74cd191d4ca6b51c17e05300beba2e35793))

## [7.0.0](https://github.com/khivi/cockpit/compare/v6.3.1...v7.0.0) (2026-12-30)


### ⚠ BREAKING CHANGES

* the statusLine, hooks and commands that `cockpit setup` wrote to ~/.claude are removed and replaced by the mod. Re-run `cockpit setup`.

### Features

* replace the Claude Code statusLine, hooks and commands with a cockpit mod ([#761](https://github.com/khivi/cockpit/issues/761)) ([76cb2ce](https://github.com/khivi/cockpit/commit/76cb2ce102561eb289e35f49bc026127f91b4792))

## [6.3.1](https://github.com/khivi/cockpit/compare/v6.3.0...v6.3.1) (2026-12-29)


### Bug Fixes

* **cache:** seed transcript via the shared project slug ([#770](https://github.com/khivi/cockpit/issues/770)) ([bc935dd](https://github.com/khivi/cockpit/commit/bc935ddd6c9a71471379d1e80c4fdf48a5c217a5))

## [6.3.0](https://github.com/khivi/cockpit/compare/v6.2.5...v6.3.0) (2026-12-29)


### Features

* **gh:** add self_approval_only so a reviewed PR shows approved only on my approval ([#768](https://github.com/khivi/cockpit/issues/768)) ([4aed346](https://github.com/khivi/cockpit/commit/4aed34628aa3203ed2e42204d68c1c393a8aa1da))

## [6.2.5](https://github.com/khivi/cockpit/compare/v6.2.4...v6.2.5) (2026-12-29)


### Bug Fixes

* **tui:** let `f` focus a workspace on limux ([#766](https://github.com/khivi/cockpit/issues/766)) ([2154544](https://github.com/khivi/cockpit/commit/2154544ee6264d7a93bb08a8c892b7db437adcda))

## [6.2.4](https://github.com/khivi/cockpit/compare/v6.2.3...v6.2.4) (2026-12-28)


### Bug Fixes

* address Entire review findings on merged PRs ([#764](https://github.com/khivi/cockpit/issues/764)) ([16408f5](https://github.com/khivi/cockpit/commit/16408f54d1ed15e18c72f7044f14e3fda4fa9c86))

## [6.2.3](https://github.com/khivi/cockpit/compare/v6.2.2...v6.2.3) (2026-12-28)


### Documentation

* record ACP-driven agents as closed unbuilt ([#762](https://github.com/khivi/cockpit/issues/762)) ([c67da4d](https://github.com/khivi/cockpit/commit/c67da4d74ee17a837460874d1bbe7bc57c7aa30c))

## [6.2.2](https://github.com/khivi/cockpit/compare/v6.2.1...v6.2.2) (2026-12-28)


### Documentation

* drop the 5-12 line cap from the cockpit-new hand-over rule ([9898ee5](https://github.com/khivi/cockpit/commit/9898ee5287316d44c3ab1c8b61e959953886da0b))
* drop the 5–12 line cap from the cockpit-new hand-over rule ([#759](https://github.com/khivi/cockpit/issues/759)) ([9898ee5](https://github.com/khivi/cockpit/commit/9898ee5287316d44c3ab1c8b61e959953886da0b))

## [6.2.1](https://github.com/khivi/cockpit/compare/v6.2.0...v6.2.1) (2026-12-28)


### Documentation

* the cockpit.khivi.com DNS record is DNS-only, not proxied ([#757](https://github.com/khivi/cockpit/issues/757)) ([899bb46](https://github.com/khivi/cockpit/commit/899bb466a6be399294e6ac8f4bdc88bbe1a3dce1))

## [6.2.0](https://github.com/khivi/cockpit/compare/v6.1.0...v6.2.0) (2026-12-28)


### Features

* landing page at cockpit.khivi.com ([#755](https://github.com/khivi/cockpit/issues/755)) ([6331659](https://github.com/khivi/cockpit/commit/6331659b43ad5775c880fbecdae150e83f277162))

## [6.1.0](https://github.com/khivi/cockpit/compare/v6.0.0...v6.1.0) (2026-12-28)


### Features

* cockpit watch --setup runs setup before the daemon ([#753](https://github.com/khivi/cockpit/issues/753)) ([6b4ff7e](https://github.com/khivi/cockpit/commit/6b4ff7e1657572e60d6f0f018f7b4fb611480efa))

## [6.0.0](https://github.com/khivi/cockpit/compare/v5.3.0...v6.0.0) (2026-12-28)


### ⚠ BREAKING CHANGES

* `cockpit nudge forget` is now `cockpit nudge clear`. A muted PR's merged worktree now autocloses; `cockpit nudge lock` is the only hold.

### Bug Fixes

* rename nudge forget to clear, and stop mute holding merged worktrees ([#751](https://github.com/khivi/cockpit/issues/751)) ([bad2c2f](https://github.com/khivi/cockpit/commit/bad2c2f2e89f3890c42ac2b23a4554dd06df5d1d))
* snooze snapshots live PR state so a just-posted review cannot wake it ([#750](https://github.com/khivi/cockpit/issues/750)) ([e462c02](https://github.com/khivi/cockpit/commit/e462c0270bf769e67fe7c62753efa22e78080472))

## [5.3.0](https://github.com/khivi/cockpit/compare/v5.2.1...v5.3.0) (2026-12-23)


### Features

* hand-off sessions report back, and no duplicate workspace on a held worktree ([#746](https://github.com/khivi/cockpit/issues/746)) ([ba645f7](https://github.com/khivi/cockpit/commit/ba645f76d74e2540dc47cbe8448fcb59fcf7bc93))

## [5.2.1](https://github.com/khivi/cockpit/compare/v5.2.0...v5.2.1) (2026-12-23)


### Bug Fixes

* **autoclose:** fetch a merged PR head missing locally before the merge check ([#744](https://github.com/khivi/cockpit/issues/744)) ([d762a9c](https://github.com/khivi/cockpit/commit/d762a9c1c1f069bafe658aeab48f6b1ef80cd743))

## [5.2.0](https://github.com/khivi/cockpit/compare/v5.1.1...v5.2.0) (2026-12-23)


### Features

* **spawn:** make auto_prompt false start every session blank ([#740](https://github.com/khivi/cockpit/issues/740)) ([4854332](https://github.com/khivi/cockpit/commit/48543328ef5c3993103d7f0d8c4f9f6bdac51330))

## [5.1.1](https://github.com/khivi/cockpit/compare/v5.1.0...v5.1.1) (2026-12-23)


### Bug Fixes

* **cmux:** press Enter again after /color so the slash menu cannot swallow the submit ([#741](https://github.com/khivi/cockpit/issues/741)) ([ad824cd](https://github.com/khivi/cockpit/commit/ad824cde7cf273c6324315b8fbc063f74dcd734b))

## [5.1.0](https://github.com/khivi/cockpit/compare/v5.0.0...v5.1.0) (2026-12-22)


### Features

* **spawn:** add auto_prompt to start daemon-opened sessions unprompted ([#736](https://github.com/khivi/cockpit/issues/736)) ([94cd1e6](https://github.com/khivi/cockpit/commit/94cd1e69ac18a9063c9961ba100bc3fd2642d817))

## [5.0.0](https://github.com/khivi/cockpit/compare/v4.20.2...v5.0.0) (2026-12-21)


### ⚠ BREAKING CHANGES

* repaint nudge mute/unmute at once and drop the PR argument ([#734](https://github.com/khivi/cockpit/issues/734))

### Bug Fixes

* repaint nudge mute/unmute at once and drop the PR argument ([#734](https://github.com/khivi/cockpit/issues/734)) ([7054a9e](https://github.com/khivi/cockpit/commit/7054a9ee6853db54e118fc99ec32d8754f95be47))

## [4.20.2](https://github.com/khivi/cockpit/compare/v4.20.1...v4.20.2) (2026-12-21)


### Bug Fixes

* **autoclose:** reap merged worktrees that are behind the PR head ([#732](https://github.com/khivi/cockpit/issues/732)) ([0b324cd](https://github.com/khivi/cockpit/commit/0b324cd3d64b2257e2ee9d3221cf78806f23ff7f))

## [4.20.1](https://github.com/khivi/cockpit/compare/v4.20.0...v4.20.1) (2026-12-21)


### Bug Fixes

* **spawn:** report a failed prompt delivery on attach ([#730](https://github.com/khivi/cockpit/issues/730)) ([04fc61f](https://github.com/khivi/cockpit/commit/04fc61fdbf2f174938a793bfd9be61f48e8985c2))

## [4.20.0](https://github.com/khivi/cockpit/compare/v4.19.0...v4.20.0) (2026-12-20)


### Features

* **statusline:** show running background agents, shells and monitors ([#726](https://github.com/khivi/cockpit/issues/726)) ([bebd6c2](https://github.com/khivi/cockpit/commit/bebd6c25081939f486c2af8efb0c976053b515d3))

## [4.19.0](https://github.com/khivi/cockpit/compare/v4.18.2...v4.19.0) (2026-12-20)


### Features

* **spawn:** match the session's /color to the repo's sidebar tint ([#727](https://github.com/khivi/cockpit/issues/727)) ([7e6b11c](https://github.com/khivi/cockpit/commit/7e6b11cf5ebf98f8e3a30d8690c8f2ee3718f772))

## [4.18.2](https://github.com/khivi/cockpit/compare/v4.18.1...v4.18.2) (2026-12-17)


### Bug Fixes

* **broadcast:** mark fan-out lines so receiving sessions do not relay them ([#723](https://github.com/khivi/cockpit/issues/723)) ([35ca555](https://github.com/khivi/cockpit/commit/35ca555632fffa58963184793468b6c6ab8cc072))

## [4.18.1](https://github.com/khivi/cockpit/compare/v4.18.0...v4.18.1) (2026-12-17)


### Bug Fixes

* **spawn:** accept GitHub Enterprise URLs and show TUI spawn failures ([#720](https://github.com/khivi/cockpit/issues/720)) ([879c78c](https://github.com/khivi/cockpit/commit/879c78cd864508dfe5c2ca74db82ffb5373df109))

## [4.18.0](https://github.com/khivi/cockpit/compare/v4.17.2...v4.18.0) (2026-12-16)


### Features

* **tui:** show 👓 on snoozed coworker PR rows ([#718](https://github.com/khivi/cockpit/issues/718)) ([81e59a0](https://github.com/khivi/cockpit/commit/81e59a0622dfe3c06fe9cc389396015150c34b9f))

## [4.17.2](https://github.com/khivi/cockpit/compare/v4.17.1...v4.17.2) (2026-12-16)


### Documentation

* **todo:** defer the "main went red after your merge" Day entry ([#716](https://github.com/khivi/cockpit/issues/716)) ([36f24b1](https://github.com/khivi/cockpit/commit/36f24b1470dbff19c7428867941173872cd2c5cb))

## [4.17.1](https://github.com/khivi/cockpit/compare/v4.17.0...v4.17.1) (2026-12-16)


### Documentation

* **agents:** move subsystem rules into path-scoped .claude/rules and compress ([#712](https://github.com/khivi/cockpit/issues/712)) ([58d5ca2](https://github.com/khivi/cockpit/commit/58d5ca2a691033e031b385a58fb9e37635dc75b1))

## [4.17.0](https://github.com/khivi/cockpit/compare/v4.16.0...v4.17.0) (2026-12-16)


### Features

* **tui:** show 👓 on coworker PR rows ([#713](https://github.com/khivi/cockpit/issues/713)) ([b9dd04f](https://github.com/khivi/cockpit/commit/b9dd04fcca3fc211e0d7060500f6def8073d4a96))

## [4.16.0](https://github.com/khivi/cockpit/compare/v4.15.0...v4.16.0) (2026-12-15)


### Features

* **nudge:** add cockpit nudge lock/unlock wrapping git worktree lock ([#709](https://github.com/khivi/cockpit/issues/709)) ([27f0000](https://github.com/khivi/cockpit/commit/27f0000524b621fb8a067a58c1308ef8f6a47ca9))

## [4.15.0](https://github.com/khivi/cockpit/compare/v4.14.0...v4.15.0) (2026-12-15)


### Features

* **tui:** ticket state column honours configured dev/merge-done states ([#707](https://github.com/khivi/cockpit/issues/707)) ([0ba3afd](https://github.com/khivi/cockpit/commit/0ba3afd807da84a30069100d19898c02d18e7e16))

## [4.14.0](https://github.com/khivi/cockpit/compare/v4.13.8...v4.14.0) (2026-12-15)


### Features

* show git worktree lock as a 🔒 pill and refuse to close a locked worktree ([#705](https://github.com/khivi/cockpit/issues/705)) ([e30c301](https://github.com/khivi/cockpit/commit/e30c3010e19729e60b19de1728c6d17dbb638708))

## [4.13.8](https://github.com/khivi/cockpit/compare/v4.13.7...v4.13.8) (2026-12-14)


### Bug Fixes

* **spawn:** launch cockpit new through the upgrade-stable interpreter ([#703](https://github.com/khivi/cockpit/issues/703)) ([df35eeb](https://github.com/khivi/cockpit/commit/df35eeb884921d2c1c5f001b7af35969a10e6ccc))

## [4.13.7](https://github.com/khivi/cockpit/compare/v4.13.6...v4.13.7) (2026-12-11)


### Bug Fixes

* **tui:** let table columns shrink when their wide values go away ([#701](https://github.com/khivi/cockpit/issues/701)) ([d405779](https://github.com/khivi/cockpit/commit/d405779eb47077305a4998bb39bcde167132971c))

## [4.13.6](https://github.com/khivi/cockpit/compare/v4.13.5...v4.13.6) (2026-12-09)


### Bug Fixes

* the close drain honours branch ownership and reports its verdict ([#699](https://github.com/khivi/cockpit/issues/699)) ([13a5ea2](https://github.com/khivi/cockpit/commit/13a5ea29eaff3c815b0b2041875ad3f7baed43bf))

## [4.13.5](https://github.com/khivi/cockpit/compare/v4.13.4...v4.13.5) (2026-12-08)


### Bug Fixes

* drain queued closes for owner/name repos and keep delete_branch ([#697](https://github.com/khivi/cockpit/issues/697)) ([fad401e](https://github.com/khivi/cockpit/commit/fad401e65b57783085f51c6cba2111d7ea209dc8))

## [4.13.4](https://github.com/khivi/cockpit/compare/v4.13.3...v4.13.4) (2026-12-04)


### Bug Fixes

* harden cockpit against untrusted PR, fork and same-name inputs ([#695](https://github.com/khivi/cockpit/issues/695)) ([931363e](https://github.com/khivi/cockpit/commit/931363e24259f3120bb83077430f281f1982552e))

## [4.13.3](https://github.com/khivi/cockpit/compare/v4.13.2...v4.13.3) (2026-11-30)


### Documentation

* **todo:** lmux as a backend ([#687](https://github.com/khivi/cockpit/issues/687)) ([a409b86](https://github.com/khivi/cockpit/commit/a409b86de7288446f6806165a079638d2570a154))

## [4.13.2](https://github.com/khivi/cockpit/compare/v4.13.1...v4.13.2) (2026-11-29)


### Documentation

* **todo:** zellij as a third workspace backend ([#685](https://github.com/khivi/cockpit/issues/685)) ([a11929a](https://github.com/khivi/cockpit/commit/a11929a2a463e620ee89e1526fdcc42927e8b813))

## [4.13.1](https://github.com/khivi/cockpit/compare/v4.13.0...v4.13.1) (2026-11-29)


### Documentation

* **agents:** plans name the spec bullets they add or bump before code ([#683](https://github.com/khivi/cockpit/issues/683)) ([ad481e4](https://github.com/khivi/cockpit/commit/ad481e444a34148b685bac23640d9e282a37d4e7))

## [4.13.0](https://github.com/khivi/cockpit/compare/v4.12.0...v4.13.0) (2026-11-29)


### Features

* resume conversations on respawn, show dev-server ports and 7-day usage ([#681](https://github.com/khivi/cockpit/issues/681)) ([358d118](https://github.com/khivi/cockpit/commit/358d1181f1b9c255e83d9d0aa0f94c008fc28e3f))

## [4.12.0](https://github.com/khivi/cockpit/compare/v4.11.0...v4.12.0) (2026-11-29)


### Features

* **tui:** show each session's latest answer in the wait column ([#679](https://github.com/khivi/cockpit/issues/679)) ([9d4088d](https://github.com/khivi/cockpit/commit/9d4088d800224daa438c721dc89b4a00495d2325))

## [4.11.0](https://github.com/khivi/cockpit/compare/v4.10.0...v4.11.0) (2026-11-29)


### Features

* **broadcast:** queue a line for a busy session under --worktree ([#677](https://github.com/khivi/cockpit/issues/677)) ([87f60a9](https://github.com/khivi/cockpit/commit/87f60a9eacbf45b9d9211fa45757ca01e976e6e1))

## [4.10.0](https://github.com/khivi/cockpit/compare/v4.9.0...v4.10.0) (2026-11-19)


### Features

* **tui:** Day shows others' activity and Trello card numbers ([#675](https://github.com/khivi/cockpit/issues/675)) ([01fff58](https://github.com/khivi/cockpit/commit/01fff58f6b2ab1adb7f24406f425b1f5e01b2308))

## [4.9.0](https://github.com/khivi/cockpit/compare/v4.8.0...v4.9.0) (2026-11-17)


### Features

* **tui:** fold, prune and link the Day view ([#673](https://github.com/khivi/cockpit/issues/673)) ([8258ba4](https://github.com/khivi/cockpit/commit/8258ba4f4a42c29b29fca0b82fe4994d5ccefd48))
* **tui:** fold, prune and link the Day view; drop removed orgs' inboxes ([8258ba4](https://github.com/khivi/cockpit/commit/8258ba4f4a42c29b29fca0b82fe4994d5ccefd48))

## [4.8.0](https://github.com/khivi/cockpit/compare/v4.7.0...v4.8.0) (2026-11-17)


### Features

* **new:** bare --context picks the target repo ([#671](https://github.com/khivi/cockpit/issues/671)) ([bcbe5ad](https://github.com/khivi/cockpit/commit/bcbe5ad60c7fc335c507e915509d28e5fa98eb89))

## [4.7.0](https://github.com/khivi/cockpit/compare/v4.6.0...v4.7.0) (2026-11-16)


### Features

* **tui:** rework the brief into the Day view on d ([#669](https://github.com/khivi/cockpit/issues/669)) ([17efd00](https://github.com/khivi/cockpit/commit/17efd006710c8369bf6b8ea30ca63d08accd90e2))

## [4.6.0](https://github.com/khivi/cockpit/compare/v4.5.1...v4.6.0) (2026-11-13)


### Features

* **statusline:** show the repo's sidebar tag as the repo segment icon ([#667](https://github.com/khivi/cockpit/issues/667)) ([b2dcdf4](https://github.com/khivi/cockpit/commit/b2dcdf42b430f5faf5a0f26351599ca849341d3a))

## [4.5.1](https://github.com/khivi/cockpit/compare/v4.5.0...v4.5.1) (2026-11-13)


### Bug Fixes

* **gh:** ignore workflow runs a later run superseded ([#665](https://github.com/khivi/cockpit/issues/665)) ([3e6c3a8](https://github.com/khivi/cockpit/commit/3e6c3a8e5748e574e23e37bdced9059d5e005b67))

## [4.5.0](https://github.com/khivi/cockpit/compare/v4.4.1...v4.5.0) (2026-11-12)


### Features

* **sidebar:** keep loose workspaces above folds and show slow-tick progress ([#663](https://github.com/khivi/cockpit/issues/663)) ([8173ffa](https://github.com/khivi/cockpit/commit/8173ffaea70b0af128823ef304e391c5d27635a0))

## [4.4.1](https://github.com/khivi/cockpit/compare/v4.4.0...v4.4.1) (2026-11-10)


### Bug Fixes

* **sidebar:** keep folds through a restart and re-title stale anchors ([#661](https://github.com/khivi/cockpit/issues/661)) ([4429872](https://github.com/khivi/cockpit/commit/4429872264d2e63bf610d8bec72113b5740f3ea0))

## [4.4.0](https://github.com/khivi/cockpit/compare/v4.3.1...v4.4.0) (2026-11-09)


### Features

* **sidebar:** 💤 snoozed folds, grouped under their org's reviews ([#659](https://github.com/khivi/cockpit/issues/659)) ([6665e8b](https://github.com/khivi/cockpit/commit/6665e8bbcfd53afd8ed814984a9e175710cfa43d))

## [4.3.1](https://github.com/khivi/cockpit/compare/v4.3.0...v4.3.1) (2026-11-07)


### Bug Fixes

* **nudge:** name the verb and tell 'no PR' from 'gh failed' when the PR can't be inferred ([#653](https://github.com/khivi/cockpit/issues/653)) ([fc4fd4a](https://github.com/khivi/cockpit/commit/fc4fd4a4d17ca2e58e6c1233fc604bf6e6bbede2))

## [4.3.0](https://github.com/khivi/cockpit/compare/v4.2.4...v4.3.0) (2026-11-07)


### Features

* **idle-pill:** track dialog state from more Claude Code hooks ([#656](https://github.com/khivi/cockpit/issues/656)) ([3a06a0a](https://github.com/khivi/cockpit/commit/3a06a0aedac7125d5d545a5fb28a1cb3f1f800da))

## [4.2.4](https://github.com/khivi/cockpit/compare/v4.2.3...v4.2.4) (2026-11-07)


### Documentation

* **cockpit-new:** carry open questions, flag unverified claims, never carry secrets in --context ([#654](https://github.com/khivi/cockpit/issues/654)) ([70b39f6](https://github.com/khivi/cockpit/commit/70b39f6b35cb12eadd43d71f9589342b0c36cb7d))

## [4.2.3](https://github.com/khivi/cockpit/compare/v4.2.2...v4.2.3) (2026-11-06)


### Bug Fixes

* **autoclose:** defer teardown while the session is mid-turn or awaiting permission ([#651](https://github.com/khivi/cockpit/issues/651)) ([ef523eb](https://github.com/khivi/cockpit/commit/ef523eb9d36cddc51884af6bee2f37699f456bc3))

## [4.2.2](https://github.com/khivi/cockpit/compare/v4.2.1...v4.2.2) (2026-11-02)


### Bug Fixes

* **setup:** pin brew installs to the unversioned opt/ interpreter ([#649](https://github.com/khivi/cockpit/issues/649)) ([b54f681](https://github.com/khivi/cockpit/commit/b54f6810f81da85f17570bea887131d17d05ccb0))

## [4.2.1](https://github.com/khivi/cockpit/compare/v4.2.0...v4.2.1) (2026-11-02)


### Bug Fixes

* **ci:** skip the release auto-merge when no release PR was opened ([#647](https://github.com/khivi/cockpit/issues/647)) ([570ef95](https://github.com/khivi/cockpit/commit/570ef95bc34da335778c627416e7b80d41b83a4c))

## [4.2.0](https://github.com/khivi/cockpit/compare/v4.1.2...v4.2.0) (2026-11-02)


### Features

* **sidebar:** fold snoozed PRs per repo instead of per org ([#644](https://github.com/khivi/cockpit/issues/644)) ([6bd371e](https://github.com/khivi/cockpit/commit/6bd371e76a8502cc129a38692386964db8d2b96f))

## [4.1.2](https://github.com/khivi/cockpit/compare/v4.1.1...v4.1.2) (2026-11-02)


### Bug Fixes

* **spawn:** git-ignore the seeded plan.md so it never blocks a close ([#643](https://github.com/khivi/cockpit/issues/643)) ([8cd29d8](https://github.com/khivi/cockpit/commit/8cd29d8ab1eaa79fb6423f281cafe84dbbaa897b))
* **spawn:** load only user settings on someone else's PR head ([#636](https://github.com/khivi/cockpit/issues/636)) ([2262086](https://github.com/khivi/cockpit/commit/2262086aadfe79fb71ff81be0f3e23c0658edf36))

## [4.1.1](https://github.com/khivi/cockpit/compare/v4.1.0...v4.1.1) (2026-10-30)


### Bug Fixes

* **cache:** prune PR snapshots that left the live list with no worktree ([#633](https://github.com/khivi/cockpit/issues/633)) ([68e8fa5](https://github.com/khivi/cockpit/commit/68e8fa53f1849e90b8294208b40dd38aea06b6f0))
* **test:** wait for every idle-pill hook call before asserting ([#635](https://github.com/khivi/cockpit/issues/635)) ([99dd34b](https://github.com/khivi/cockpit/commit/99dd34bb9631b89ac2c91d9d3ccb54ffcae461ab))

## [4.1.0](https://github.com/khivi/cockpit/compare/v4.0.0...v4.1.0) (2026-10-30)


### Features

* **close:** warn when a server is still listening from the worktree ([#627](https://github.com/khivi/cockpit/issues/627)) ([55742cb](https://github.com/khivi/cockpit/commit/55742cb7965a4bd18af0fed834373d5049771104))
* **idle-gate:** refuse sends while a permission dialog is up ([#630](https://github.com/khivi/cockpit/issues/630)) ([38ce612](https://github.com/khivi/cockpit/commit/38ce612820b76a158c8122f48b15d70470cd0fa3))
* **ports:** show who holds the ports a repo declares ([#629](https://github.com/khivi/cockpit/issues/629)) ([562a8b5](https://github.com/khivi/cockpit/commit/562a8b58ea6a5f0d0cfb62d79536332a07853155))
* **tui:** add b brief — what needs you and what changed since yesterday ([#632](https://github.com/khivi/cockpit/issues/632)) ([057d48b](https://github.com/khivi/cockpit/commit/057d48b97ec01b7f6e7632ce3de77b5d0a2a6b8b))


### Documentation

* surface deny_tools in README and add a mitigation for weakened tests ([#631](https://github.com/khivi/cockpit/issues/631)) ([60601d7](https://github.com/khivi/cockpit/commit/60601d7de10b95bebf31050ea6fafa75e4f12745))

## [4.0.0](https://github.com/khivi/cockpit/compare/v3.17.10...v4.0.0) (2026-10-29)


### ⚠ BREAKING CHANGES

* **config:** a config still using a retired top-level key is silently ignored instead of failing at startup.

### Features

* append-only action log of sends, skips, teardowns and spawns ([#618](https://github.com/khivi/cockpit/issues/618)) ([58712b5](https://github.com/khivi/cockpit/commit/58712b551a244070806a99bd7acc1f244fe72b69))
* append-only actions.jsonl log of sends, skips, teardowns and spawns ([58712b5](https://github.com/khivi/cockpit/commit/58712b551a244070806a99bd7acc1f244fe72b69))
* **cli:** add read-only cockpit status for parked repos and queued retries ([#617](https://github.com/khivi/cockpit/issues/617)) ([9370053](https://github.com/khivi/cockpit/commit/937005386dabe92be254e7345cd2e2037958ab85))
* **spawn:** deny_tools config and keep review PRs' MCP servers off ([#620](https://github.com/khivi/cockpit/issues/620)) ([422504d](https://github.com/khivi/cockpit/commit/422504d697943800fbe510d959dcce27a1b3a4b8))
* **tui:** show failed background spawns and why ([#624](https://github.com/khivi/cockpit/issues/624)) ([ca3bac8](https://github.com/khivi/cockpit/commit/ca3bac89dfc1e26a1c3e1abe6d1e2fb08a7ed6c6))


### Bug Fixes

* **config:** drop old-name config errors and fail on documented keys nothing reads ([#625](https://github.com/khivi/cockpit/issues/625)) ([701fd35](https://github.com/khivi/cockpit/commit/701fd35e9e6d15a7a3ffe3f851ee1fc85563adb3))
* **cycle:** back off a background spawn that keeps failing ([#623](https://github.com/khivi/cockpit/issues/623)) ([44673e1](https://github.com/khivi/cockpit/commit/44673e1396dfe3eca2b59a84a4cd6624bdfac0db))
* **log:** log a repeated skip once until its reason changes ([#621](https://github.com/khivi/cockpit/issues/621)) ([42ba4ab](https://github.com/khivi/cockpit/commit/42ba4abdbaa9928cbccb3813810aba6030f748eb))


### Documentation

* **todo:** evaluate tuicr as a better diff viewer ([#622](https://github.com/khivi/cockpit/issues/622)) ([7508515](https://github.com/khivi/cockpit/commit/7508515eba79e337d60394fa629082228d1194dc))

## [3.17.10](https://github.com/khivi/cockpit/compare/v3.17.9...v3.17.10) (2026-10-29)


### Documentation

* **release:** record why bump-tap has no deployment environment ([#615](https://github.com/khivi/cockpit/issues/615)) ([641954f](https://github.com/khivi/cockpit/commit/641954ffa813eb9a46748644e4e1b9e2782a8766))

## [3.17.9](https://github.com/khivi/cockpit/compare/v3.17.8...v3.17.9) (2026-10-28)


### Bug Fixes

* **ci:** require tagged commit on main before release and publish ([#607](https://github.com/khivi/cockpit/issues/607)) ([c95a7ad](https://github.com/khivi/cockpit/commit/c95a7ad7fa1d670bd45c92c6b79d6da8ec9a5d35))
* **commands:** narrow slash-command Bash grants and make them user-invoked ([#600](https://github.com/khivi/cockpit/issues/600)) ([4c0d554](https://github.com/khivi/cockpit/commit/4c0d554744762d6d4322470be1b8f9feb57ff1a3))
* **gh:** ignore foreign fork PRs in the head-branch join ([#601](https://github.com/khivi/cockpit/issues/601)) ([1404cb9](https://github.com/khivi/cockpit/commit/1404cb903ed6971984c016391491864aedde51e8))
* **git:** fail closed when dirty state is unknown before destructive ops ([#614](https://github.com/khivi/cockpit/issues/614)) ([6abdf8c](https://github.com/khivi/cockpit/commit/6abdf8cc916bef1becc2c6c1b4d865ab6a3020a1))
* **git:** stop PR fetch from overwriting a diverged local branch ([#606](https://github.com/khivi/cockpit/issues/606)) ([92d517c](https://github.com/khivi/cockpit/commit/92d517c9c9c50111686c1e147afaf47b87a1c7e5))
* **prompts:** frame PR comment and CI text as data in the push-authorized prompt ([#599](https://github.com/khivi/cockpit/issues/599)) ([f164c93](https://github.com/khivi/cockpit/commit/f164c93315f6e48653adac9f93147db9865eaf24))
* **spawn:** keep a PR tree's project settings and MCP out of review sessions ([#603](https://github.com/khivi/cockpit/issues/603)) ([7d977f7](https://github.com/khivi/cockpit/commit/7d977f7d3137913efbe31b963cd4a27f84640179))
* **spawn:** launch every claude session under env -u for ticket credentials ([#604](https://github.com/khivi/cockpit/issues/604)) ([1562991](https://github.com/khivi/cockpit/commit/156299120ccc023e71f4eacc9379f9f10e04f03b))
* **teardown:** re-check the dirty tree before a forced worktree removal ([#608](https://github.com/khivi/cockpit/issues/608)) ([4ceb741](https://github.com/khivi/cockpit/commit/4ceb741554d1d6efd9fc3e4fadbc0dcf66744ddf))
* **tickets:** open only http(s) ticket URLs ([#602](https://github.com/khivi/cockpit/issues/602)) ([0446c1b](https://github.com/khivi/cockpit/commit/0446c1b67318b5582dfb1863fcf89011af004bba))
* **tickets:** treat an empty resolved credential as no credential ([#609](https://github.com/khivi/cockpit/issues/609)) ([9ebc524](https://github.com/khivi/cockpit/commit/9ebc524a302a4f9b21cd21b36557b0d79f67cba9))
* **tui:** render hover tooltips as literal text ([#605](https://github.com/khivi/cockpit/issues/605)) ([3a55573](https://github.com/khivi/cockpit/commit/3a55573c1f4459ac80847e9db52a1a78fcce62fa))


### Documentation

* **config:** note the env -u prefix on every claude launch in credential_env_names ([#611](https://github.com/khivi/cockpit/issues/611)) ([ef8ab95](https://github.com/khivi/cockpit/commit/ef8ab95d34f9fdab382ff421dfde1bdd38da235e))

## [3.17.8](https://github.com/khivi/cockpit/compare/v3.17.7...v3.17.8) (2026-10-21)


### Bug Fixes

* **git:** time out hung network git calls ([#594](https://github.com/khivi/cockpit/issues/594)) ([4bbcb24](https://github.com/khivi/cockpit/commit/4bbcb246ad9a3cda7334453bc3a4affb2f160057))

## [3.17.7](https://github.com/khivi/cockpit/compare/v3.17.6...v3.17.7) (2026-10-20)


### Bug Fixes

* **cmux:** wait for an async --force close before reporting failure ([#592](https://github.com/khivi/cockpit/issues/592)) ([3ce458d](https://github.com/khivi/cockpit/commit/3ce458d6c62b88ce836302ee030bda52dad60c87))

## [3.17.6](https://github.com/khivi/cockpit/compare/v3.17.5...v3.17.6) (2026-10-19)


### Bug Fixes

* **cmux:** never close a fold member cmux picked as the group anchor ([#590](https://github.com/khivi/cockpit/issues/590)) ([c148f0c](https://github.com/khivi/cockpit/commit/c148f0c235cd2267acba3c645d6ff7c97531b8a5))

## [3.17.5](https://github.com/khivi/cockpit/compare/v3.17.4...v3.17.5) (2026-10-19)


### Bug Fixes

* **commands:** single-quote free text in slash-command templates ([#588](https://github.com/khivi/cockpit/issues/588)) ([f2d2a30](https://github.com/khivi/cockpit/commit/f2d2a30c5c5591f63b85b7c7cb363f61317adcc6))

## [3.17.4](https://github.com/khivi/cockpit/compare/v3.17.3...v3.17.4) (2026-10-13)


### Bug Fixes

* **cmux:** force-close a workspace cmux 0.65 refuses for a live process ([#586](https://github.com/khivi/cockpit/issues/586)) ([b72cff0](https://github.com/khivi/cockpit/commit/b72cff085ca31f64d8674f77a5f526d3f9541aaa))

## [3.17.3](https://github.com/khivi/cockpit/compare/v3.17.2...v3.17.3) (2026-10-09)


### Bug Fixes

* **cache:** ignore a PR stamp the worktree has left ([#583](https://github.com/khivi/cockpit/issues/583)) ([37e5e1d](https://github.com/khivi/cockpit/commit/37e5e1d2e1bfaf698fb3432f00b2f86f95e40252))
* **cache:** resolve the worktree root before a PR snapshot lookup ([#585](https://github.com/khivi/cockpit/issues/585)) ([19404d7](https://github.com/khivi/cockpit/commit/19404d7c5748439603cf98ac410b174c098b1cff))

## [3.17.2](https://github.com/khivi/cockpit/compare/v3.17.1...v3.17.2) (2026-10-07)


### Bug Fixes

* **cycle:** muted PR holds its worktree against autoclose ([#581](https://github.com/khivi/cockpit/issues/581)) ([3e3d33a](https://github.com/khivi/cockpit/commit/3e3d33a26584b12a0f041f484042506aa377b08a))

## [3.17.1](https://github.com/khivi/cockpit/compare/v3.17.0...v3.17.1) (2026-10-07)


### Bug Fixes

* **gh:** surface review_prs fetch failures and close nightly coverage gaps ([#579](https://github.com/khivi/cockpit/issues/579)) ([67280ea](https://github.com/khivi/cockpit/commit/67280ea76067cff20e89f4a705d931f391767aeb))

## [3.17.0](https://github.com/khivi/cockpit/compare/v3.16.1...v3.17.0) (2026-10-05)


### Features

* **setup:** turn off cmux's native sidebar PR row, restore it on teardown ([#575](https://github.com/khivi/cockpit/issues/575)) ([fd0f522](https://github.com/khivi/cockpit/commit/fd0f522459110770c15886c8efaa7636a1ba274d))


### Documentation

* rewrite AGENTS.md for density and one idea per sentence ([#577](https://github.com/khivi/cockpit/issues/577)) ([61a8213](https://github.com/khivi/cockpit/commit/61a8213330241350e3c6fd7ca6e6462c48cffc49))
* trim README Use section to cockpit watch ([#574](https://github.com/khivi/cockpit/issues/574)) ([043c437](https://github.com/khivi/cockpit/commit/043c437df94f77f0e7067c802bc47b9686630ee5))

## [3.16.1](https://github.com/khivi/cockpit/compare/v3.16.0...v3.16.1) (2026-10-05)


### Documentation

* rewrite FEATURES.md as a user guide and resync state-machine.md ([#572](https://github.com/khivi/cockpit/issues/572)) ([2dfae37](https://github.com/khivi/cockpit/commit/2dfae375c45bc94df51b9ddef19ab5512b362c05))

## [3.16.0](https://github.com/khivi/cockpit/compare/v3.15.0...v3.16.0) (2026-10-05)


### Features

* **tui:** queue an ask refused by a busy session until it is idle ([#570](https://github.com/khivi/cockpit/issues/570)) ([cb85495](https://github.com/khivi/cockpit/commit/cb854958fa7f2e1f1a75d06c889882a3e741ab7a))


### Bug Fixes

* **idle:** withhold idle= while a background agent runs; widen pending-choice markers ([#568](https://github.com/khivi/cockpit/issues/568)) ([f2a1ef0](https://github.com/khivi/cockpit/commit/f2a1ef036e1bf1321104e8e582d97c84104fc2b9))

## [3.15.0](https://github.com/khivi/cockpit/compare/v3.14.1...v3.15.0) (2026-10-05)


### Features

* **spawn:** deliver seed bodies through a /cockpit-seed command token ([#566](https://github.com/khivi/cockpit/issues/566)) ([5c338c9](https://github.com/khivi/cockpit/commit/5c338c9052c7136281e180fbbffaa32ea2eeb36e))

## [3.14.1](https://github.com/khivi/cockpit/compare/v3.14.0...v3.14.1) (2026-10-05)


### Documentation

* **specs:** write spec bullets in an ASD-STE100 subset, and gate it ([#564](https://github.com/khivi/cockpit/issues/564)) ([ad168c1](https://github.com/khivi/cockpit/commit/ad168c1dfdbadfa65086d5a0ef4bd6a6bba973eb))

## [3.14.0](https://github.com/khivi/cockpit/compare/v3.13.0...v3.14.0) (2026-10-01)


### Features

* **tui:** show the ticket check's progress, and let esc cancel it ([#559](https://github.com/khivi/cockpit/issues/559)) ([92459d3](https://github.com/khivi/cockpit/commit/92459d33e7de9b03e1870356a5b0f8e5afb33f9e))

## [3.13.0](https://github.com/khivi/cockpit/compare/v3.12.0...v3.13.0) (2026-10-01)


### Features

* **tui:** check an org's ticket setup from the inbox, and move it to T ([#557](https://github.com/khivi/cockpit/issues/557)) ([0a5cdeb](https://github.com/khivi/cockpit/commit/0a5cdeb704d4b70fe93866bcebe7e9d1598c3dfb))

## [3.12.0](https://github.com/khivi/cockpit/compare/v3.11.0...v3.12.0) (2026-09-30)


### Features

* **tickets:** tell a session which tracker and MCP server its repo files against ([#555](https://github.com/khivi/cockpit/issues/555)) ([335e47f](https://github.com/khivi/cockpit/commit/335e47fbf6b5a0f75e15a4543b44552123001d7b))

## [3.11.0](https://github.com/khivi/cockpit/compare/v3.10.0...v3.11.0) (2026-09-30)


### Features

* **gh:** state the API host per call so enterprise repos render their PRs ([#553](https://github.com/khivi/cockpit/issues/553)) ([9b5319d](https://github.com/khivi/cockpit/commit/9b5319dac5af6d0a8c004cf2c0132ffb81b12942))

## [3.10.0](https://github.com/khivi/cockpit/compare/v3.9.3...v3.10.0) (2026-09-30)


### Features

* **diff:** fall back to --unstaged on a trunk branch with no PR ([#551](https://github.com/khivi/cockpit/issues/551)) ([ee73c94](https://github.com/khivi/cockpit/commit/ee73c943d7ff80a8fa3485055b414c49d97c2e5d))

## [3.9.3](https://github.com/khivi/cockpit/compare/v3.9.2...v3.9.3) (2026-09-29)


### Documentation

* **specs:** lead structurally-asserted bullets with the behaviour they promise ([#548](https://github.com/khivi/cockpit/issues/548)) ([d76bf5e](https://github.com/khivi/cockpit/commit/d76bf5e9f8f0363ba2f41bc264929b7b79e04550))

## [3.9.2](https://github.com/khivi/cockpit/compare/v3.9.1...v3.9.2) (2026-09-29)


### Bug Fixes

* **spawn:** report a seed body the session received garbled ([#546](https://github.com/khivi/cockpit/issues/546)) ([5e7adca](https://github.com/khivi/cockpit/commit/5e7adcabf00f5bb5eb03125ae3a86cfe743f6cfa))

## [3.9.1](https://github.com/khivi/cockpit/compare/v3.9.0...v3.9.1) (2026-09-28)


### Bug Fixes

* **statusline:** restore the two-line footer on macOS ([#544](https://github.com/khivi/cockpit/issues/544)) ([a6675cb](https://github.com/khivi/cockpit/commit/a6675cb2a8af1a8e403ef05426499c75952224e7))

## [3.9.0](https://github.com/khivi/cockpit/compare/v3.8.2...v3.9.0) (2026-09-28)


### Features

* **spawn:** make --context select what the new workspace needs ([#542](https://github.com/khivi/cockpit/issues/542)) ([5210677](https://github.com/khivi/cockpit/commit/52106771a309d32a7fb14b57098d12d6c543dee9))

## [3.8.2](https://github.com/khivi/cockpit/compare/v3.8.1...v3.8.2) (2026-09-26)


### Bug Fixes

* **nudge:** stop the idle self-heal writing a pill mid-turn ([#540](https://github.com/khivi/cockpit/issues/540)) ([ea0e6d6](https://github.com/khivi/cockpit/commit/ea0e6d68014a493351114f828ceb7fe57fb11702))

## [3.8.1](https://github.com/khivi/cockpit/compare/v3.8.0...v3.8.1) (2026-09-24)


### Bug Fixes

* **statusline:** pin STARSHIP_CONFIG so a shell's value can't hijack the footer ([#537](https://github.com/khivi/cockpit/issues/537)) ([90cd68f](https://github.com/khivi/cockpit/commit/90cd68facd86c43316ecaefc357c5725be474083))

## [3.8.0](https://github.com/khivi/cockpit/compare/v3.7.0...v3.8.0) (2026-09-24)


### Features

* **diff:** open the viewer as a tab and retire it on --ack ([#535](https://github.com/khivi/cockpit/issues/535)) ([03d389e](https://github.com/khivi/cockpit/commit/03d389e6821d9b95fdb36692c8a78ee0ea6ccc55))

## [3.7.0](https://github.com/khivi/cockpit/compare/v3.6.1...v3.7.0) (2026-09-23)


### Features

* **tickets:** keep the inbox open when enter starts a ticket ([#533](https://github.com/khivi/cockpit/issues/533)) ([6530574](https://github.com/khivi/cockpit/commit/653057406a23fec252e6890de74c041cd644b64d))

## [3.6.1](https://github.com/khivi/cockpit/compare/v3.6.0...v3.6.1) (2026-09-23)


### Bug Fixes

* **nudge:** warn when a CLI snooze lands below a stack's tip ([#530](https://github.com/khivi/cockpit/issues/530)) ([6ee1b1c](https://github.com/khivi/cockpit/commit/6ee1b1c8a66a83befbc9e9ddfdf50530353b5502))

## [3.6.0](https://github.com/khivi/cockpit/compare/v3.5.3...v3.6.0) (2026-09-23)


### Features

* **nudge:** wake a snoozed review when the author pushes ([#528](https://github.com/khivi/cockpit/issues/528)) ([c2156a0](https://github.com/khivi/cockpit/commit/c2156a02b03869e5de74d6bb38be66acb733540c))

## [3.5.3](https://github.com/khivi/cockpit/compare/v3.5.2...v3.5.3) (2026-09-21)


### Bug Fixes

* **tui:** snooze a stacked PR chain as one unit ([#526](https://github.com/khivi/cockpit/issues/526)) ([33a8a46](https://github.com/khivi/cockpit/commit/33a8a46d7c92bd5dce244eadb549037740374488))

## [3.5.2](https://github.com/khivi/cockpit/compare/v3.5.1...v3.5.2) (2026-09-18)


### Bug Fixes

* **deps:** cap textual below 9 ([#524](https://github.com/khivi/cockpit/issues/524)) ([2294d84](https://github.com/khivi/cockpit/commit/2294d8444d8251da284eb0fa29881aced7061ba4))

## [3.5.1](https://github.com/khivi/cockpit/compare/v3.5.0...v3.5.1) (2026-09-16)


### Bug Fixes

* **gh:** stop the deep merged-branch fetch asking for a pre-epoch date ([#522](https://github.com/khivi/cockpit/issues/522)) ([87cc5bb](https://github.com/khivi/cockpit/commit/87cc5bb27a664849424e5c46ff3fa59d0b9cc16e))

## [3.5.0](https://github.com/khivi/cockpit/compare/v3.4.0...v3.5.0) (2026-09-15)


### Features

* **tickets:** show where an inbox ticket will land, and ask when it's ambiguous ([#520](https://github.com/khivi/cockpit/issues/520)) ([ca39e03](https://github.com/khivi/cockpit/commit/ca39e0372c62b7e84ccfac4be2da312a4c9a8d36))

## [3.4.0](https://github.com/khivi/cockpit/compare/v3.3.5...v3.4.0) (2026-09-15)


### Features

* **tickets:** route a ticket to exactly one repo, or refuse ([#518](https://github.com/khivi/cockpit/issues/518)) ([eb51b02](https://github.com/khivi/cockpit/commit/eb51b02c1b0a8f7abb60e34bfaffe9997d5f5a58))

## [3.3.5](https://github.com/khivi/cockpit/compare/v3.3.4...v3.3.5) (2026-09-14)


### Bug Fixes

* never report a refused ff-only merge as an advance ([#515](https://github.com/khivi/cockpit/issues/515)) ([845dfec](https://github.com/khivi/cockpit/commit/845dfec05068db6395fa200baf787142518c41b8))

## [3.3.4](https://github.com/khivi/cockpit/compare/v3.3.3...v3.3.4) (2026-09-14)


### Documentation

* document .claude/skills/ as repo-local, never an install target ([#513](https://github.com/khivi/cockpit/issues/513)) ([821e5d5](https://github.com/khivi/cockpit/commit/821e5d56448633520806a883cdd7909b7c1893ee))

## [3.3.3](https://github.com/khivi/cockpit/compare/v3.3.2...v3.3.3) (2026-09-11)


### Documentation

* **cmux-surface-audit:** probe the RPC surface and re-bucket feed ([#509](https://github.com/khivi/cockpit/issues/509)) ([a52ac9a](https://github.com/khivi/cockpit/commit/a52ac9a8a7444d3e5cfc6e98a83c5349338a9b94))

## [3.3.2](https://github.com/khivi/cockpit/compare/v3.3.1...v3.3.2) (2026-09-11)


### Bug Fixes

* **diff:** focus the diff pane cockpit opens ([#507](https://github.com/khivi/cockpit/issues/507)) ([67a075e](https://github.com/khivi/cockpit/commit/67a075e4d5ce69e0a590e9238102cfdfbe598c83))

## [3.3.1](https://github.com/khivi/cockpit/compare/v3.3.0...v3.3.1) (2026-09-11)


### Bug Fixes

* **tui:** size the ticket inbox's columns explicitly ([#505](https://github.com/khivi/cockpit/issues/505)) ([70c6553](https://github.com/khivi/cockpit/commit/70c65535fcfbba15df075c8d84d97df4f7b3a2f9))

## [3.3.0](https://github.com/khivi/cockpit/compare/v3.2.1...v3.3.0) (2026-09-10)


### Features

* **tickets:** inbox_states names the ticket inbox's own filter ([#503](https://github.com/khivi/cockpit/issues/503)) ([675b012](https://github.com/khivi/cockpit/commit/675b012c49417cb17e23c79caa64680c77950e1f))

## [3.2.1](https://github.com/khivi/cockpit/compare/v3.2.0...v3.2.1) (2026-09-10)


### Bug Fixes

* **tickets:** show the tickets that are actually work to start ([#501](https://github.com/khivi/cockpit/issues/501)) ([5e0c74c](https://github.com/khivi/cockpit/commit/5e0c74c8acb7a75cdc234c6b4db7cd38a454a299))

## [3.2.0](https://github.com/khivi/cockpit/compare/v3.1.0...v3.2.0) (2026-09-10)


### Features

* **tui:** a ticket inbox for work with no worktree yet ([#499](https://github.com/khivi/cockpit/issues/499)) ([cae94d8](https://github.com/khivi/cockpit/commit/cae94d892efefd441f73461147ef96016c1d6937))

## [3.1.0](https://github.com/khivi/cockpit/compare/v3.0.2...v3.1.0) (2026-09-09)


### Features

* **cmux:** confirm a seeded first turn lands, and re-deliver the ones that don't ([#497](https://github.com/khivi/cockpit/issues/497)) ([74bec06](https://github.com/khivi/cockpit/commit/74bec0677a6511124707b4ebad929aaa0df4f33d))

## [3.0.2](https://github.com/khivi/cockpit/compare/v3.0.1...v3.0.2) (2026-09-08)


### Documentation

* point the use_cship off-switch at `cockpit setup --reset` ([#494](https://github.com/khivi/cockpit/issues/494)) ([5d9fc88](https://github.com/khivi/cockpit/commit/5d9fc88d85652f8432ae5ed2c7ece31e05fe433a))

## [3.0.1](https://github.com/khivi/cockpit/compare/v3.0.0...v3.0.1) (2026-09-08)


### Bug Fixes

* **pills:** show the approved pill when GitHub reports no review decision ([#492](https://github.com/khivi/cockpit/issues/492)) ([e9777b3](https://github.com/khivi/cockpit/commit/e9777b334027d47c3c338e77d747d955f1f593b7))

## [3.0.0](https://github.com/khivi/cockpit/compare/v2.33.0...v3.0.0) (2026-09-08)


### ⚠ BREAKING CHANGES

* a config leaving skills.review unset previously seeded the built-in /review in every auto-spawned review worktree; it now seeds cockpit's own review prose. Set "skills": {"review": "/review"} to keep the old behaviour. orphan_nudge_grace_hours is no longer read; preflight ignores the leftover key rather than failing, so an existing config needs no edit.

### Features

* seed review spawns from bundled prose, and drop the orphan nudge ([#490](https://github.com/khivi/cockpit/issues/490)) ([9e6d9db](https://github.com/khivi/cockpit/commit/9e6d9db7bd4f8305791395f806002883c21d5617))

## [2.33.0](https://github.com/khivi/cockpit/compare/v2.32.0...v2.33.0) (2026-09-04)


### Features

* **diff:** ship cockpit diff as /cockpit-diff, replacing the skill ([#488](https://github.com/khivi/cockpit/issues/488)) ([7daafe0](https://github.com/khivi/cockpit/commit/7daafe04a546101aadb2afaffd8d70df17cd6ebc))

## [2.32.0](https://github.com/khivi/cockpit/compare/v2.31.0...v2.32.0) (2026-09-04)


### Features

* **diff:** review from inside the workspace, not the dashboard ([#486](https://github.com/khivi/cockpit/issues/486)) ([18df334](https://github.com/khivi/cockpit/commit/18df33405c56d55032d95faa5aaaa4ad9fd1020e))

## [2.31.0](https://github.com/khivi/cockpit/compare/v2.30.0...v2.31.0) (2026-09-04)


### Features

* **cli:** add cockpit config inspect and sanitize externally-authored cell text ([#484](https://github.com/khivi/cockpit/issues/484)) ([16030dd](https://github.com/khivi/cockpit/commit/16030dd8f5218effd2f2920e08211efdd063ded5))

## [2.30.0](https://github.com/khivi/cockpit/compare/v2.29.0...v2.30.0) (2026-09-04)


### Features

* **prompts:** leave the first-turn plan behind as an untracked plan.md ([#482](https://github.com/khivi/cockpit/issues/482)) ([32a486a](https://github.com/khivi/cockpit/commit/32a486ae49f11169a56cf52ad7df9044ac92f524))

## [2.29.0](https://github.com/khivi/cockpit/compare/v2.28.0...v2.29.0) (2026-09-04)


### Features

* **tui:** surface pending diff-viewer comments and auto-focus after sending them ([#480](https://github.com/khivi/cockpit/issues/480)) ([4b043c1](https://github.com/khivi/cockpit/commit/4b043c176254304c6b52e215410ac47121cae3f5))

## [2.28.0](https://github.com/khivi/cockpit/compare/v2.27.1...v2.28.0) (2026-09-04)


### Features

* give `cockpit broadcast` a single-worktree scope, and stop the suite reaching the live machine ([#478](https://github.com/khivi/cockpit/issues/478)) ([eff9db8](https://github.com/khivi/cockpit/commit/eff9db8545960d09f0664d0515969cb1d36aedd7))

## [2.27.1](https://github.com/khivi/cockpit/compare/v2.27.0...v2.27.1) (2026-09-03)


### Bug Fixes

* **tui:** survive the shutdown window instead of crashing on quit ([#476](https://github.com/khivi/cockpit/issues/476)) ([0ded603](https://github.com/khivi/cockpit/commit/0ded603273d01eacb34595ada209d796a39f2386))

## [2.27.0](https://github.com/khivi/cockpit/compare/v2.26.0...v2.27.0) (2026-09-03)


### Features

* name sidebar folds and stack headers by the repo's sidebar_tag ([#473](https://github.com/khivi/cockpit/issues/473)) ([4c405f3](https://github.com/khivi/cockpit/commit/4c405f318bcc481b3b3d724ccf65c584127ffbbd))
* **tui:** give the ticks glyphs and stop the menu reading as a hyperlink ([#474](https://github.com/khivi/cockpit/issues/474)) ([6a7b174](https://github.com/khivi/cockpit/commit/6a7b1744a4819e2303aa094aba4e35528c517585))

## [2.26.0](https://github.com/khivi/cockpit/compare/v2.25.0...v2.26.0) (2026-09-03)


### Features

* **tui:** reorder the top bar and link the running version ([#471](https://github.com/khivi/cockpit/issues/471)) ([00d9103](https://github.com/khivi/cockpit/commit/00d910378c7364fe37ea6dff6ff501cfda8ce8f0))

## [2.25.0](https://github.com/khivi/cockpit/compare/v2.24.2...v2.25.0) (2026-09-03)


### Features

* **tui:** add a What's new menu entry and a once-per-upgrade toast ([#469](https://github.com/khivi/cockpit/issues/469)) ([66e3fb7](https://github.com/khivi/cockpit/commit/66e3fb75571bb483825cf3a07deb697a170fef77))

## [2.24.2](https://github.com/khivi/cockpit/compare/v2.24.1...v2.24.2) (2026-09-03)


### Bug Fixes

* declare MIT license in package metadata ([#466](https://github.com/khivi/cockpit/issues/466)) ([db24567](https://github.com/khivi/cockpit/commit/db24567839fbedeab1ed6d8f8985730c2e32f68b))

## [2.24.1](https://github.com/khivi/cockpit/compare/v2.24.0...v2.24.1) (2026-09-03)


### Bug Fixes

* **sidebar:** drop the tag separator after an emoji tag ([#464](https://github.com/khivi/cockpit/issues/464)) ([4e86098](https://github.com/khivi/cockpit/commit/4e86098ec77c27a0846b342751c7423f261bf2d2))

## [2.24.0](https://github.com/khivi/cockpit/compare/v2.23.1...v2.24.0) (2026-09-03)


### Features

* **nudge:** add snooze/wake to the cockpit nudge CLI ([#462](https://github.com/khivi/cockpit/issues/462)) ([75d5cbb](https://github.com/khivi/cockpit/commit/75d5cbb1b9212507750aa2165085e2465225875f))

## [2.23.1](https://github.com/khivi/cockpit/compare/v2.23.0...v2.23.1) (2026-09-03)


### Bug Fixes

* **nudge:** self-heal idle pill when cmux reports no claude_code state ([#460](https://github.com/khivi/cockpit/issues/460)) ([658fa0f](https://github.com/khivi/cockpit/commit/658fa0f15265b367b86a3a3e49d584992eb90e67))

## [2.23.0](https://github.com/khivi/cockpit/compare/v2.22.1...v2.23.0) (2026-09-02)


### Features

* **tickets:** render a Trello card by its card number ([#458](https://github.com/khivi/cockpit/issues/458)) ([ef9829f](https://github.com/khivi/cockpit/commit/ef9829f9840c86b228f5f4cb333067b94caa74a8))

## [2.22.0](https://github.com/khivi/cockpit/compare/v2.21.0...v2.22.0) (2026-09-01)


### Features

* show the review-thread ratio even when every thread is handled ([#450](https://github.com/khivi/cockpit/issues/450)) ([59bc7f8](https://github.com/khivi/cockpit/commit/59bc7f8f442621995401ce5b21a3f1f062cfddc2))

## [2.21.0](https://github.com/khivi/cockpit/compare/v2.20.0...v2.21.0) (2026-09-01)


### Features

* **commands:** ship /cockpit-nudge and hide the config-invoked shims from usage ([#448](https://github.com/khivi/cockpit/issues/448)) ([45a3020](https://github.com/khivi/cockpit/commit/45a3020b5bb19e18d81039d0073be17a834beef0))

## [2.20.0](https://github.com/khivi/cockpit/compare/v2.19.0...v2.20.0) (2026-09-01)


### Features

* key the flat render cells by worktree, and expand {repo} in sidebar_tag ([#446](https://github.com/khivi/cockpit/issues/446)) ([816d22a](https://github.com/khivi/cockpit/commit/816d22aa497498eb2300a0a32821bbdd124b2d95))

## [2.19.0](https://github.com/khivi/cockpit/compare/v2.18.0...v2.19.0) (2026-09-01)


### Features

* name the owning repo in the TUI header and the cmux sidebar ([#444](https://github.com/khivi/cockpit/issues/444)) ([73203d9](https://github.com/khivi/cockpit/commit/73203d989e9e6a4eac29dd165ba396a8ff519fbd))

## [2.18.0](https://github.com/khivi/cockpit/compare/v2.17.1...v2.18.0) (2026-09-01)


### Features

* **broadcast:** scope the fan-out to one repo with --repo ([#442](https://github.com/khivi/cockpit/issues/442)) ([90ad7a4](https://github.com/khivi/cockpit/commit/90ad7a4bfed6549c9d060a764cb1f364af377c6e))

## [2.17.1](https://github.com/khivi/cockpit/compare/v2.17.0...v2.17.1) (2026-08-31)


### Documentation

* prune AGENTS.md to rule + symbol + directives ([#440](https://github.com/khivi/cockpit/issues/440)) ([3268d0d](https://github.com/khivi/cockpit/commit/3268d0df4ebaaf8d5bf820ce8769fd37b1684aa8))

## [2.17.0](https://github.com/khivi/cockpit/compare/v2.16.1...v2.17.0) (2026-08-31)


### Features

* **tui:** open PRs, CI, tickets and authors from the table with a click ([#438](https://github.com/khivi/cockpit/issues/438)) ([bd8e00b](https://github.com/khivi/cockpit/commit/bd8e00b37248ebcf0cea441a9526a3b85f54b0e1))

## [2.16.1](https://github.com/khivi/cockpit/compare/v2.16.0...v2.16.1) (2026-08-31)


### Bug Fixes

* **tui:** drop the first-run welcome toast ([#436](https://github.com/khivi/cockpit/issues/436)) ([96304da](https://github.com/khivi/cockpit/commit/96304da3a1e45aa46bdc0bcef799c17afd3909df))

## [2.16.0](https://github.com/khivi/cockpit/compare/v2.15.0...v2.16.0) (2026-08-31)


### Features

* **tui:** open the ask box on a lead-in when diff comments are pending ([#434](https://github.com/khivi/cockpit/issues/434)) ([8e04d3c](https://github.com/khivi/cockpit/commit/8e04d3c2c2981d155bb990c576ab17ce960735c4))

## [2.15.0](https://github.com/khivi/cockpit/compare/v2.14.1...v2.15.0) (2026-08-31)


### Features

* **cycle:** update stale approved/snoozed PR branches server-side ([#432](https://github.com/khivi/cockpit/issues/432)) ([07d4f7b](https://github.com/khivi/cockpit/commit/07d4f7b9bae766668b9d646c5f43c09b0a6fd742))

## [2.14.1](https://github.com/khivi/cockpit/compare/v2.14.0...v2.14.1) (2026-08-28)


### Bug Fixes

* **cmux:** write the idle pill again, and re-assert it on the fast tick ([#430](https://github.com/khivi/cockpit/issues/430)) ([62032d8](https://github.com/khivi/cockpit/commit/62032d8d5d5b42349bb86d52b8355d68cb4cdcf1))

## [2.14.0](https://github.com/khivi/cockpit/compare/v2.13.2...v2.14.0) (2026-08-28)


### Features

* **tui:** add `A` to ask a repo's snoozed fold ([#428](https://github.com/khivi/cockpit/issues/428)) ([084b8bf](https://github.com/khivi/cockpit/commit/084b8bf44cb312b7447a887ade538025cd68661c))

## [2.13.2](https://github.com/khivi/cockpit/compare/v2.13.1...v2.13.2) (2026-08-28)


### Bug Fixes

* **sidebar:** restore a lost trailing fold on the fast tick ([#426](https://github.com/khivi/cockpit/issues/426)) ([3bd33aa](https://github.com/khivi/cockpit/commit/3bd33aa459b55ae1cc156f02d302c621ffd3abac))

## [2.13.1](https://github.com/khivi/cockpit/compare/v2.13.0...v2.13.1) (2026-08-28)


### Performance Improvements

* **daemon:** fan out the fast tick's per-worktree cell writes ([#424](https://github.com/khivi/cockpit/issues/424)) ([5259ffa](https://github.com/khivi/cockpit/commit/5259ffa8d8517d60add7e27673eec590731b0a7a))

## [2.13.0](https://github.com/khivi/cockpit/compare/v2.12.5...v2.13.0) (2026-08-28)


### Features

* **tui:** deliver the diff viewer's comments into the row's session ([#422](https://github.com/khivi/cockpit/issues/422)) ([56f2c37](https://github.com/khivi/cockpit/commit/56f2c37adba5cd7f528df565660dbaf84a187394))

## [2.12.5](https://github.com/khivi/cockpit/compare/v2.12.4...v2.12.5) (2026-08-27)


### Bug Fixes

* **sidebar:** fold a snoozed stack into the snoozed pile ([#420](https://github.com/khivi/cockpit/issues/420)) ([231268d](https://github.com/khivi/cockpit/commit/231268de608bf54d6653cd687c411177959a1b07))

## [2.12.4](https://github.com/khivi/cockpit/compare/v2.12.3...v2.12.4) (2026-08-27)


### Bug Fixes

* **sidebar:** sink a snoozed stack below the trailing folds ([#418](https://github.com/khivi/cockpit/issues/418)) ([11fa1dd](https://github.com/khivi/cockpit/commit/11fa1dda71ffd54a4a53b8ab02ddcc7225714866))

## [2.12.3](https://github.com/khivi/cockpit/compare/v2.12.2...v2.12.3) (2026-08-27)


### Documentation

* **features:** name the ticket cache TTL where tickets are described ([#416](https://github.com/khivi/cockpit/issues/416)) ([e586e1a](https://github.com/khivi/cockpit/commit/e586e1ad9e09cddc823e40e14380829bc6e16d97))

## [2.12.2](https://github.com/khivi/cockpit/compare/v2.12.1...v2.12.2) (2026-08-27)


### Documentation

* **features:** name the ticket cache as the exception to nothing-is-stored ([#414](https://github.com/khivi/cockpit/issues/414)) ([60b33f3](https://github.com/khivi/cockpit/commit/60b33f3b0e88f22a5dd7b026dafc867274356416))

## [2.12.1](https://github.com/khivi/cockpit/compare/v2.12.0...v2.12.1) (2026-08-27)


### Bug Fixes

* **tui:** name the gate's reason when ask refuses a row ([#412](https://github.com/khivi/cockpit/issues/412)) ([91d8fa1](https://github.com/khivi/cockpit/commit/91d8fa100b75e3c9cf63b47997d9536505a17ad4))

## [2.12.0](https://github.com/khivi/cockpit/compare/v2.11.2...v2.12.0) (2026-08-27)


### Features

* **tui:** bind sync to s, drop it from the menu ([#410](https://github.com/khivi/cockpit/issues/410)) ([8ee6509](https://github.com/khivi/cockpit/commit/8ee65095427120a2c11a4ab1dab0f6ac92e4750a))

## [2.11.2](https://github.com/khivi/cockpit/compare/v2.11.1...v2.11.2) (2026-08-27)


### Bug Fixes

* **gh:** collapse PRs sharing a head branch to one ([#408](https://github.com/khivi/cockpit/issues/408)) ([fd51647](https://github.com/khivi/cockpit/commit/fd516475f768d0d0b117e280c6b0eee33b9ead80))

## [2.11.1](https://github.com/khivi/cockpit/compare/v2.11.0...v2.11.1) (2026-08-26)


### Bug Fixes

* **tui:** strip inherited CMUX_SURFACE_ID from the diff subprocess ([#405](https://github.com/khivi/cockpit/issues/405)) ([6307263](https://github.com/khivi/cockpit/commit/6307263a161b0d2b263983c628a4fde5e64cd41e))


### Documentation

* **features:** add a What it costs section ([#407](https://github.com/khivi/cockpit/issues/407)) ([e798fed](https://github.com/khivi/cockpit/commit/e798feda87dd813542cc8045cc8255aac000ae14))

## [2.11.0](https://github.com/khivi/cockpit/compare/v2.10.0...v2.11.0) (2026-08-26)


### Features

* **cmux:** fold CI into the sidebar PR pill ([#403](https://github.com/khivi/cockpit/issues/403)) ([f987b9f](https://github.com/khivi/cockpit/commit/f987b9f50f1089a1d150d3eccf2bdf2209b64c50))

## [2.10.0](https://github.com/khivi/cockpit/compare/v2.9.0...v2.10.0) (2026-08-26)


### Features

* **tui:** header menu replaces the footer's palette hint, keys explain on hover ([#399](https://github.com/khivi/cockpit/issues/399)) ([f3b69d9](https://github.com/khivi/cockpit/commit/f3b69d9345b337363c24d5627e83161190baaff8))


### Bug Fixes

* **sidebar:** give fold anchors a live shell so cmux stops reaping them ([#401](https://github.com/khivi/cockpit/issues/401)) ([d429269](https://github.com/khivi/cockpit/commit/d42926983c36a53595fbaa7c2df16b86834d36a4))

## [2.9.0](https://github.com/khivi/cockpit/compare/v2.8.0...v2.9.0) (2026-08-26)


### Features

* **tui:** open the PR diff in the row's own workspace ([#398](https://github.com/khivi/cockpit/issues/398)) ([67f308b](https://github.com/khivi/cockpit/commit/67f308b062c61315de5dc326c4824b8ac5e79058))

## [2.8.0](https://github.com/khivi/cockpit/compare/v2.7.0...v2.8.0) (2026-08-26)


### Features

* **tui:** move sync and output to the command palette ([#396](https://github.com/khivi/cockpit/issues/396)) ([0609d27](https://github.com/khivi/cockpit/commit/0609d27852b424d71a43f8b417d6e046411269c1))

## [2.7.0](https://github.com/khivi/cockpit/compare/v2.6.4...v2.7.0) (2026-08-26)


### Features

* **sidebar:** render the PR as a cockpit pill, not cmux's native row ([#394](https://github.com/khivi/cockpit/issues/394)) ([2543379](https://github.com/khivi/cockpit/commit/254337982ee34049fa4ac03261512a0c4e1f7ac1))

## [2.6.4](https://github.com/khivi/cockpit/compare/v2.6.3...v2.6.4) (2026-08-26)


### Bug Fixes

* **tui:** show palette entries on an empty ^P and name the parked-repos count ([#389](https://github.com/khivi/cockpit/issues/389)) ([92d8169](https://github.com/khivi/cockpit/commit/92d81690f229c1afdde9182a4955602eb021c26d))

## [2.6.3](https://github.com/khivi/cockpit/compare/v2.6.2...v2.6.3) (2026-08-26)


### Features

* **dev:** sandboxed dev runs, a --dry daemon mode, and machine-local runtime state ([#391](https://github.com/khivi/cockpit/issues/391)) ([15e2587](https://github.com/khivi/cockpit/commit/15e25876340fb7ebfe65c06cb306b97d1790e9bf))

## [2.6.2](https://github.com/khivi/cockpit/compare/v2.6.1...v2.6.2) (2026-08-25)


### Bug Fixes

* **preflight:** warn on an unset credential for every ticket provider ([#388](https://github.com/khivi/cockpit/issues/388)) ([103e63c](https://github.com/khivi/cockpit/commit/103e63c5192f76e7afc60d867ac8430b087bcd4d))

## [2.6.1](https://github.com/khivi/cockpit/compare/v2.6.0...v2.6.1) (2026-08-25)


### Documentation

* fix stale comment references and pin them with a test ([#387](https://github.com/khivi/cockpit/issues/387)) ([a240abb](https://github.com/khivi/cockpit/commit/a240abbd9052409d235a82239efd2639364e5407))
* record the nudge-gate skip reasons in the state-machine diagram ([#385](https://github.com/khivi/cockpit/issues/385)) ([14c5633](https://github.com/khivi/cockpit/commit/14c5633efb5978aca35cc08d90207c6e6948bd69))

## [2.6.0](https://github.com/khivi/cockpit/compare/v2.5.0...v2.6.0) (2026-08-25)


### Features

* **tui:** add FEATURES.md and make it reachable from the dashboard ([#382](https://github.com/khivi/cockpit/issues/382)) ([3364b11](https://github.com/khivi/cockpit/commit/3364b11191c4780be766296ccd245bf2617d8d00))

## [2.5.0](https://github.com/khivi/cockpit/compare/v2.4.0...v2.5.0) (2026-08-25)


### Features

* **tui:** ask a session or a whole repo with `a`, read PR diffs with `d` ([#378](https://github.com/khivi/cockpit/issues/378)) ([8988860](https://github.com/khivi/cockpit/commit/8988860bd170a7a3257a33f585eb8c019f56b914))


### Bug Fixes

* collapse send text to one line (`cmux.one_line`). `cmux send` ([8988860](https://github.com/khivi/cockpit/commit/8988860bd170a7a3257a33f585eb8c019f56b914))

## [2.4.0](https://github.com/khivi/cockpit/compare/v2.3.5...v2.4.0) (2026-08-25)


### Features

* **tui:** collapse each repo's snoozed rows behind a z-toggled fold ([#380](https://github.com/khivi/cockpit/issues/380)) ([26440c5](https://github.com/khivi/cockpit/commit/26440c593e6a30d653e1c244e107913139ddf414))

## [2.3.5](https://github.com/khivi/cockpit/compare/v2.3.4...v2.3.5) (2026-08-25)


### Bug Fixes

* **capabilities:** require only capability ids that gate a real feature ([#377](https://github.com/khivi/cockpit/issues/377)) ([fda1428](https://github.com/khivi/cockpit/commit/fda142842ec07869666695def3a7a3751f896934))

## [2.3.4](https://github.com/khivi/cockpit/compare/v2.3.3...v2.3.4) (2026-08-25)


### Documentation

* correct the count of installed slash commands ([#375](https://github.com/khivi/cockpit/issues/375)) ([5f80c9e](https://github.com/khivi/cockpit/commit/5f80c9e4f51a7a0b6eacc7c6ac70d08fe1f9aee9))

## [2.3.3](https://github.com/khivi/cockpit/compare/v2.3.2...v2.3.3) (2026-08-25)


### Documentation

* reframe cockpit as the human's join, not an agent orchestrator ([#373](https://github.com/khivi/cockpit/issues/373)) ([8676018](https://github.com/khivi/cockpit/commit/8676018e55f171ace05f9272c400d21e4b6e3563))

## [2.3.2](https://github.com/khivi/cockpit/compare/v2.3.1...v2.3.2) (2026-08-25)


### Bug Fixes

* **tui:** repaint mute/snooze on the keypress instead of at cycle end ([#371](https://github.com/khivi/cockpit/issues/371)) ([690aa29](https://github.com/khivi/cockpit/commit/690aa29b2a3601c535868a855d0c5b6ac34ebc38))

## [2.3.1](https://github.com/khivi/cockpit/compare/v2.3.0...v2.3.1) (2026-08-25)


### Bug Fixes

* **tui:** kick full-cycle on snooze so the sidebar fold lands on the keypress ([#369](https://github.com/khivi/cockpit/issues/369)) ([1918285](https://github.com/khivi/cockpit/commit/19182857c331cac448f61a51eac154857d67d865))

## [2.3.0](https://github.com/khivi/cockpit/compare/v2.2.2...v2.3.0) (2026-08-25)


### Features

* **broadcast:** report why each workspace was skipped ([#366](https://github.com/khivi/cockpit/issues/366)) ([99d2caa](https://github.com/khivi/cockpit/commit/99d2caaaf1266f6eb4cc748e3e7d9538fa85fff5))

## [2.2.2](https://github.com/khivi/cockpit/compare/v2.2.1...v2.2.2) (2026-08-25)


### Bug Fixes

* **spawn:** don't adopt a worktree cockpit new is still setting up ([#364](https://github.com/khivi/cockpit/issues/364)) ([0a68edf](https://github.com/khivi/cockpit/commit/0a68edfc58205a6f1c6d96968a72b5b6888cbc59))

## [2.2.1](https://github.com/khivi/cockpit/compare/v2.2.0...v2.2.1) (2026-08-24)


### Bug Fixes

* **close:** stop counting the base branch's commits as local work ([#362](https://github.com/khivi/cockpit/issues/362)) ([7b85b63](https://github.com/khivi/cockpit/commit/7b85b639d31ca2a6c4b0195a6066ebe6efa3ffde))

## [2.2.0](https://github.com/khivi/cockpit/compare/v2.1.0...v2.2.0) (2026-08-24)


### Features

* **tui:** close the worktree when the cmux sidebar X is clicked ([#360](https://github.com/khivi/cockpit/issues/360)) ([13f06f6](https://github.com/khivi/cockpit/commit/13f06f6c3b316a1fa6401b5b40716f642c6356d1))

## [2.1.0](https://github.com/khivi/cockpit/compare/v2.0.0...v2.1.0) (2026-08-24)


### Features

* **tui:** sink parked repos in the new-workspace picker, un-park on spawn ([#358](https://github.com/khivi/cockpit/issues/358)) ([18cddfb](https://github.com/khivi/cockpit/commit/18cddfbd5893a86644b80721854c6389eea24ae3))

## [2.0.0](https://github.com/khivi/cockpit/compare/v1.21.0...v2.0.0) (2026-08-24)


### ⚠ BREAKING CHANGES

* **spawn:** gate the ticket prompt on the repo provider, drop superseded ticket keys ([#356](https://github.com/khivi/cockpit/issues/356))

### Bug Fixes

* **spawn:** gate the ticket prompt on the repo provider, drop superseded ticket keys ([#356](https://github.com/khivi/cockpit/issues/356)) ([67611fe](https://github.com/khivi/cockpit/commit/67611fe52884c2cc962ed9d43f968f9532453c14))

## [1.21.0](https://github.com/khivi/cockpit/compare/v1.20.2...v1.21.0) (2026-08-24)


### Features

* **config:** unify ticket field names across providers, and correct the docs ([#353](https://github.com/khivi/cockpit/issues/353)) ([e93bdb1](https://github.com/khivi/cockpit/commit/e93bdb1c61b73b211eaa474e396115600cbd7e45))


### Bug Fixes

* **statusline:** raise starship command_timeout so pills stop vanishing ([#355](https://github.com/khivi/cockpit/issues/355)) ([7315c3c](https://github.com/khivi/cockpit/commit/7315c3c66fee331d61ca0eb6d37f4cb4607b3f28))

## [1.20.2](https://github.com/khivi/cockpit/compare/v1.20.1...v1.20.2) (2026-08-21)


### Bug Fixes

* drop the Linear MCP pre-flight and heal a wiped pidfile dir ([#351](https://github.com/khivi/cockpit/issues/351)) ([201acdb](https://github.com/khivi/cockpit/commit/201acdb71af842586ede09768f0e7aa3b9f53b12))

## [1.20.1](https://github.com/khivi/cockpit/compare/v1.20.0...v1.20.1) (2026-08-21)


### Bug Fixes

* **cycle:** keep review folds when a cycle can't reach GitHub ([#349](https://github.com/khivi/cockpit/issues/349)) ([7eb6656](https://github.com/khivi/cockpit/commit/7eb665657c895b3b1e0c744da8b1c9874028552e))

## [1.20.0](https://github.com/khivi/cockpit/compare/v1.19.0...v1.20.0) (2026-08-21)


### Features

* **sidebar:** create the reviews and snoozed folds collapsed ([#347](https://github.com/khivi/cockpit/issues/347)) ([06d048d](https://github.com/khivi/cockpit/commit/06d048d6bf9d53c68975f9b2095405bd0b4ffa09))

## [1.19.0](https://github.com/khivi/cockpit/compare/v1.18.0...v1.19.0) (2026-08-21)


### Features

* **tui:** explain the tick countdowns on hover ([#345](https://github.com/khivi/cockpit/issues/345)) ([3f8158e](https://github.com/khivi/cockpit/commit/3f8158e4d0bed2dc34983962347ef3cd414d06cb))

## [1.18.0](https://github.com/khivi/cockpit/compare/v1.17.1...v1.18.0) (2026-08-21)


### Features

* **tui:** show per-worktree Claude Code spend ([#344](https://github.com/khivi/cockpit/issues/344)) ([07ca7b8](https://github.com/khivi/cockpit/commit/07ca7b8d01905a271b0c0ce7bf55cfc7fededd3d))


### Bug Fixes

* **spawn:** classify Linear and Jira issue URLs as ticket sources ([#341](https://github.com/khivi/cockpit/issues/341)) ([1de2a1d](https://github.com/khivi/cockpit/commit/1de2a1dc5c66b6174391052a7dfa0f726350157c))


### Documentation

* **todo:** queue the two cockpit-app port candidates ([#342](https://github.com/khivi/cockpit/issues/342)) ([15292bb](https://github.com/khivi/cockpit/commit/15292bb596423c815a062027d5035c50d3a363c3))

## [1.17.1](https://github.com/khivi/cockpit/compare/v1.17.0...v1.17.1) (2026-08-21)


### Bug Fixes

* **hooks:** install only the two hooks with a reader ([#339](https://github.com/khivi/cockpit/issues/339)) ([77e4ddd](https://github.com/khivi/cockpit/commit/77e4ddd92fadee1b5eb09bab4f516b48fc5acf92))

## [1.17.0](https://github.com/khivi/cockpit/compare/v1.16.0...v1.17.0) (2026-08-21)


### Features

* **sidebar:** sink a snoozed stacked-PR chain to the bottom ([#337](https://github.com/khivi/cockpit/issues/337)) ([660f64c](https://github.com/khivi/cockpit/commit/660f64c0f32e37f2bf57ca670e85f8dd53c33218))


### Bug Fixes

* **tui:** show the h/Hide hint only on repo rows ([#334](https://github.com/khivi/cockpit/issues/334)) ([f7a49d9](https://github.com/khivi/cockpit/commit/f7a49d9f8a734b1731e9352a5aded75b218882a9))

## [1.16.0](https://github.com/khivi/cockpit/compare/v1.15.0...v1.16.0) (2026-08-20)


### Features

* **spawn:** fold --context-text into an optional-value --context ([#332](https://github.com/khivi/cockpit/issues/332)) ([7580ed4](https://github.com/khivi/cockpit/commit/7580ed4225009f3d6e161e7bf92cb41301ed2ced))

## [1.15.0](https://github.com/khivi/cockpit/compare/v1.14.0...v1.15.0) (2026-08-20)


### Features

* **setup:** ship /cockpit-broadcast as a bundled slash command ([#328](https://github.com/khivi/cockpit/issues/328)) ([a2ae576](https://github.com/khivi/cockpit/commit/a2ae57648bb6f2022bb8b23e9a21fa8723fb06d9))

## [1.14.0](https://github.com/khivi/cockpit/compare/v1.13.0...v1.14.0) (2026-08-20)


### Features

* **tui:** wake the fast tick on cmux workspace events ([#325](https://github.com/khivi/cockpit/issues/325)) ([32205e7](https://github.com/khivi/cockpit/commit/32205e7b56eceba9c9cae0541ed2e2279623b8f0))

## [1.13.0](https://github.com/khivi/cockpit/compare/v1.12.0...v1.13.0) (2026-08-20)


### Features

* **cli:** add cockpit broadcast to send text to every idle session ([#321](https://github.com/khivi/cockpit/issues/321)) ([805fcc8](https://github.com/khivi/cockpit/commit/805fcc858d62bbb837be02ee78064aba4017eb40))
* **preflight:** gate startup on the cmux verbs and capabilities cockpit needs ([#324](https://github.com/khivi/cockpit/issues/324)) ([4cfeb67](https://github.com/khivi/cockpit/commit/4cfeb6767e7a0fb6101ab939f411587224029435))


### Bug Fixes

* **nudge:** key prefs per repo and resolve the snooze payload by nwo ([#323](https://github.com/khivi/cockpit/issues/323)) ([e4fa850](https://github.com/khivi/cockpit/commit/e4fa85047026de640dd4f88aa90fce0c7f8758d7))

## [1.12.0](https://github.com/khivi/cockpit/compare/v1.11.0...v1.12.0) (2026-08-20)


### Features

* **tui:** align row status glyphs and let a snooze supersede a mute ([#319](https://github.com/khivi/cockpit/issues/319)) ([883abc5](https://github.com/khivi/cockpit/commit/883abc5f1b8d4dff76e8dea23c632e967d5b508c))

## [1.11.0](https://github.com/khivi/cockpit/compare/v1.10.1...v1.11.0) (2026-08-20)


### Features

* **tui:** sink reviews and snoozed rows below the active queue ([#317](https://github.com/khivi/cockpit/issues/317)) ([bb7e64c](https://github.com/khivi/cockpit/commit/bb7e64c84698f97ea8cc250820981df5e0415b6c))

## [1.10.1](https://github.com/khivi/cockpit/compare/v1.10.0...v1.10.1) (2026-08-20)


### Bug Fixes

* **tui:** brighten the snoozed-row icon tint ([#315](https://github.com/khivi/cockpit/issues/315)) ([6e7d77a](https://github.com/khivi/cockpit/commit/6e7d77a3966116d8faa5dd1b1a810c71e255937a))

## [1.10.0](https://github.com/khivi/cockpit/compare/v1.9.0...v1.10.0) (2026-08-20)


### Features

* **sidebar:** key the coworker-review fold by org and fold a lone review ([#310](https://github.com/khivi/cockpit/issues/310)) ([a72abdd](https://github.com/khivi/cockpit/commit/a72abddf8d924001dc70670d32d984f05eef0f60))
* **tui:** snooze a PR until someone comments or approves ([#312](https://github.com/khivi/cockpit/issues/312)) ([65fc93a](https://github.com/khivi/cockpit/commit/65fc93a05987178f9a4140aaf62dc984da002c49))

## [1.9.0](https://github.com/khivi/cockpit/compare/v1.8.0...v1.9.0) (2026-08-20)


### Features

* **tickets:** route a ticket to its repo by project/keys/board ([#304](https://github.com/khivi/cockpit/issues/304)) ([6ee4e98](https://github.com/khivi/cockpit/commit/6ee4e985c5eb9faf56a51919d85e27713f9c1e21))
* **tui:** make the repo grouping read as a hierarchy ([#307](https://github.com/khivi/cockpit/issues/307)) ([c9ff131](https://github.com/khivi/cockpit/commit/c9ff131267fc13d3010f51377b44b2ed3662fcf2))


### Documentation

* PyPI trusted-publishing setup + recovery steps ([#271](https://github.com/khivi/cockpit/issues/271)) ([92244e1](https://github.com/khivi/cockpit/commit/92244e1aa4c937c2e4d8a81d783fbe2e77eb8f75))

## [1.8.0](https://github.com/khivi/cockpit/compare/v1.7.1...v1.8.0) (2026-08-13)


### Features

* **tickets:** resolve provider credentials per org, keep them out of spawned sessions ([#299](https://github.com/khivi/cockpit/issues/299)) ([a5c9ea0](https://github.com/khivi/cockpit/commit/a5c9ea0b28b2533ec28a0a825bff7b6f3a9387e5))


### Bug Fixes

* **release:** match release-please's tag format to tag.yml's ([#302](https://github.com/khivi/cockpit/issues/302)) ([0d1649c](https://github.com/khivi/cockpit/commit/0d1649ccf46efc0e7183054818d6e4f1ccf3ecc0))

## Changelog

All notable changes to this project are documented here, in the style of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The version in `pyproject.toml` is bumped and tagged `v<version>` at release
time (the brew formula pins that tag), so a per-version list would mostly be
noise. This file instead records notable, human-readable changes grouped by
kind, not every version bump.

## Recent history

### Added

- Ticket providers for Trello, Jira, and GitHub Issues, alongside Linear, via
  a unified `tickets` config object (#231, #223, replacing per-provider
  flags)
- `review_prs` gating: skip coworker PRs from Dependabot and non-collaborator
  (external/fork) authors by default, opt-in via `dependabot` /
  `review_external` (#232, #242)
- `cockpit close` CLI and `/cockpit:close` command as manual teardown entry
  points alongside the TUI's `c`/`C` keys (#207)
- Configurable `review_command` for auto-spawned review workspaces (#206)
- Startup warning when a repo's configured base branch doesn't resolve
  against `origin` (#244)
- Red `!` indicator in the status column for an unresolved ticket state
  (#243)
- Worktree table rows grouped under per-repo header rows (#233)

### Changed

- Distribution moved from a Claude Code plugin + uv-tool to a Homebrew formula
  (`brew tap khivi/cockpit && brew install cockpit`); `cockpit setup` now writes
  the statusLine **and** the Claude Code hooks into `~/.claude/settings.json`.
  The in-TUI self-update (`u`), the `/cockpit:*` slash commands, and the
  plugin/marketplace are gone — `brew upgrade` handles updates. Existing
  plugin users: see [`MIGRATION.md`](MIGRATION.md).
- `w` (open workspace) folded into `f` (focus), which now spawns a workspace
  first if the row has none; `in_place` config renamed to `use_worktree`
  (inverted polarity); `n` (new workspace) routes per repo type (#245)
- Sidebar workspace names drop the `[repo]` prefix, relying on `sidebar_color`
  tint to convey which repo a workspace belongs to (#235)
- Footer ahead-count is based on the PR's base branch, with a configurable
  remote (#246)
- Ticket-opening is provider-neutral, with a dynamic per-row footer instead
  of a fixed key hint (#203); the key itself moved from `l` to `t` (#204)

### Fixed

- Self-update (`u`) runs in a subprocess, avoiding a TTY hang (#239)
- Workspaces are deduplicated by worktree path instead of by a name that can
  collide (#234)
- Highlighted dashboard row keeps its repo color (#240)
- Branch refs are reaped from a fresh worktree read instead of a stale cycle
  snapshot (#230)
- Manual close recognizes squash and rebase merges, not just fast-forward
  merges (#205)
- A `use_worktree: false` workspace is named after the repo, not `master`
  (#249)
- Cockpit's own workspace is excluded from cwd-based workspace matching
  (#248)
- Cross-session fallback dropped from the statusline context pill, which was
  showing stale data (#198)

## Adding entries

When you land a notable PR, add a line under the matching heading above
(`Added` / `Changed` / `Fixed`). Routine `chore`/`ci`/`build`/`test`/
docs-only commits and automatic version bumps don't need an entry.
