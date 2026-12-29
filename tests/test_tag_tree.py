import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from discord_hvz.utilities import generate_tag_tree


def make_game(records):
    tags = [SimpleNamespace(tagger_id=a, tagged_id=b, revoked_tag=revoked)
            for a, b, revoked in records]
    members = {i: SimpleNamespace(id=i, faction='zombie', oz=False, is_guest=False)
               for a, b, _ in records for i in (a, b)}
    db = Mock()
    db.get_table.side_effect = {'members': list(members.values()), 'tags': tags}.__getitem__
    db.get_member.side_effect = members.__getitem__

    def get_rows(table, column, value, exclusion_column_name, exclusion_value):
        rows = [tag for tag in tags if getattr(tag, column) == value
                and getattr(tag, exclusion_column_name) != exclusion_value]
        if not rows:
            raise ValueError('no tags')
        return rows

    db.get_rows.side_effect = get_rows
    return db, Mock(db=db)


class TagTreeTests(unittest.TestCase):
    def test_repeated_player_and_descendants_appear_once_across_roots(self):
        db, bot = make_game([(1, 3, False), (2, 3, False), (3, 4, False), (4, 5, False)])
        for _ in range(2):
            tree = generate_tag_tree(db, bot)
            for player_id in range(1, 6):
                self.assertEqual(tree.count(f'<@{player_id}>'), 1)
            self.assertIn('<@1>, 1 tag', tree)
            self.assertIn('<@2>, 1 tag', tree)
            self.assertEqual(tree.count('(1 already in tree)'), 1)
            self.assertNotIn('cycle', tree)

    def test_repeat_by_same_tagger_keeps_tag_count_and_branch_end(self):
        db, bot = make_game([(1, 2, False), (1, 3, False), (1, 2, False)])
        tree = generate_tag_tree(db, bot)
        self.assertIn('<@1>, 3 tags', tree)
        self.assertIn('(1 already in tree)', tree)
        self.assertEqual(tree.count('<@2>'), 1)
        self.assertTrue(tree.endswith('└──`<@3>'))

    def test_revoked_tag_does_not_claim_the_player(self):
        db, bot = make_game([(1, 3, True), (2, 3, False)])
        tree = generate_tag_tree(db, bot)
        self.assertIn('<@2>, 1 tag:\n`└──`<@3>', tree)
        self.assertNotIn('<@1>,', tree)

    def test_cycle_is_still_reported(self):
        db, bot = make_game([(1, 2, False), (2, 3, False), (3, 2, False)])
        tree = generate_tag_tree(db, bot)
        self.assertIn('cycle in tag records', tree)
        self.assertEqual(tree.count('<@2>'), 1)
