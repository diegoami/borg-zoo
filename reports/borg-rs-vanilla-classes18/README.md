# Borg-rs and upstream C Borg on classes-18

The Zoo pilot widens the [Borg-rs #114](https://github.com/diegoami/borg-rs/pull/114)
vanilla smoke check to 18 fresh starts, two per class. All three arms ran locally
through the Zoo's `borg-rs` adapter using the frozen
[`classes-18`](../../catalogue/suites.json) assignments and an exact cap of
100,000 engine turns. The first two arms used the same upstream C binary.
The third used the Rust build from the same prepared engine and data.

The pilot pins Borg-rs at `a4ccd0db06a35f680074a6a0218f1c5ab18285bf`,
upstream Angband at `c14fa18b0c94c29904ce834f243a5d2af1152935`, and the
Zoo adapter and catalogue at `207efe2eddf6ea6fb6bf487dd87f08333222d502`.
Both builds used upstream's `borg.txt` with the assigned respawn race and
class, cheat death off, and winner respawn off. Munchkin, lunal and self-lunal
were off. The gate verified byte-identical engine objects and zero linked
C Borg objects in the Rust binary before the Zoo run.

## Results

All 54 attempts ended at the turn cap or in death with verified settings. The C repeat matched the first C run on all 18 starts. Rust matched C on all checked fields on **3 of 18** starts. On 13 starts the keypresses, messages and state diverged. On two more starts the messages differed while keypresses, state and deterministic summaries matched.

The earliest key divergence was at turn **151** on Human Necromancer `300036923`. C issued `*` after logging attack type 38 (score 7). Rust issued `+` after logging attack type 1 (score 1). The report records the two observed decisions and their context.

| Seed | Birth | C outcome | Rust outcome | First C/Rust key difference |
| ---: | --- | --- | --- | ---: |
| `1085222502` | Human Warrior | Death | Cap | 23,559 |
| `1548306106` | Human Mage | Cap | Death | 50,886 |
| `102023799` | Human Druid | Death | Cap | 30,302 |
| `1569794094` | Human Priest | Death | Death | 20,327 |
| `300036923` | Human Necromancer | Death | Cap | 151 |
| `766958386` | Human Paladin | Cap | Cap | Messages only |
| `1502695781` | Human Rogue | Cap | Death | 33,713 |
| `226104090` | Human Ranger | Death | Death | Match |
| `1472012981` | Human Blackguard | Cap | Cap | 61,071 |
| `1019921749` | Half-Elf Warrior | Cap | Cap | 51,427 |
| `801785300` | Half-Elf Mage | Death | Death | Match |
| `934061548` | Half-Elf Druid | Death | Death | Match |
| `592068863` | Half-Elf Priest | Cap | Cap | 19,435 |
| `1574344917` | Half-Elf Necromancer | Cap | Cap | 2,864 |
| `661409606` | Half-Elf Paladin | Cap | Cap | 65,918 |
| `1381972077` | Half-Elf Rogue | Cap | Cap | 31,845 |
| `1739161339` | Half-Elf Ranger | Death | Death | Messages only |
| `888896726` | Half-Elf Blackguard | Cap | Cap | 59,848 |

C recorded eight deaths and reached at most dungeon depth 4 and character
level 7. Rust recorded seven deaths and reached at most dungeon depth 3
and character level 8. The wider pilot failed the parity gate.

## Evidence and reproduction

[Comparison receipt](comparison.json) records every seed, arm and outcome,
the first difference for each stream, and the retained file hashes.
[Comparator output](diff.log) contains the first divergent context and summary
differences. [Raw evidence](evidence.tar.gz) contains the key, message and
state logs, summaries, configurations and stderr for all 54 attempts.
Verify the archive with `sha256sum -c evidence.sha256` in this directory.

With Python 3.11 or newer and the
[Borg-rs harness build prerequisites](https://github.com/diegoami/borg-rs/blob/a4ccd0db06a35f680074a6a0218f1c5ab18285bf/docs/ANGBAND-REFERENCE.md)
installed, check out the pinned revisions above. Run Borg-rs's
`harness/vanilla/check.sh /tmp/borg-rs-vanilla-gate` from its checkout. Copy
[this driver](run.py) outside the Zoo checkout and run from the pinned Zoo
checkout with fresh output paths.

```sh
PYTHONPATH=. python3 /tmp/vanilla-classes18.py /tmp/borg-rs-vanilla-gate /tmp/vanilla-classes18
```

The driver uses the Zoo for character assignment, configuration, execution
and outcome classification. It uses Borg-rs's comparator to check each pair's
raw keypresses, messages, game state and deterministic summary fields. This
was a local parity diagnostic. The Zoo's catalogue, dashboard and
append-only workflow results are independent of this report.
