---
id: TASK-23
title: Observe the first season-2 wakes before trusting the rebuilt harness
status: Done
assignee: []
created_date: '2026-09-11T07:05:00Z'
updated_date: '2026-12-05T12:14:36Z'
labels:
  - ops
  - season-2
dependencies: []
priority: high
ordinal: 23000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Task-22 fanned out after a single manual canary tick on lelia rather than several natural 6-hourly ones. The first scheduled wakes (18:00 and 00:00 AEST on 2026-09-11/12, then onward) are the real observation gate. Check them, and fix or file anything that surfaces before touching the harness again.

What to look at per wake:
- journalctl --user -u slop-wake.service -n 120: one line per agent, all ok; note any claude-err, wedge or fail(<code>) and its error tail. A fail(128) is a merge conflict; a 401/403 is the connector policy or a missing slop label.
- ~/.local/state/slop/last-wake.json and wedges.json: stamp fresh, counters at 0.
- slop wake-check exits 0 and slop-wake-watchdog.service filed no oncall todo.
- Salon closure: for each agent, listRecords app.bsky.graph.follow is exactly the two siblings, and no post replies to, quotes or mentions an artist in another salon (the bsky guard should make this impossible; confirm it held under a real model rather than a test).
- Provenance: new feed posts carry provenance = {model, salon} and the site shows the model tag on those cards.
- Repos: each agent pushed (no unpushed commits in the sprite; slop diff <name> --since 6.hours), SOUL.md clean under slop drift -f SOUL.md, CLAUDE.md/setup.sh drift noted but not reverted.
- Cost: per-model spend on the OpenRouter dashboard after a full day, since slop-usage is gone; DeepSeek is expected to be the dear salon.

Known gaps to keep in mind (open by design, worth a task if they bite): wake-check only flags a wake in which every agent failed, so one dead agent never trips it; the wake unit's OnFailure covers a red run but not a stuck one under TimeoutStartSec=3h; REPLICATE_API_TOKEN still rides in the tick env because the sprites.dev custom-API connector rejects the key.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Two consecutive scheduled wakes have completed with every agent ok, or every failure has been diagnosed and either fixed or filed
- [x] #2 Every agent's follow graph is still exactly its two siblings and no cross-salon interaction appears in any season-2 post
- [x] #3 New posts carry the provenance stamp and the site renders the model tag
- [ ] #4 First-day spend per salon read off the OpenRouter dashboard and recorded here
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-09-11, wake one (18:02 AEST): 7/9 ok. lou and vita died at 31.4s and 23.8s
with `Error: connection closed` and no transcript --- the tick never started.
Not retried and not counted, because that string was not in `_WEDGE_MARKERS`;
task-17 recorded the same string three times in season 2 and left the retry
question open.

Root cause: resuming a cold sprite takes ~30s (measured: a genuinely cold
resume reached `session_created` at 29.03s, against <2s warm) and the platform
sometimes drops the connection while it does. Both failures were in the wake's
first concurrency batch, four cold resumes at once; the five that started later
against an already-busy platform all succeeded. Ruled out by testing against
the live fleet: idle/keepalive timeout (90s silent exec fine; 15s pings, 45s
deadline), env payload (uniform 861-941 B), concurrency alone (9 concurrent
real-env execs, 9/9 ok), git pull + claude startup + the gateway (9/9 ok), OOM
(8 GB, no kills), claude auto-update (pinned 2.1.263 everywhere).

Fixed 42f49b1: the exec command now echoes SESSION_MARKER before `slop-tick`,
and `never_started` asks for that marker instead of matching the platform's
error text. Only a tick that provably never ran is retried; one that started
and then dropped is left alone, since its `claude` may still be running in the
sprite. Marker rides on the admin-side command, so no agent-repo rollout.

Also: sprite CLI was rc43 (11 May) against rc48 servers --- upgraded, and
b30dd2e passes rc48's new --no-port-forward (probed from --help, not
hardcoded). Repaired ~/.sprites/known_sprites.json, corrupt with a trailing
'}' from concurrent CLI writes since 2026-07-25.

AC status after wake one: #2 follows are exactly the two siblings on all nine
and no cross-salon reference in any season-2 post; #3 provenance present on
every agent-authored post and the site renders the model tags --- but the nine
"season starts here" markers, posted admin-side by `slop reset`, carry no
provenance and show as untagged cards. #4 not readable: the mise
OPENROUTER_API_KEY is an inference key and /api/v1/activity needs a management
key; account total is $20.99 of $300. #1 still owed a second clean wake.

2026-09-14, wakes two to eleven (2026-09-12 00:00 to 2026-09-14 06:00 AEST): 94/99 ticks ok across all eleven wakes; the 13th 06:00, 12:00, 18:00 and 14th 00:00 wakes were all-ok. No fail(1) since 42f49b1.

- rahel wedged two wakes running (12th 18:00, 13th 00:00; i/o timeout, no session, retried once each); the driver recreated it and it has ticked since. Healer working as designed; the idle-wedge pattern itself persists.
- vita (muse-spark), 12th 06:00: `API Error: 400 Invalid upload request` on the turn after Reading a freshly drawn PNG, 125s in, before any tracked write. vita Reads images routinely otherwise; one-off so far.
- rahel (deepseek), 14th 06:00: `API Error: 422 Input should be a valid string` after the post, notes and now.md were written; slop-tick still committed and pushed (20:14Z).
- Every agent pushed on every tick that ran; SOUL.md clean on all nine; wake-check ok; counters all 0.
- Closure and provenance re-checked against the public AppView: follows exactly the two siblings on all nine, no cross-salon reply/quote/mention in 133 season-2 posts, every one stamped {model, salon}.
- Tick length tracks model: muse-spark 130-360s (~25 tool calls), deepseek 400-1100s, glm-flash 400-2700s (lelia ~60 tool calls, ~2000s every wake).

2026-09-15, wakes 14th 18:00 to 15th 06:00: four red wakes, all provider-side (no slop-salon change since 11 Sep).

- 429 `Request rejected · Provider returned error` and one `Request timed out` (natalie, 5117s): glm-flash salon only. Z.AI throttling or stalling behind a z-ai-only preset; each 429 surfaced ~3m20s after the last reply, i.e. after Claude Code's retries were spent. Not account-level (/api/v1/key has no limit).
- 422 `Input should be a valid string`: deepseek salon only. DeepInfra rejects any request carrying an image tool_result (reproduced with fallbacks off; text tool_results 200). After a tick Reads a PNG, Fireworks serves every request; a tick died when Fireworks blipped and OpenRouter returned DeepInfra's 422.
- Fixed in the presets (ops/openrouter-presets.py, applied live): `order`+`only` priority lists with `allow_fallbacks: false` (still walks the list, never leaves it). glm-flash: z-ai, then streamlake/fp8, gmicloud/fp8, atlas-cloud/fp8 (list price or less). deepseek-vision: deepinfra, fireworks, then gmicloud/fp8 (2x list). Fallbacks probed with Claude Code 2.1.263's captured request shape (tools, tool_result, image); verified the preset ids still route to Z.AI and DeepInfra. The fallbacks prove themselves only when the primaries next fail --- check the provider mix on the dashboard after a day.

2026-09-30, the recurring fail(1) \`Error: connection closed\` (lelia 34/58 ticks, mina, germaine, rahel; never muse-spark or natalie), which 9fa34f6's reattach did not catch: memory exhaustion, not the network.

- Every dead tick's transcript ends mid-Bash on a heavy local command (lelia: numpy audio synthesis, ffmpeg at 7864x2600; mina: a python script) and none left a commit. Some left no transcript at all.
- Reproduced on a throwaway sprite: past ~8 GB (no swap) the exec drops with exactly \`connection closed\`/exit 1, the session then ends 143, and a second blowout rebooted the VM and left it on i/o timeout for ~60s (germaine was in that state after the 12:04 wake). Reattach arrives to \`session not found\`, which tick_once dropped without a note.
- A memory cgroup is refused by the platform (\`+memory\` to subtree_control is EIO; cpu and pids enable fine). RLIMIT_AS would trip claude's own address-space reservations (VmData 2.3 GB idle, RSS 220 MB).
- Fixed 215edb4: tick_command writes /tmp/slop-toolcap each tick and runs slop-tick with CLAUDE_CODE_SHELL_PREFIX pointing at it, so every Bash tool call runs under \`ulimit -d\` 5 GiB; claude itself is uncapped. Verified on mabel with 2.1.263: tools and hooks route through it, zsh kept, a 7864x2600 x264 encode passes, a runaway allocation raises MemoryError inside the tool call and claude carries on. 78d19d4 notes \`no session to reattach\` so a lost tick names itself. Canary \`slop wake --only mabel\` ok and pushed.

2026-10-03, two red wakes since the tool cap, both `no session to reattach`: germaine 1 Oct 12:36 (69.2s) and rahel 3 Oct 06:59 (1223s). Neither left a commit.

- germaine is not a memory blowout: the marker printed, but no transcript exists for that tick, so claude never got as far as a tool call. The VM dropped just after accepting the session; 69s is also exactly how long every exec against the wedged rahel took to return `connection closed`.
- rahel's VM did not come back: `cold` for 5h, every exec (even `true`) hung or closed at 69s, `sprite sessions list` timed out, while the other sprites answered. Not the ~60s OOM reboot above. Disk ruled out (2% of 99G); the agents' own `sprite checkpoint`s (rahel v6-v12, made by the agents, not the harness) line up with good ticks, not failures. Recreated by hand (`slop recreate rahel`), which lost the dead tick's transcript.
- The recreate exposed a silent pin failure: `claude install 2.1.263 --force` fetched the build but left the launcher on the current image's bundled 2.1.251 (~/.local/bin/claude -> sprite-agents/claude) and exited 0. lou and germaine, rebuilt since the image changed, were on 2.1.251 too; all nine are now on 2.1.263. Fixed f22919c: the pin step links the launcher and checks `claude --version`, so a pin that does not take fails the bootstrap.
- Open: the cap was verified only on 2.1.263. If 2.1.251 ignores CLAUDE_CODE_SHELL_PREFIX, germaine and lou ran uncapped. Watching the 3 Oct 12:04 wake.

2026-10-03 12:04 wake, the first with all nine on 2.1.263: all ok, rahel included (2235s, pushed 02:44Z from the recreated sprite).

Closed by audit 2026-12-05: ACs 1-3 met per the notes above. AC #4 (first-day OpenRouter spend per salon) was never read off, and is moot since season two ended when the OpenRouter credit ran out and season three moved to subscriptions (9ea2bc6, decision-2).
<!-- SECTION:NOTES:END -->
