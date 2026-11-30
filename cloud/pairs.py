"""Resolve independent sync pairs without changing process-wide settings."""
import json
import os
import re
from pathlib import PurePosixPath

from bridge import BridgeError, page_id


PAIR_KEYS = {"NOTION_PARENT_ID", "DROPBOX_VAULT_PATH", "INCLUDE_DATABASES", "NOTION_REFERENCE_ONLY", "NOTION_TRASH_DELETED"}


def sync_pairs(env=None):
    values = dict(os.environ if env is None else env)
    raw = values.get("SYNC_PAIRS")
    if not raw:
        return {"default": values}
    try:
        pairs = json.loads(raw)
        if not isinstance(pairs, list) or not 1 <= len(pairs) <= 2:
            raise ValueError()
        result = {}
        roots = []
        for pair in pairs:
            if not isinstance(pair, dict) or set(pair) - PAIR_KEYS - {"id"}:
                raise ValueError()
            name = pair.get("id", "")
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) or name in result:
                raise ValueError()
            parent = pair["NOTION_PARENT_ID"]
            if not isinstance(parent, str):
                raise ValueError()
            # Preserve the existing state key spelling while validating the ID.
            page_id(parent)
            root = pair["DROPBOX_VAULT_PATH"]
            if not isinstance(root, str) or not root.startswith("/") or root == "/" or root.endswith("/"):
                raise ValueError()
            if str(PurePosixPath(root)) != root or any(part.startswith(".") for part in PurePosixPath(root).parts):
                raise ValueError()
            folded = root.lower()
            if any(folded == other or folded.startswith(other + "/") or other.startswith(folded + "/") for other in roots):
                raise ValueError()
            roots.append(folded)
            config = {**values, **{key: pair[key] for key in PAIR_KEYS if key in pair}}
            for flag in ("INCLUDE_DATABASES", "NOTION_REFERENCE_ONLY", "NOTION_TRASH_DELETED"):
                flag_value = pair.get(flag, "false")
                if flag_value not in ("true", "false"):
                    raise ValueError()
                config[flag] = flag_value
            result[name] = config
        return result
    except (ValueError, TypeError, KeyError, BridgeError):
        raise BridgeError("Invalid SYNC_PAIRS: use up to two named pairs with valid, non-overlapping vault folders") from None
