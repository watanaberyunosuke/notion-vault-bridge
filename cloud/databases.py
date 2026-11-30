"""Read database entries linked directly from a selected Notion parent page."""
from html import unescape
import re
from urllib.parse import urlsplit

from bridge import BridgeError, Notion, page_id


class DatabaseNotion(Notion):
    def __init__(self, token):
        super().__init__(token)
        self.database_rows = {}
        self.database_counts = {}

    def children(self, parent):
        result = super().children(parent)
        root = super().get_reference(parent)
        if root.get("incomplete"):
            raise BridgeError("Database discovery requires a complete parent page")
        folders = {}
        self.database_rows = {}
        self.database_counts = {}
        for attrs, title in re.findall(r"<database\b([^>]*)>(.*?)</database>", root["body"], re.S):
            attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', attrs))
            database_id = page_id(unescape(attributes["url"]))
            if database_id in folders:
                continue
            name = re.sub(r"<[^>]+>", "", unescape(title)).strip()
            folder = re.sub(r"[^\w .-]", "-", name).strip(" .")[:80] or "Database"
            if folder.casefold() in {value.casefold() for value in folders.values()}:
                folder = f"{folder} ({database_id[:8]})"
            folders[database_id] = folder
            database = self.request("GET", f"databases/{database_id}")
            sources = database.get("data_sources", [])
            # Linked database blocks may advertise a source belonging to another container.
            if not sources and attributes.get("data-source-url"):
                sources = [{"id": urlsplit(attributes["data-source-url"]).netloc}]
            if not sources:
                raise BridgeError("A selected database has no accessible data sources")
            self.database_counts[folder] = 0
            for source in sources:
                source_id = page_id(source["id"])
                cursor = None
                while True:
                    query = {"page_size": 100}
                    if cursor:
                        query["start_cursor"] = cursor
                    response = self.request("POST", f"data_sources/{source_id}/query", query)
                    for entry in response["results"]:
                        if entry.get("object") != "page" or entry.get("archived") or entry.get("in_trash"):
                            continue
                        pid = page_id(entry["id"])
                        entry_parent = entry.get("parent", {})
                        if entry_parent.get("type") != "data_source_id" or page_id(entry_parent["data_source_id"]) != source_id:
                            raise BridgeError("Database entry has an unexpected parent")
                        if pid in self.database_rows:
                            continue
                        self.database_rows[pid] = {"source_id": source_id, "folder": folder}
                        result.append(pid)
                        self.database_counts[folder] += 1
                    if not response.get("has_more"):
                        break
                    cursor = response["next_cursor"]
                    if not cursor:
                        raise BridgeError("Database pagination returned no continuation cursor")
        return list(dict.fromkeys(result))

    def get_reference(self, pid):
        remote = super().get_reference(pid)
        row = self.database_rows.get(pid)
        if row:
            parent = remote.get("parent", {})
            if parent.get("type") != "data_source_id" or page_id(parent["data_source_id"]) != row["source_id"]:
                raise BridgeError("Database entry moved during sync; local note retained")
            remote["database_folder"] = row["folder"]
        return remote
