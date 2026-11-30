import copy
import unittest
from unittest.mock import patch

from bridge import BridgeError, Notion
from cloud.engine import CloudBridge
from cloud.storage import Dropbox
from mock_notion import FakeNotion
from test_cloud import MemoryDropbox, MemoryStore, PARENT


class DeletionNotion(FakeNotion):
    def __init__(self):
        super().__init__()
        self.deleted = set()
        self.inaccessible = set()
        self.moved = set()

    def children(self, parent):
        return [pid for pid in self.pages if pid not in self.deleted | self.inaccessible | self.moved]

    def is_trashed(self, pid):
        if pid in self.inaccessible:
            raise BridgeError('Notion HTTP 404')
        return pid in self.deleted

    def get(self, pid):
        if pid in self.deleted:
            raise BridgeError('Notion page is trashed')
        return super().get(pid)


class TrashDropbox(MemoryDropbox, Dropbox):
    def __init__(self):
        super().__init__()
        self.moves = 0
        self.lose_reply = False
        self.fail_before_move = False

    def list_notes(self):
        return [entry for entry in super().list_notes() if self.in_scope(entry['path_display'])]

    def ensure_parent(self, path):
        pass

    def request(self, route, data):
        if route == 'files/get_metadata':
            if data['path'] not in self.files:
                raise BridgeError('File unavailable')
            return copy.deepcopy(self.files[data['path']][0])
        if route == 'files/move_v2':
            if self.fail_before_move:
                raise BridgeError('Interrupted before move')
            fid = data['from_path']
            if any(e['path_display'].lower() == data['to_path'].lower() for e, _ in self.files.values()):
                raise BridgeError('Destination exists')
            entry, raw = self.files[fid]
            self.moves += 1
            moved = {**entry, 'path_display': data['to_path']}
            self.files[fid] = moved, raw
            if self.lose_reply:
                self.lose_reply = False
                raise BridgeError('Move response lost')
            return {'metadata': copy.deepcopy(moved)}
        raise AssertionError(route)


class DeletionTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.notion = DeletionNotion()
        self.dropbox = TrashDropbox()
        self.pid = self.notion.create(PARENT, 'Example', 'Original content')
        self.run_sync()
        self.fid = next(iter(self.store.state['notes']))

    def run_sync(self, enabled=True, trash_deleted=True):
        return CloudBridge(self.dropbox, self.notion, self.store, PARENT,
                           copy.deepcopy(self.store.state), enabled=enabled,
                           trash_deleted=trash_deleted).run()

    def test_confirmed_deletion_moves_only_the_note_and_is_idempotent(self):
        raw = self.dropbox.files[self.fid][1]
        self.notion.deleted.add(self.pid)
        events = self.run_sync()
        self.assertIn('trash-dropbox', [event['action'] for event in events])
        self.assertIn('/.trash/', self.dropbox.files[self.fid][0]['path_display'])
        self.assertEqual(raw, self.dropbox.files[self.fid][1])
        self.assertNotIn(self.fid, self.store.state['notes'])
        self.assertEqual(self.store.state['trash'][self.fid]['status'], 'complete')
        self.assertEqual(self.store.history[-1][0], 'notion-deletion')
        self.assertEqual(self.store.history[-1][1]['raw'], raw)
        self.run_sync()
        self.assertEqual(self.dropbox.moves, 1)
        self.assertEqual(self.notion.updates, 0)

    def test_preview_and_disabled_policy_do_not_move_any_files(self):
        self.notion.deleted.add(self.pid)
        before = copy.deepcopy(self.dropbox.files)
        events = self.run_sync(enabled=False)
        self.assertIn('trash-dropbox', [event['action'] for event in events])
        self.run_sync(trash_deleted=False)
        self.assertEqual(before, self.dropbox.files)
        self.assertNotIn('trash', self.store.state)
        self.assertFalse(self.store.history)

    def test_inaccessible_or_moved_page_is_retained(self):
        before = copy.deepcopy(self.dropbox.files)
        for category in (self.notion.inaccessible, self.notion.moved):
            category.add(self.pid)
            events = self.run_sync()
            self.assertIn('review', [event['action'] for event in events])
            self.assertEqual(before, self.dropbox.files)
            category.clear()
        self.assertEqual(self.dropbox.moves, 0)

    def test_lost_move_acknowledgement_recovers_without_duplicate_move(self):
        self.notion.deleted.add(self.pid)
        self.dropbox.lose_reply = True
        self.run_sync()
        self.assertEqual(self.store.state['trash'][self.fid]['status'], 'pending')
        self.assertIn(self.fid, self.store.state['notes'])
        self.run_sync()
        self.assertEqual(self.store.state['trash'][self.fid]['status'], 'complete')
        self.assertNotIn(self.fid, self.store.state['notes'])
        self.assertEqual(self.dropbox.moves, 1)

    def test_interrupted_move_retries_without_duplicate_backups(self):
        self.notion.deleted.add(self.pid)
        self.dropbox.fail_before_move = True
        self.run_sync()
        self.assertEqual(self.store.state['trash'][self.fid]['status'], 'pending')
        self.dropbox.fail_before_move = False
        self.run_sync()
        self.assertEqual(self.dropbox.moves, 1)
        self.assertEqual(len(self.store.history), 1)

    def test_restore_before_pending_move_cancels_it(self):
        self.notion.deleted.add(self.pid)
        self.dropbox.fail_before_move = True
        self.run_sync()
        self.notion.deleted.clear()
        self.dropbox.fail_before_move = False
        self.run_sync()
        self.assertEqual(self.store.state['trash'][self.fid]['status'], 'cancelled')
        self.assertEqual(self.dropbox.moves, 0)
        self.notion.deleted.add(self.pid)
        self.run_sync()
        self.assertEqual(self.dropbox.moves, 1)

    def test_deleted_page_still_in_cached_scope_is_trashed(self):
        self.notion.deleted.add(self.pid)
        with patch.object(self.notion, 'children', return_value=[self.pid]):
            self.run_sync()
        self.assertEqual(self.dropbox.moves, 1)

    def test_expired_lease_cannot_move_a_note(self):
        self.notion.deleted.add(self.pid)
        self.store.owned = False
        with self.assertRaises(BridgeError):
            self.run_sync()
        self.assertEqual(self.dropbox.moves, 0)

    def test_missing_local_note_never_deletes_a_notion_page(self):
        del self.dropbox.files[self.fid]
        self.run_sync()
        self.assertIn(self.pid, self.notion.pages)
        self.assertEqual(self.notion.updates, 0)
        self.assertIn(self.fid, self.store.state['issues'])

    def test_revision_change_and_destination_collision_are_retained(self):
        entry, raw = copy.deepcopy(self.dropbox.files[self.fid])
        destination = self.dropbox.root + '/.trash/test/Example.md'
        self.dropbox.edit(self.fid, raw + ' New edit')
        with self.assertRaises(BridgeError):
            self.dropbox.trash_note(entry, destination)
        current = copy.deepcopy(self.dropbox.files[self.fid][0])
        collision = self.dropbox.create('Other.md', 'Keep this file')
        self.dropbox.files[collision['id']][0]['path_display'] = destination
        with self.assertRaises(BridgeError):
            self.dropbox.trash_note(current, destination)
        self.assertEqual(self.dropbox.moves, 0)
        self.assertEqual(self.dropbox.files[collision['id']][1], 'Keep this file')

    def test_file_identity_and_destination_scope_guards(self):
        entry = copy.deepcopy(self.dropbox.files[self.fid][0])
        for destination in ('/other/.trash/Example.md', self.dropbox.root + '/.trash/../Example.md',
                            self.dropbox.root + '/ordinary/Example.md'):
            with self.assertRaises(BridgeError):
                self.dropbox.trash_note(entry, destination)
        self.dropbox.files[self.fid][0]['path_display'] = '/other/Example.md'
        with self.assertRaises(BridgeError):
            self.dropbox.trash_note(entry, self.dropbox.root + '/.trash/Example.md')
        self.assertEqual(self.dropbox.moves, 0)

    def test_restored_notion_page_can_be_imported_again(self):
        self.notion.deleted.add(self.pid)
        self.run_sync()
        self.notion.deleted.clear()
        self.run_sync()
        self.assertEqual(len(self.dropbox.list_notes()), 1)
        restored = next(iter(self.store.state['notes'].values()))
        self.assertEqual(restored['page_id'], self.pid)
        self.assertEqual(self.dropbox.moves, 1)

    def test_only_explicit_page_metadata_flags_confirm_deletion(self):
        client = Notion('synthetic-token')
        for flags, expected in (({'in_trash': True}, True), ({'archived': True}, True),
                                ({}, False), ({'in_trash': 'true'}, False)):
            with patch.object(client, 'request', return_value={'object':'page', 'id':self.pid, **flags}):
                self.assertEqual(client.is_trashed(self.pid), expected)
        with patch.object(client, 'request', side_effect=BridgeError('Notion HTTP 404')):
            with self.assertRaises(BridgeError):
                client.is_trashed(self.pid)

    def test_trashed_page_content_is_never_exported_or_uploaded(self):
        client = Notion('synthetic-token')
        with patch.object(client, 'request', return_value={'object':'page', 'id':self.pid, 'in_trash': True}) as request:
            with self.assertRaises(BridgeError):
                client.get_reference(self.pid)
        request.assert_called_once_with('GET', f'pages/{self.pid}')
