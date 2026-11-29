import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from zoo.town_start import prepare, wallet_variant


def save_block(name, data):
    return (struct.pack('<16sIII', name, 1, len(data), sum(data))
            + data + bytes(-len(data) % 4))


def native_save(*, depth=0, level=10, gold=1200):
    names = b'Borg\0\0history\0Human\0Normal\0Warrior\0'
    player = (names + bytes(9) + b'\x05' + bytes(50) + b'body\0'
              + struct.pack('<HH', 1, 1) + b'weapon\0'
              + struct.pack('<IIIIHH', 0, gold, 300, 300, 0, level))
    return (b'SaveVNLA' + save_block(b'player', player)
            + save_block(b'dungeon', struct.pack('<H', depth) + bytes(12))
            + save_block(b'gear', b'example gear and stores'))


class TownStartTest(unittest.TestCase):
    def test_wallet_edit_roundtrips_all_original_bytes(self):
        data = native_save()
        richer, before = wallet_variant(data, gold=2000, level=10)
        self.assertEqual(before, 1200)
        restored, old = wallet_variant(richer, gold=before, level=10)
        self.assertEqual(old, 2000)
        self.assertEqual(restored, data)

    def test_refuses_wrong_level_dungeon_and_corrupt_save(self):
        cases = [(native_save(level=5), 'CL10'), (native_save(depth=1), 'town'),
                 (native_save()[:-4], 'invalid')]
        for data, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                wallet_variant(data, gold=2000, level=10)

    def test_pins_source_and_keeps_existing_output(self):
        data = native_save()
        with tempfile.TemporaryDirectory() as directory:
            save, out = (Path(directory) / n for n in ('original.save','next.save'))
            save.write_bytes(data)
            with self.assertRaisesRegex(ValueError, 'pinned SHA-256'):
                prepare(save, out, expected_sha256='wrong', gold=2000, level=10)
            self.assertFalse(out.exists())
            digest = hashlib.sha256(data).hexdigest()
            receipt = prepare(save, out, expected_sha256=digest, gold=2000, level=10)
            self.assertEqual(receipt['source_gold'], 1200)
            self.assertEqual(receipt['starting_gold'], 2000)
            self.assertEqual(save.read_bytes(), data)
            with self.assertRaises(FileExistsError):
                prepare(save, out, expected_sha256=digest, gold=1000, level=10)
