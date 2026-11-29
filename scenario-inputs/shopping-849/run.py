"""Play a bounded town visit per fixture and retain decision and native transaction logs."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import yaml

from zoo import town


def replace_once(text, pattern, replacement):
    text, replacements = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if replacements != 1:
        raise ValueError(f"Expected one match for {pattern}, found {replacements}")
    return text


def fixture(source, case):
    text = (source / "engine/tests/fixtures" / (case["fixture"] + ".build")).read_text()
    text = replace_once(text, r"^(vitals:\d+:)\d+", lambda m: m[1] + str(case["gold"]))
    if "str" in case:
        text = replace_once(text, r"^stats:\d+:", f"stats:{case['str']}:")
    if "ccw" in case:
        text = replace_once(text, r"^item:26:10:\d+:", f"item:26:10:{case['ccw']}:")
    return text


def play(source, output, plan, case, arm):
    cell = output / case["name"] / arm
    cell.mkdir(parents=True)
    paths = {name: cell / name for name in ("user", "save", "archive", "panic", "scores")}
    for path in paths.values():
        path.mkdir()
    text = fixture(source, case)
    (cell / "start.build").write_text(text)
    race, cls, _ = re.search(r"^identity:(\d+):(\d+):(\d+)$", text, re.M).groups()
    config = (source / "harness/pborg.yaml").read_text()
    if arm == "historical":
        config = replace_once(config, "^borg_town_plan: 1$", "borg_town_plan: 0")
    (paths["user"] / "pborg.yaml").write_text(config)
    shutil.copy(source / "harness/scary_monsters.txt", paths["user"])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BORG_", "BORGH_", "PBORG_"))}
    env.update(BORG_CORE="borg-rs", BORG_RUN_DIR=str(cell), BORGH_TEST_JUNK_CONSUMABLES="town",
               BORG_TOWN_PLAN_RECORD=str(cell / "plan.jsonl"), BORG_TOWN_STATE=str(cell / "town-state.jsonl"))
    if case.get("without"):
        env["BORGH_TEST_STORE_WITHOUT"] = case["without"]
    game = source / "build/rust-test/game/angband"
    args = [str(game), "-mborgh", "-n", *(f"-d{k}={p}" for k, p in paths.items()),
            "--", "-seed", str(plan["seed"]), "-race", race, "-class", cls, "-menu-letters",
            "-start-build", str(cell / "start.build"), "-keys", str(plan["keys"]), "-depth", "1",
            "-msglog", str(cell / "messages.log"), "-statelog", str(cell / "state.log"),
            "-summary", str(cell / "summary.json"), "-keylog", str(cell / "keys.log")]
    with (cell / "engine.log").open("w") as log:
        subprocess.run(args, cwd=game.parent, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=150, check=True)
    town.collect(cell)
    with (cell / "town-state.jsonl").open() as snapshots:
        first = json.loads(next(snapshots))
    if first["gold"] != case["gold"] or not any(stock for _, stock in first["shops"]):
        raise ValueError("No opening stock, or the observed wallet differs")
    facts = {k: first[k] for k in ("gold", "shops", "pack", "equip")}
    return {"opening": hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest(),
            "fixture": hashlib.sha256(text.encode()).hexdigest(),
            "outcome": json.loads((cell / "summary.json").read_text())["stop_reason"]}


def main():
    source, output, specimen = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3]
    plan = yaml.safe_load(Path(__file__).with_name("cases.yaml").read_text())
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=source).strip() != plan["specimens"][specimen]:
        raise ValueError("Unexpected specimen checkout")
    output.mkdir(parents=True)
    shutil.copy(source / "build/rust-test/BUILD_ID", output)
    result = {}
    for case in plan["cases"]:
        result[case["name"]] = {}
        for arm in (("post", "historical") if specimen == "post" else ("parent",)):
            try:
                row = play(source, output, plan, case, arm)
            except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
                row = {"error": repr(exc)}
            result[case["name"]][arm] = row
    (output / "observations.json").write_text(json.dumps(result, indent=2))
    if any("error" in row for arms in result.values() for row in arms.values()):
        raise SystemExit("One or more cells failed qualification; inspect retained logs.")


if __name__ == "__main__":
    main()
