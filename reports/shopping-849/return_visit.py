"""Read the first town departure of the qualified DL10 donor on the merged build."""
from pathlib import Path
import hashlib
import json
import re
import sys

from zoo import town

def json_lines(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)

def donor(root):
    save, = root.rglob("donor/arrival.save")
    ledger, = root.rglob("cells.jsonl")
    rows = list(json_lines(ledger))
    assert rows and all(r["status"] == 0 and r["fixture_sha256"] == hashlib.sha256(save.read_bytes()).hexdigest() for r in rows)
    return save

def read(out):
    states = []
    for line in (out/"state.log").read_text().splitlines():
        m = re.match(r'^(\d+) \S+ d(\d+)/(\d+) .*?\bau(\d+)\b.*?\blv(\d+)\b',line)
        if m:
            states.append(tuple(map(int,m.groups())))
    assert states and states[0][1:] == (0,10,1641,15), states[:1]
    departure = next((s for s in states if s[1]>0), None)
    print("ENGINE",states[0],departure)
    if not departure:
        print("No observed departure");return
    cutoff = departure[0]
    data = [r for r in json_lines(out/"town-state.jsonl") if r["turn"]<cutoff]
    for label,row in (("opening",data[0]),("last_town",data[-1])):
        print(label,{k:row.get(k) for k in ("turn","gold","pack","equip","home","shops")})
    town.collect(out)
    print("RECEIPTS",[r["native_receipt"] for r in json_lines(out/"town-transactions.jsonl") if r["game_turn"]<cutoff])
    for line in (out/"messages.log").read_text().splitlines():
        if re.search("departure room|gate wants|not enough recall|recalling into dungeon|town visit|shop visit|leaving town|no action|could not", line, re.I):
            if int(line.split()[1])<cutoff: print(line)
    for r in reversed(list(json_lines(out/"plan.jsonl"))):
        if r.get("gturn",r["turn"])<cutoff:
            print("LAST PLAN",{k:r.get(k) for k in ("paction","act","limits","unmet","guard")})
            break

if sys.argv[1]=="donor":
    print(donor(Path(sys.argv[2])).resolve())
else:
    read(Path(sys.argv[2]))
