"""Prepare a wallet variant of a pinned Angband 4.2.6 native town save.

Layout follows savefile.c and wr_player/rd_player in the vendored
574b618c engine. Native load receipts must still qualify the fixture.
"""

import argparse
import hashlib
import json
import struct
from pathlib import Path

MAGIC = b'SaveVNLA'
BLOCK = struct.Struct('<16sIII')
U16 = struct.Struct('<H')
U32 = struct.Struct('<I')
MAX_GOLD = 100_000_000


def blocks(data):
    if not data.startswith(MAGIC):
        raise ValueError('expected an Angband SaveVNLA file')
    offset = len(MAGIC)
    result = {}
    while offset < len(data):
        if len(data) - offset < BLOCK.size:
            raise ValueError('truncated save block header')
        raw_name, version, size, checksum = BLOCK.unpack_from(data, offset)
        name = raw_name.split(b'\0', 1)[0]
        start = offset + BLOCK.size
        end = start + size
        next_block = start + ((size + 3) & ~3)
        if not name or name in result or next_block > len(data):
            raise ValueError('invalid or repeated save block')
        if sum(data[start:end]) & 0xffffffff != checksum:
            raise ValueError(f'invalid checksum for {name!r}')
        result[name] = (version, offset, start, end)
        offset = next_block
    return result


def block_v1(index, name):
    if name not in index or index[name][0] != 1:
        raise ValueError(f'expected v1 {name!r} block')
    return index[name][1:]


def skip_string(data, offset):
    try:
        return data.index(0, offset) + 1
    except ValueError as exc:
        raise ValueError('unterminated player string') from exc


def player_wallet(data):
    """Return the wallet offset and character level in the v1 player block."""
    offset = 0
    for _ in range(6):  # name, cause, history, race, shape, class
        offset = skip_string(data, offset)
    offset += 9  # name suffix, hitdie, expfact, age, height, weight
    if data[offset:offset + 1] != b'\x05':
        raise ValueError('expected five player stats')
    offset += 1 + 4 * 5 * 2 + 10  # stat arrays and birth height, weight, padding, gold
    offset = skip_string(data, offset)
    slots, = U16.unpack_from(data, offset)
    if not 1 <= slots <= 64:
        raise ValueError('invalid body slot count')
    offset += U16.size
    for _ in range(slots):
        offset = skip_string(data, offset + U16.size)
    if U32.unpack_from(data, offset)[0] != 0:
        raise ValueError('unexpected player padding')
    wallet = offset + U32.size
    # au, max_exp, exp, exp_frac, then lev.
    level, = U16.unpack_from(data, wallet + 14)
    if not 1 <= level <= 50:
        raise ValueError('invalid player level')
    return wallet, level


def wallet_variant(data, *, gold, level):
    if type(gold) is not int or not 0 <= gold <= MAX_GOLD:
        raise ValueError(f'gold must be an integer from 0 to {MAX_GOLD:,}')
    index = blocks(data)
    _, dungeon, dungeon_end = block_v1(index, b'dungeon')
    if dungeon_end - dungeon <= 9 or U16.unpack_from(data, dungeon)[0] != 0:
        raise ValueError('expected a living character saved in town')
    header, player, end = block_v1(index, b'player')
    try:
        offset, actual_level = player_wallet(data[player:end])
    except struct.error as exc:
        raise ValueError('truncated v1 player block') from exc
    if actual_level != level:
        raise ValueError(f'expected CL{level}, save holds CL{actual_level}')
    old_gold, = U32.unpack_from(data, player + offset)
    if old_gold > MAX_GOLD:
        raise ValueError('unexpected wallet in source save')
    modified = bytearray(data)
    U32.pack_into(modified, player + offset, gold)
    U32.pack_into(modified, header + 24, sum(modified[player:end]) & 0xffffffff)
    return bytes(modified), old_gold


def prepare(save, out, *, expected_sha256, gold, level):
    original = Path(save).read_bytes()
    if hashlib.sha256(original).hexdigest() != expected_sha256:
        raise ValueError('source save does not match its pinned SHA-256')
    changed, old_gold = wallet_variant(original, gold=gold, level=level)
    with Path(out).open('xb') as stream:
        stream.write(changed)
    return {'source_sha256': expected_sha256, 'fixture_sha256': hashlib.sha256(changed).hexdigest(),
            'character_level': level, 'depth': 0, 'source_gold': old_gold, 'starting_gold': gold}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--save', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--level', type=int, required=True)
    parser.add_argument('--gold', type=int, required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.save, args.out, expected_sha256=args.sha256, gold=args.gold, level=args.level)))


if __name__ == '__main__':
    main()
