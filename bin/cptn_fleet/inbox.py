"""Diff inbox threads against the saved baseline without losing it on scan errors."""

from __future__ import annotations

import json
import pathlib

from .config import atomic_write_text
from .scan import num_int, number


def _err(msg: str) -> dict:
    return {"error": msg, "newChats": [], "newItems": [], "itemUpdates": []}


def diff_inbox(
    host_data: dict, *, state_path: pathlib.Path, env_id: str = "", peek: bool = False
) -> dict:
    raw = host_data.pop("inboxRaw", None)
    scan_err = host_data.get("inboxError") or host_data.get("error")
    if scan_err or not isinstance(raw, list):
        return _err(scan_err or "inbox unavailable")
    current = {
        item["threadId"]: item
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("threadId"), str)
    }
    if not state_path.is_file():
        if not peek:
            atomic_write_text(state_path, json.dumps(current, indent=2) + "\n")
        return {
            "baselineInitialized": True,
            "trackedCount": len(current),
            "newChats": [],
            "newItems": [],
            "itemUpdates": [],
        }
    try:
        prev = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(prev, dict):
            raise TypeError("baseline must be a JSON object")
    except (OSError, ValueError, TypeError) as exc:
        return _err(f"unreadable inbox baseline: {exc}")

    new_chats: list[dict] = []
    new_items: list[dict] = []
    item_updates: list[dict] = []
    for tid, cur in current.items():
        old = prev.get(tid)
        title = str(cur.get("title") or "")
        count, max_ord = int(number(cur.get("itemCount"))), int(number(cur.get("maxOrdinal")))
        preview = str(cur.get("lastPreview") or "")
        link = f"[{title}](t3-thread://v2/{env_id}/{tid})" if env_id else title
        if not isinstance(old, dict):
            entry = {
                "threadId": tid,
                "title": title,
                "link": link,
                "itemCount": count,
                "preview": preview,
            }
            if cur.get("kind") == "chat":
                new_chats.append({**entry, "newThread": True})
            else:
                new_items.append(entry)
        else:
            delta = count - int(number(old.get("itemCount")))
            old_max = num_int(old.get("maxOrdinal"))
            if delta > 0 or max_ord > (-1 if old_max is None else old_max):
                target = new_chats if cur.get("kind") == "chat" else item_updates
                target.append(
                    {
                        "threadId": tid,
                        "title": title,
                        "link": link,
                        "newItems": max(delta, 1),
                        "preview": preview,
                    }
                )

    if not peek:
        atomic_write_text(state_path, json.dumps(current, indent=2) + "\n")
    return {
        "trackedCount": len(current),
        "newChats": new_chats,
        "newItems": new_items,
        "itemUpdates": item_updates,
    }
