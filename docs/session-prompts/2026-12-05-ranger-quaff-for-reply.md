# Task prompt: the quaff_for_reply veto at lethal HP (Ranger 1756050355)

Repository: diegoami/borg-reborn-rs, branch track-p.
Handed to a separate session by the owner (zoo session, 2026-12-04). The owner files the issue; this prompt is the issue text plus the task.

## Suggested issue title

`A CLW in hand at HP 1/13, allowed by #926, is vetoed by quaff_for_reply (13 < 18), which also turns the potion off inside borg_heal: the Borg dies with 3 Cure Light Wounds undrunk (Ranger 1756050355)`

## Issue body

**The death.** Gnome Ranger 1756050355, a wild cat, CL1, DL1, turn 1,728 — one of the two deaths of zoo run
47122368367 (the 6bac5b6f full block, borg-zoo#756). Same start survives on d6a9412c; the divergence is PR #1735
(#1732, take the up staircase underfoot), with `explore_mixed_not_in_stair_scum` 0 reproducing the d6a9412c game
key for key (see the 6bac death report, borg-cemetery PR 214, `runs/2026-12-03-6bac-deaths/README.md`).

**The mechanism** (from the cemetery dossier D-cc1647c9, messages.log plus an instrumented rebuild that kept the
keys):

- At HP 1/13 next to the cat (turn 1,718) the #926 rule set the attack aside ("the cure decides") and lifted the
  heal ban. That part is right.
- The combat-heal rule (#1194, `quaff_for_reply`) then refused the potion: it drinks only when
  `min(HP + 20, max HP)` exceeds the modelled monster reply — here 13 against 18. Its refusal also turns the
  potion off in `borg_heal`'s "Healing Level 1", so no other path drinks it either.
- The heal-band roll was instrumented and did NOT skip the heal (band roll 45, adjusted 20, band 6 skips below
  1). #909's band mechanism is not what blocked this drink.
- The Borg took one step toward a staircase 2 steps away and died to the next claw, carrying 3 Potions of Cure
  Light Wounds.

**The defect.** `quaff_for_reply` models a trade of blows: it is the right gate while the Borg means to stay in
melee. Once #926 has set the attack aside ("the cure decides"), the reply model is answering a question the Borg
is no longer asking, and its refusal propagates into `borg_heal` as "this potion is not drinkable" at HP 1/13
with the cheapest cure in the pack. Nearest existing issues, both different mechanisms: #909 (band roll when
danger reaches max HP), #927 (attack on sight before every cure), #1000 (unidentified cure not known).

## The task

1. Reproduce Ranger 1756050355 from birth on a build of `6bac5b6f` (or the current track-p head with
   `explore_mixed_not_in_stair_scum` 0 to reach the same game) and confirm the refusal chain in a debug trace:
   #926 lifts the ban, `quaff_for_reply` refuses at 13 vs 18, `borg_heal` Healing Level 1 then skips the potion.
2. Fix it. Direction to evaluate (owner decides the shape): when the #926 cure gate is active, a potion that
   `quaff_for_reply` would refuse must still be drinkable in `borg_heal` if it is the cheapest cure that keeps
   the Borg alive this round; the reply model keeps vetoing cures only while the Borg stays in the fight.
3. Ship it in the same PR (RULES 28): no new switch is wanted if the existing gate is corrected in place; if a
   new parameter is unavoidable, it ships on in `harness/pborg.yaml`.
4. The zoo measures afterwards: the ticket names no world yet; if the fix adds a switch, the zoo needs a world
   where a lethal-HP-at-melee-with-cure-in-hand situation is frequent plus the normal world (zoo RULES 21) —
   propose one in the PR, or say why the normal world suffices.

Evidence paths: borg-cemetery PR 214 branch `runs/2026-12-03-6bac-deaths` (README and dossier
`deaths/D-cc1647c9af35aca97f952e11c818e23bbfddf7a351c167bb4e64615f87b1e109`); zoo issue #756 comment 7381711418
(the full-block read). Replay environment: rustc 1.100.1, LANG=C.UTF-8 (zoo #942).
