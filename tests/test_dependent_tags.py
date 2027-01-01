import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from discord_hvz import commands


def _make_member(member_id, name, *, oz=False):
    return SimpleNamespace(id=member_id, name=name, oz=oz, is_guest=False, faction='human')


def _make_tag(tag_id, tagger_id, tagged_id, minutes, *, revoked=False):
    base = datetime(2026, 9, 1, 12, 0, 0)
    return SimpleNamespace(
        tag_id=tag_id,
        tagger_id=tagger_id,
        tagged_id=tagged_id,
        tag_time=base + timedelta(minutes=minutes),
        revoked_tag=revoked,
    )


class FakeDb:
    def __init__(self, members, tags):
        self.members = {m.id: m for m in members}
        self.tags = list(tags)

    def get_member(self, member_id):
        if member_id not in self.members:
            raise ValueError(f'Unknown member {member_id}')
        return self.members[member_id]

    def get_tag(self, tag_id):
        for tag in self.tags:
            if tag.tag_id == tag_id:
                return tag
        raise ValueError(f'Unknown tag {tag_id}')

    def get_table(self, name):
        if name == 'tags':
            return list(self.tags)
        if name == 'members':
            return list(self.members.values())
        return []

    def edit_row(self, table, search_col, search_val, target_col, target_val):
        if table == 'tags' and search_col == 'tag_id':
            setattr(self.get_tag(search_val), target_col, target_val)

    def delete_row(self, table, search_col, search_val):
        if table == 'tags' and search_col == 'tag_id':
            before = len(self.tags)
            self.tags = [t for t in self.tags if t.tag_id != search_val]
            if len(self.tags) == before:
                raise ValueError(f'No tag {search_val}')


class DependentTagsTests(unittest.IsolatedAsyncioTestCase):
    def _make_cog(self, members, tags):
        db = FakeDb(members, tags)
        bot = SimpleNamespace(
            db=db,
            dispatch=Mock(),
            get_member=lambda uid: SimpleNamespace(id=uid),
        )
        cog = commands.AdminCommandsCog.__new__(commands.AdminCommandsCog)
        cog.bot = bot
        return cog, bot, db

    def test_transitive_chain_and_ignores_already_revoked(self):
        members = [
            _make_member(1, 'OZ', oz=True),
            _make_member(2, 'Alice'),
            _make_member(3, 'Bob'),
            _make_member(4, 'Carol'),
        ]
        tags = [
            _make_tag(1, 1, 2, 10),
            _make_tag(2, 2, 3, 20),
            _make_tag(3, 3, 4, 30),
            _make_tag(4, 2, 4, 25, revoked=True),
        ]
        db = FakeDb(members, tags)
        deps = commands.find_dependent_tags(db, tags[0])
        self.assertEqual([t.tag_id for t in deps], [2, 3])

    def test_respects_earlier_remaining_infection_and_flags_prior_tags(self):
        members = [
            _make_member(1, 'OZ1', oz=True),
            _make_member(2, 'OZ2', oz=True),
            _make_member(3, 'Alice'),
            _make_member(4, 'Bob'),
            _make_member(5, 'Carol'),
        ]
        tags = [
            _make_tag(1, 1, 3, 10),  # revoked
            _make_tag(2, 3, 4, 15),  # before backup tag -> dependent
            _make_tag(3, 2, 3, 20),  # backup infection
            _make_tag(4, 3, 5, 25),  # after backup tag -> still valid
        ]
        db = FakeDb(members, tags)
        deps = commands.find_dependent_tags(db, tags[0])
        self.assertEqual([t.tag_id for t in deps], [2])

    def test_oz_has_no_dependent_tags(self):
        members = [_make_member(1, 'OZ', oz=True), _make_member(2, 'Bob')]
        tags = [_make_tag(1, 2, 1, 10), _make_tag(2, 1, 2, 20)]
        db = FakeDb(members, tags)
        self.assertEqual(commands.find_dependent_tags(db, tags[0]), [])

    def test_retag_cycle_terminates_and_finds_downstream_tag(self):
        members = [
            _make_member(1, 'OZ', oz=True),
            _make_member(2, 'Alice'),
            _make_member(3, 'Bob'),
            _make_member(4, 'Carol'),
        ]
        tags = [
            _make_tag(1, 1, 2, 10),  # revoked
            _make_tag(2, 2, 3, 20),  # dependent
            _make_tag(3, 3, 2, 30),  # cycle back to Alice -> dependent
            _make_tag(4, 2, 4, 40),  # now dependent once tag 3 is invalidated
        ]
        db = FakeDb(members, tags)
        deps = commands.find_dependent_tags(db, tags[0])
        self.assertEqual([t.tag_id for t in deps], [2, 3, 4])

    def test_no_dependents_produces_empty_warning(self):
        bot = SimpleNamespace(db=FakeDb([], []), get_member=lambda _uid: None)
        self.assertEqual(commands.format_dependent_tags_warning(bot, []), '')

    async def test_tag_revoke_alerts_on_dependent_tags(self):
        members = [
            _make_member(1, 'OZ', oz=True),
            _make_member(2, 'Alice'),
            _make_member(3, 'Bob'),
        ]
        tags = [_make_tag(1, 1, 2, 10), _make_tag(2, 2, 3, 20)]
        cog, _bot, db = self._make_cog(members, tags)
        ctx = SimpleNamespace(respond=AsyncMock())

        with patch.object(commands, 'sync_faction', new=AsyncMock(return_value='human')):
            await cog.tag_revoke.callback(cog, ctx, 1)

        self.assertTrue(db.get_tag(1).revoked_tag)
        response = ctx.respond.call_args.args[0]
        self.assertIn('Tag 1 revoked.', response)
        self.assertIn('Warning: 1 active dependent tag may be affected:', response)
        self.assertIn('Tag 2: <@2> tagged <@3>', response)

    async def test_tag_delete_alerts_on_dependent_tags(self):
        members = [
            _make_member(1, 'OZ', oz=True),
            _make_member(2, 'Alice'),
            _make_member(3, 'Bob'),
            _make_member(4, 'Carol'),
        ]
        tags = [
            _make_tag(1, 1, 2, 10),
            _make_tag(2, 2, 3, 20),
            _make_tag(3, 3, 4, 30),
        ]
        cog, _bot, db = self._make_cog(members, tags)
        ctx = SimpleNamespace(respond=AsyncMock())

        with patch.object(commands, 'sync_faction', new=AsyncMock(return_value='human')):
            await cog.tag_delete.callback(cog, ctx, 1)

        self.assertEqual([t.tag_id for t in db.tags], [2, 3])
        response = ctx.respond.call_args.args[0]
        self.assertIn('Tag 1 deleted.', response)
        self.assertIn('Warning: 2 active dependent tags may be affected:', response)
        self.assertIn('Tag 2: <@2> tagged <@3>', response)
        self.assertIn('Tag 3: <@3> tagged <@4>', response)

    async def test_tag_revoke_without_dependents_has_no_warning(self):
        members = [_make_member(1, 'OZ', oz=True), _make_member(2, 'Alice')]
        tags = [_make_tag(1, 1, 2, 10)]
        cog, _bot, _db = self._make_cog(members, tags)
        ctx = SimpleNamespace(respond=AsyncMock())

        with patch.object(commands, 'sync_faction', new=AsyncMock(return_value='human')):
            await cog.tag_revoke.callback(cog, ctx, 1)

        response = ctx.respond.call_args.args[0]
        self.assertIn('Tag 1 revoked.', response)
        self.assertNotIn('Warning:', response)

    async def test_tag_revoke_truncates_long_warnings(self):
        members = [_make_member(i, f'P{i}') for i in range(1, 120)]
        tags = [_make_tag(1, 1, 2, 0)] + [_make_tag(i, 2, i, i) for i in range(3, 120)]
        cog, _bot, _db = self._make_cog(members, tags)
        ctx = SimpleNamespace(respond=AsyncMock())

        with patch.object(commands, 'sync_faction', new=AsyncMock(return_value='human')):
            await cog.tag_revoke.callback(cog, ctx, 1)

        response = ctx.respond.call_args.args[0]
        self.assertLessEqual(len(response), commands.DISCORD_MESSAGE_MAX_LENGTH)
        self.assertIn('Warning:', response)


if __name__ == '__main__':
    unittest.main()
