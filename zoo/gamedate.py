"""A fixed calendar date for native C games (borg-zoo#1033).

The C game asks the system clock which monsters are in season: from 24 to 26
December "red-hatted elves" fill the town and kill new characters. An
experiment with `game_date: YYYY-MM-DD` gives every one of its games noon UTC
on that day instead. The game and the Borg are not changed.

Each game reports the date it saw. A cell without that report, or with another
date, is a config_error and never counts as a played game.
"""
import datetime
import os
import re
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / 'toolkit/native/game-date.c'
RECEIPT = re.compile(r'^ZOO_GAME_DATE (\d{4}-\d{2}-\d{2})\r?$', re.M)


def parse(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError(f'game_date must be a quoted YYYY-MM-DD date, not {value!r}')
    return datetime.date.fromisoformat(value)


def timestamp(value):
    noon = datetime.datetime.combine(parse(value), datetime.time(12), datetime.timezone.utc)
    return int(noon.timestamp())


def install(value, directory):
    """Build the clock library and set it for the games this process starts."""
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    library = directory / 'game-date.so'
    subprocess.run(['cc', '-shared', '-fPIC', '-O1', '-Wall', '-Werror', '-o', str(library), str(SOURCE), '-ldl'],
                   check=True)
    os.environ['ZOO_GAME_TIME'] = str(timestamp(value))
    os.environ['LD_PRELOAD'] = ':'.join(filter(None, [str(library), os.environ.get('LD_PRELOAD')]))
    return library


def problem(value, terminal_text):
    """Why this game did not play on `value`, or None."""
    seen = set(RECEIPT.findall(terminal_text))
    if seen == {value}:
        return None
    return f'game_date {value} not in effect: the game reported {", ".join(sorted(seen)) or "no date"}'
