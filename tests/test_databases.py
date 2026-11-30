import copy
import unittest
from unittest.mock import patch

from bridge import BridgeError, Notion
from cloud.databases import DatabaseNotion
from cloud.engine import CloudBridge
from mock_notion import FakeNotion
from test_cloud import MemoryDropbox, MemoryStore, PARENT


DATABASE = '11111111-1111-4111-8111-111111111111'
SOURCE = '22222222-2222-4222-8222-222222222222'
PAGE = '33333333-3333-4333-8333-333333333333'
OTHER = '44444444-4444-4444-8444-444444444444'


class DatabaseTests(unittest.TestCase):
    def test_pagination_and_database_parent_validation(self):
        root = {'body': f'<database url="https://www.notion.so/{DATABASE}">Blog</database>'}
        entries = [{'object': 'page', 'id': pid, 'parent': {'type': 'data_source_id', 'data_source_id': SOURCE}}
                   for pid in (PAGE, OTHER)]
        responses = [
            {'data_sources': [{'id': SOURCE}]},
            {'results': entries[:1], 'has_more': True, 'next_cursor': 'next'},
            {'results': entries[1:], 'has_more': False},
        ]
        n = DatabaseNotion('synthetic')
        with patch.object(Notion, 'children', return_value=[]), patch.object(Notion, 'get_reference', return_value=root), \
                patch.object(n, 'request', side_effect=responses) as request:
            self.assertEqual(n.children(PARENT), [PAGE, OTHER])
            self.assertEqual(request.call_args.args[2]['start_cursor'], 'next')
        self.assertEqual(n.database_counts, {'Blog': 2})
        remote = {'parent': entries[0]['parent'], 'body': '', 'title': 'Article'}
        with patch.object(Notion, 'get_reference', return_value=remote):
            self.assertEqual(n.get_reference(PAGE)['database_folder'], 'Blog')
        remote['parent']['data_source_id'] = OTHER
        with patch.object(Notion, 'get_reference', return_value=remote), self.assertRaises(BridgeError):
            n.get_reference(PAGE)

    def test_reference_import_keeps_local_notes_and_handles_source_changes(self):
        notion, dropbox, store = FakeNotion(), MemoryDropbox(), MemoryStore()
        pid = notion.create(PARENT, 'Article', 'Original')
        welcome = dropbox.create('Welcome.md', 'Local welcome')
        get = notion.get

        def reference(page):
            return {**get(page), 'database_folder': 'Blog'}

        notion.get_reference = reference

        def sync():
            return CloudBridge(dropbox, notion, store, PARENT, copy.deepcopy(store.state),
                               enabled=True, reference_only=True).run()

        sync()
        self.assertEqual(len(notion.children(PARENT)), 1)
        self.assertEqual(dropbox.files[welcome['id']][1], 'Local welcome')
        fid = next(iter(store.state['notes']))
        self.assertTrue(store.state['notes'][fid]['path'].endswith('/Blog/Article.md'))
        self.assertEqual(store.state['notes'][fid]['mode'], 'reference')
        notion.pages[pid]['body'] = 'Updated source'
        sync()
        self.assertIn('Updated source', dropbox.files[fid][1])
        dropbox.edit(fid, dropbox.files[fid][1] + '\nLocal edit')
        sync()
        self.assertEqual(store.state['issues'][fid]['action'], 'conflict')
        self.assertEqual(notion.get(pid)['body'], 'Updated source')
