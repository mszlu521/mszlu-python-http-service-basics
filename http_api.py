"""HTTP protocol adapter for the local learning-task service."""

from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlsplit

from task_store import StoreError, TaskError, TaskStore


MAX_BODY_BYTES = 4096
BODY_TIMEOUT_SECONDS = 2
TASK_ID = re.compile(r"[1-9][0-9]*\Z")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def validate_ticket_text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ApiError(400, "invalid_request", f"{field} must be a string")
    value = value.strip()
    if not 1 <= len(value) <= maximum:
        raise ApiError(400, "invalid_request", f"{field} must contain 1 to {maximum} characters")
    if any(ord(character) < 32 or ord(character) == 127
           or 0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ApiError(400, "invalid_request", f"{field} contains an invalid character")
    return value


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def make_handler(store: TaskStore) -> type[BaseHTTPRequestHandler]:
    class TaskApiHandler(BaseHTTPRequestHandler):
        server_version = "StudyTasks/1.0"
        sys_version = ""

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(BODY_TIMEOUT_SECONDS)

        def log_message(self, format_string: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, document: dict[str, Any]) -> None:
            body = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if status != 204:
                self.wfile.write(body)

        def _send_error(self, error: ApiError | TaskError) -> None:
            self._send_json(error.status, {"error": {"code": error.code, "message": str(error)}})

        def _path(self) -> str:
            return urlsplit(self.path).path

        def _read_json(self) -> dict[str, Any]:
            if self.headers.get("Transfer-Encoding"):
                raise ApiError(400, "unsupported_transfer_encoding", "Transfer-Encoding is not supported")
            content_length = self.headers.get("Content-Length")
            if content_length is None:
                raise ApiError(411, "length_required", "Content-Length is required")
            if len(self.headers.get_all("Content-Length", [])) != 1:
                self.close_connection = True
                raise ApiError(400, "invalid_content_length", "exactly one Content-Length is required")
            if not re.fullmatch(r"[0-9]+", content_length.strip()):
                raise ApiError(400, "invalid_content_length", "Content-Length must be a non-negative integer")
            normalized_length = content_length.strip().lstrip("0") or "0"
            if len(normalized_length) > len(str(MAX_BODY_BYTES)):
                self.close_connection = True
                raise ApiError(413, "request_too_large", "request body exceeds 4096 bytes")
            length = int(normalized_length)
            if length > MAX_BODY_BYTES:
                self.close_connection = True
                raise ApiError(413, "request_too_large", "request body exceeds 4096 bytes")
            try:
                body = self.rfile.read(length)
            except TimeoutError as error:
                self.close_connection = True
                raise ApiError(408, "request_timeout", "request body did not arrive within the idle timeout") from error
            if len(body) != length:
                self.close_connection = True
                raise ApiError(400, "incomplete_request_body", "request body ended before Content-Length")
            content_type_parts = self.headers.get("Content-Type", "").split(";")
            media_type = content_type_parts[0].strip().lower()
            if media_type != "application/json":
                raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
            for parameter in content_type_parts[1:]:
                name, separator, value = parameter.strip().partition("=")
                if not separator or name.strip().lower() != "charset" or value.strip().strip('"').lower() != "utf-8":
                    raise ApiError(415, "unsupported_media_type", "only UTF-8 JSON is supported")
            try:
                value = json.loads(
                    body.decode("utf-8"),
                    parse_constant=_reject_constant,
                    object_pairs_hook=_reject_duplicate_keys,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
                raise ApiError(400, "invalid_json", "request body must be valid UTF-8 JSON") from error
            if not isinstance(value, dict):
                raise ApiError(400, "invalid_request", "request JSON must be an object")
            return value

        def _task_id(self) -> int:
            parts = self._path().split("/")
            if len(parts) != 3 or parts[1] != "tasks" or not TASK_ID.fullmatch(parts[2]):
                raise ApiError(400, "invalid_task_id", "task id must be a positive integer")
            try:
                return int(parts[2])
            except ValueError as error:
                raise ApiError(400, "invalid_task_id", "task id exceeds the supported integer input") from error

        def _dispatch(self, callback: Any) -> None:
            try:
                callback()
            except (ApiError, TaskError) as error:
                self._send_error(error)
            except StoreError:
                self._send_error(ApiError(500, "storage_error", "task data could not be read or saved"))

        def do_GET(self) -> None:
            def handle() -> None:
                path = self._path()
                if path == "/healthz":
                    self._send_json(200, {"status": "ok"})
                elif path == "/tasks":
                    self._send_json(200, {"items": store.list_tasks()})
                elif path.startswith("/tasks/"):
                    self._send_json(200, {"item": store.get_task(self._task_id())})
                else:
                    raise ApiError(404, "route_not_found", "route does not exist")

            self._dispatch(handle)

        def do_POST(self) -> None:
            def handle() -> None:
                path = self._path()
                if path == "/ticket-preview":
                    request = self._read_json()
                    if set(request) != {"subject", "body"}:
                        raise ApiError(400, "invalid_request", "request must contain only subject and body")
                    result = {
                        "subject": validate_ticket_text(request["subject"], "subject", 160),
                        "body": validate_ticket_text(request["body"], "body", 800),
                    }
                    self._send_json(200, result)
                    return
                if path != "/tasks":
                    raise ApiError(404, "route_not_found", "route does not exist")
                request = self._read_json()
                if set(request) != {"title"}:
                    raise TaskError("invalid_task", "request must contain only title", 400)
                item = store.create_task(request["title"])
                self._send_json(201, {"item": item})

            self._dispatch(handle)

        def do_PATCH(self) -> None:
            def handle() -> None:
                task_id = self._task_id()
                request = self._read_json()
                if set(request) != {"done"}:
                    raise TaskError("invalid_task", "request must contain only done", 400)
                self._send_json(200, {"item": store.set_done(task_id, request["done"])})

            self._dispatch(handle)

        def do_DELETE(self) -> None:
            def handle() -> None:
                task_id = self._task_id()
                store.delete_task(task_id)
                self.send_response(204)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()

            self._dispatch(handle)

        def _method_not_allowed(self, *, send_body: bool = True) -> None:
            self.send_response(405)
            self.send_header("Allow", "GET, POST, PATCH, DELETE")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            body = b'{"error":{"code":"method_not_allowed","message":"method is not allowed"}}'
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        do_PUT = _method_not_allowed
        do_OPTIONS = _method_not_allowed

        def do_HEAD(self) -> None:
            self._method_not_allowed(send_body=False)

    return TaskApiHandler
