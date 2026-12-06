"""Single-process JSON storage for the local HTTP course."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class StoreError(Exception):
    """The persisted task file is unreadable or cannot be safely replaced."""


class TaskError(Exception):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def validate_title(value: Any) -> str:
    if not isinstance(value, str):
        raise TaskError("invalid_task", "title must be a string", 400)
    title = value.strip()
    if not 1 <= len(title) <= TaskStore.MAX_TITLE_LENGTH:
        raise TaskError("invalid_task", f"title must contain 1 to {TaskStore.MAX_TITLE_LENGTH} characters", 400)
    if any(
        ord(character) < 32 or ord(character) == 127 or 0xD800 <= ord(character) <= 0xDFFF
        for character in title
    ):
        raise TaskError("invalid_task", "title cannot contain control characters", 400)
    return title


class TaskStore:
    MAX_FILE_BYTES = 300_000
    MAX_ITEMS = 500
    MAX_TITLE_LENGTH = 120

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._items: list[dict[str, Any]] = []
        self._next_id = 1
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("rb") as source:
                raw = source.read(self.MAX_FILE_BYTES + 1)
            if len(raw) > self.MAX_FILE_BYTES:
                raise StoreError("task data file exceeds the 300 KB limit")
            document = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
        except StoreError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
            raise StoreError("task data file is not valid UTF-8 JSON") from error

        handoff_format = isinstance(document, dict) and "schemaVersion" in document
        legacy_format = isinstance(document, list)
        if handoff_format:
            expected = {
                "schemaVersion": 1,
                "producer": {
                    "course": "python-programming-foundations",
                    "artifact": "study-task-list",
                    "format": "json",
                },
                "consumer": {
                    "course": "python-http-service-basics",
                    "fixture": "fixtures/stage0-handoff.v1.json",
                },
                "taskContract": {
                    "id": "positive unique integer",
                    "titleMaxUnicodeCodePoints": self.MAX_TITLE_LENGTH,
                    "stateField": "done",
                    "stateType": "boolean",
                },
            }
            if (set(document) != {*expected, "tasks"}
                    or any(document.get(key) != value for key, value in expected.items())
                    or type(document.get("schemaVersion")) is not int):
                raise StoreError("stage 0 handoff contract is not supported")
            items = document["tasks"]
            next_id = 1
        elif legacy_format:
            items = document
            next_id = 1
        else:
            if not isinstance(document, dict) or set(document) != {"version", "nextId", "items"}:
                raise StoreError("task data file has an unsupported shape")
            if type(document["version"]) is not int or document["version"] != 1:
                raise StoreError("task data file version is not supported")
            items = document["items"]
            next_id = document["nextId"]
        if not isinstance(items, list) or len(items) > self.MAX_ITEMS:
            raise StoreError("task data file has an invalid items list")
        if type(next_id) is not int or next_id < 1:
            raise StoreError("task data file has an invalid nextId")

        checked: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        for item in items:
            if not isinstance(item, dict) or set(item) != {"id", "title", "done"}:
                raise StoreError("task data file has an invalid task")
            task_id = item["id"]
            if type(task_id) is not int or task_id < 1 or task_id in seen_ids:
                raise StoreError("task data file has an invalid task id")
            if not isinstance(item["title"], str) or not 1 <= len(item["title"]) <= self.MAX_TITLE_LENGTH:
                raise StoreError("task data file has an invalid task title")
            try:
                if validate_title(item["title"]) != item["title"]:
                    raise StoreError("task data file title must not include surrounding whitespace")
            except TaskError as error:
                raise StoreError("task data file has an invalid task title") from error
            if type(item["done"]) is not bool:
                raise StoreError("task data file has an invalid task state")
            seen_ids.add(task_id)
            checked.append({"id": task_id, "title": item["title"], "done": item["done"]})
        if legacy_format or handoff_format:
            next_id = max(seen_ids, default=0) + 1
        elif seen_ids and next_id <= max(seen_ids):
            raise StoreError("task data file nextId must be greater than every task id")
        self._items = checked
        self._next_id = next_id

    def _save(self) -> None:
        document = {"version": 1, "nextId": self._next_id, "items": self._items}
        try:
            payload = (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        except (ValueError, UnicodeError) as error:
            raise StoreError("task data could not be serialized") from error
        if len(payload) > self.MAX_FILE_BYTES:
            raise StoreError("task data file exceeds the 300 KB limit")
        temporary_path: str | None = None
        try:
            descriptor, temporary_path = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
            )
            with os.fdopen(descriptor, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, self.path)
            temporary_path = None
        except OSError as error:
            raise StoreError("task data could not be saved") from error
        finally:
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def list_tasks(self) -> list[dict[str, Any]]:
        return [item.copy() for item in self._items]

    def get_task(self, task_id: int) -> dict[str, Any]:
        for item in self._items:
            if item["id"] == task_id:
                return item.copy()
        raise TaskError("task_not_found", "task does not exist", 404)

    def create_task(self, title: Any) -> dict[str, Any]:
        clean_title = validate_title(title)
        if len(self._items) >= self.MAX_ITEMS:
            raise TaskError("task_limit_reached", "task limit has been reached", 409)
        old_next_id = self._next_id
        item = {"id": old_next_id, "title": clean_title, "done": False}
        self._next_id += 1
        self._items.append(item)
        try:
            self._save()
        except StoreError:
            self._items.pop()
            self._next_id = old_next_id
            raise
        return item.copy()

    def set_done(self, task_id: int, done: Any) -> dict[str, Any]:
        if type(done) is not bool:
            raise TaskError("invalid_task", "done must be a boolean", 400)
        for index, item in enumerate(self._items):
            if item["id"] == task_id:
                previous = item["done"]
                item["done"] = done
                try:
                    self._save()
                except StoreError:
                    item["done"] = previous
                    raise
                return item.copy()
        raise TaskError("task_not_found", "task does not exist", 404)

    def delete_task(self, task_id: int) -> None:
        for index, item in enumerate(self._items):
            if item["id"] == task_id:
                removed = self._items.pop(index)
                try:
                    self._save()
                except StoreError:
                    self._items.insert(index, removed)
                    raise
                return
        raise TaskError("task_not_found", "task does not exist", 404)
