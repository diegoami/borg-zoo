import unittest

from zoo.scenarios import supports_character_build


class CharacterBuildSupportTest(unittest.TestCase):
    def test_new_manifest_qualifies_exact_character_pairs(self):
        support = {'maximum_level': 30, 'race_idx': 0, 'class_idx': 0, 'identities': [
            {'race_idx': 0, 'class_idx': 0},
            {'race_idx': 0, 'class_idx': 4},
            {'race_idx': 0, 'class_idx': 7},
            {'race_idx': 1, 'class_idx': 0},
        ]}
        for race, cls in ((0, 0), (0, 4), (0, 7), (1, 0)):
            self.assertTrue(supports_character_build(support, race, cls, 30))
        self.assertFalse(supports_character_build(support, 1, 7, 30))
        self.assertFalse(supports_character_build(support, 1, 0, 31))

    def test_legacy_manifest_keeps_its_exact_identity_and_limit(self):
        support = {'race_idx': 0, 'class_idx': 0, 'maximum_level': 15}
        self.assertTrue(supports_character_build(support, 0, 0, 15))
        self.assertFalse(supports_character_build(support, 0, 0, 30))
        self.assertFalse(supports_character_build(support, 0, 7, 15))
