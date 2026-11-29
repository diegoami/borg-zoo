"""Summarize the retained, verified shopping pilot without replaying the games."""
import json
from pathlib import Path
import re
import sys


def rows(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def summarize(path):
    cell = path.parent
    state_rows = list(rows(path))
    first, last = state_rows[0], state_rows[-1]
    endpoint = json.loads((cell / "summary.json").read_text())
    assert endpoint["stop_reason"] == "depth"
    messages = (cell / "messages.log").read_text().splitlines()
    engine = (cell / "state.log").read_text().splitlines()
    before_exit = [line for line in engine if re.search(r' d0/\d+ ', line)]
    gold = int(re.search(r'\bau(\d+)', before_exit[-1])[1])
    plan = None
    if (cell / "plan.jsonl").is_file():
        for item in rows(cell / "plan.jsonl"):
            plan = item
    print("CELL",cell.parent.name,cell.name,"wallet",first["gold"],gold,"last_snapshot_gold",last["gold"])
    print("KIT",json.dumps({k:last.get(k) for k in ("pack","equip","home","quiver")},separators=(",",":")))
    print("OPENPACK",first["pack"])
    print("OFFERS",json.dumps(last["shops"],separators=(",",":")))
    print("DECISION", None if plan is None else {k:plan.get(k) for k in ("paction","act","limits","caps","trip","unmet","guard")})
    print("PURCHASES",[(r["item"],r["gold_spent"]) for r in rows(cell/"town-transactions.jsonl")])
    notes=[s for s in messages if re.search(r'departure room|gate wants|overload|shortage|enough recall|town.*leave|entering dungeon|leaving town|blocked|could not|refused|You drop |You had |You have no more ',s,re.I)]
    print("NOTES",notes[-24:])
    print("END")

for path in sorted(Path(sys.argv[1]).rglob("town-state.jsonl")):
    summarize(path)
