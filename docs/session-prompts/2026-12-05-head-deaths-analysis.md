# Task prompt: death analysis of the five head deaths (track-p 608b670a, at 100k and 500k caps)

Handed to a separate session by the owner (zoo session, 2026-12-04). You produce the death analysis and a
Cemetery pull request. You do NOT fix anything, file issues, or merge — Cemetery PRs are never merged; the owner
reads them.

## The deaths

The head status study of track-p `608b670a` (PR 1724 merged; specimen `4.2.6-reborn-rust-trackp-608b670a`,
profile `reborn-p8-release-gate-pilot-shipped`, shipped settings, read on borg-zoo#756) produced five death
cells across two caps — **four distinct death games** (the first death recurs identically in both runs):

**The 100k study** (100,000 exact turns, 1,800 starts, runs 47283993610 and 47284000769):

1. **Half-Orc Ranger 413321922**, a wild cat, turn 7,695, CL1, DL1 — `classes-1800-medium`,
   run [47283993610](https://github.com/diegoami/borg-zoo/actions/runs/47283993610),
   cell `results/reborn-p8-release-608b670a-medium/47283993610-1/`. New death, not seen before.
2. **Gnome Ranger 1756050355**, a wild cat, turn 1,728, CL1, DL1 — `classes-1800-full`,
   run [47284000769](https://github.com/diegoami/borg-zoo/actions/runs/47284000769),
   cell `results/reborn-p8-release-608b670a-full/47284000769-1/`. The same seed and turn as the 6bac5b6f
   block's Ranger death (zoo run 47122368367, borg-cemetery PR 214, dossier `D-cc1647c9…`).

**The 500k study** (exact 500,000 turns, starts 901-1800, run [47299552820](https://github.com/diegoami/borg-zoo/actions/runs/47299552820),
cell base `results/reborn-p8-release-608b670a-500k-full/47299552820-1/`):

3. **Gnome Ranger 1756050355**, a wild cat, turn 1,728, CL1, DL1 — the same death game again (expected: the
   head's shipped changes do not touch its opening book). Confirm key identity with the 100k cell and with the
   6bac block, then treat the three copies as one analysis.
4. **Half-Orc Warrior 391810999**, Orfax, Son of Boldor, turn 248,817, CL10, DL7. New.
5. **Gnome Blackguard 705812394**, a kobold shaman, turn 327,447, CL12, DL5. New.
6. **Elf Blackguard 886876758**, a blacklock mage, turn 496,042, CL13, DL6. New.

All runs retained raw evidence: per-shard `raw-…-N.tgz` artifacts on each Actions run hold the per-attempt
`keys.log`, `messages.log`, `state.log`, `summary.json` and save; verify shard sha256 files before use.

## What the analysis must establish

For each distinct death game:

1. **Replay from birth** on a recorder build of `608b670a` (Ubuntu 24.04 container, gcc 13.3, rustc 1.100.1,
   `LANG=C.UTF-8` — zoo #942) and match the cell's `play_sha256`.
2. **Deaths 2 and 1/3 — the CL1 wild-cat Rangers.** For 1756050355 the lead is known: at HP 1/13 next to the
   cat the #926 rule set the attack aside and lifted the heal ban, then #1194's `quaff_for_reply` refused the
   CLW (`min(HP + 20, max HP)` 13 vs modelled reply 18) and that refusal also disabled the potion in
   `borg_heal`'s "Healing Level 1"; the heal-band roll did NOT skip it (borg-cemetery PR 214's Ranger
   observation). Confirm the veto reproduces identically on the head; keep the dossier light and link the 6bac
   predecessor (`runs/2026-12-03-6bac-deaths/`, PR 214) instead of re-deriving. For 413321922 (new): the full
   chain from birth to turn 7,695 — what it carried at death (potions? launcher? ammunition?), why melee
   happened at all (Rangers start with a missile weapon; #1728 keeps ammunition before a launcher), the heal
   decisions under the cat's attacks, and whether the same `quaff_for_reply` veto (or the #909 band, or an
   empty pack) blocked a drink. Name the blocking rule from evidence, not plausibility.
3. **Deaths 4-6 — the mid-game dungeon deaths (the new territory the 500k cap opened).** For each: the fight's
   shape (what Orfax, the shaman and the blacklock mage were doing; burst pattern; projected damage), what the
   character carried at death (healing, teleport, Phase, staffs, light, identified vs not), why it stayed in
   the fight (the walk-away, fight-lost #1140 and escape rules — did they evaluate and refuse, or never fire?),
   and the decisive missed action. Say whether the three share a pattern (CL 10-13, DL 5-7, unique/caster
   burst) or are three unrelated games. Leads, not measurements (RULES 14).
4. **Play packs** for the owner: an X11 build of `608b670a`, saves per death, `./play.sh <seed> --to <turn>`
   replaying the exact game, as `~/borg-play/<name>` — for all five (four games).

## Deliverables

- A report artifact (the findings plus each death's last 50 recorded screens), linked from the case README.
- A Cemetery branch + PR `runs/<date>-<name>/` in the usual shape: the five bundles via
  `scripts/import_zoo_deaths.py --run-id <run>` (one per death cell; the three 1756050355 copies stay distinct
  cells with cross-links), dossiers, the case README with the observations, regenerated
  catalogue/aliases/statistics. Link the 1756050355 dossier to its 6bac predecessor
  (`runs/2026-12-03-6bac-deaths/`, PR 214).
- A summary comment on borg-zoo#756 with the report link, a verdict per death (known veto recurrence; new
  same-pattern lead; three mid-game leads and their shared features, if any), and anything that changes the fix
  priority — ending with the `---\n_Generated by [Claude Code](https://claude.ai/code)_.` footer. Every GitHub
  comment you post ends with that footer.

## Do not

- Do not implement or propose code changes beyond naming the blocking rules; the fix prompt for the
  `quaff_for_reply` veto already exists with the owner (`prompt-ranger-quaff-for-reply.md`, zoo session
  2026-12-04).
- Do not merge anything (Cemetery PRs are never merged; the owner decides).
- Do not re-run or rewrite any zoo results (RULES 4); you read them and replay locally under the shared heavy
  lock (`flock /tmp/angband-validation.lock …`, zoo RULES 9).

## Sixth case, added 2026-12-05 (owner hinted): the far-stairs chase death

6. **Half-Troll Blackguard 1484503304**, a wild cat, turn 780, CL1, DL1 — the #973 ff-stairs pilot's
   newly-killed cell (run [47344796667](https://github.com/diegoami/borg-zoo/actions/runs/47344796667),
   `results/reborn-p8-1745-ff-stairs-pilot/47344796667-1/`, the PR 1747 arm, small tier seed 1484503304).
   This one is not a shipped-settings death — analyse it as the chase failure mode: the `(#1745)` note
   fired at turn 721 (HP 21/21, **stairs 7 steps off**), the cat (speed +10, two claws) chased the run and
   hit every player turn — 21 → 17 → 14 → 9 → 5 → dead at 780, one step short of the stairs — and the
   chase has no attack fallback while the HP melts; the rule re-fires every think. Counter-evidence to
   carry into the analysis: the control twin (608b670a) survived the same cat to the cap in the same run,
   and the same start survives at 100k and 500k on the shipped setting toggle (#975's ship arm,
   runs 47394919845 and 47446000657 — alive at CL13 by the 500k cap), so the death measures the far-stairs
   chase path, not the shipped configuration.
