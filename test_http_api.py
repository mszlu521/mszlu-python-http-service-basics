from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.server import HTTPServer

from http_api import make_handler
from task_store import StoreError, TaskError, TaskStore
from server import CourseHTTPServer


def check_save_size_boundary(test):
    # Use a small byte budget to exercise the same boundary without a large file.
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "size.json"
        store = TaskStore(path)
        store.create_task("saved")
        candidate = {"version": 1, "nextId": 3, "items": [
            *store.list_tasks(), {"id": 2, "title": "😀" * 120, "done": False},
        ]}
        payload = (json.dumps(candidate, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        before = path.read_bytes()
        for allowance in (len(payload) - 1, len(payload)):
            with test.subTest(byte_budget=allowance), patch.object(TaskStore, "MAX_FILE_BYTES", allowance):
                if allowance < len(payload):
                    with patch("task_store.tempfile.mkstemp") as create_temporary:
                        with test.assertRaises(StoreError):
                            store.create_task("😀" * 120)
                        create_temporary.assert_not_called()
                    test.assertEqual(path.read_bytes(), before)
                    test.assertEqual(store.list_tasks(), TaskStore(path).list_tasks())
                else:
                    test.assertEqual(store.create_task("😀" * 120)["id"], 2)
                    test.assertEqual(path.read_bytes(), payload)
                    test.assertEqual(TaskStore(path).list_tasks(), store.list_tasks())
        test.assertEqual(list(path.parent.glob("*.tmp")), [])


class RunningApi(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_path = Path(self.temporary.name) / "tasks.json"
        self.store = TaskStore(self.data_path)
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.store))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()
        self.temporary.cleanup()

    def request(self, method: str, path: str, body: bytes | None = None,
                headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def post_task(self, document: bytes = b'{"title":"read the HTTP contract"}',
                  headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        request_headers = {"Content-Type": "application/json", "Content-Length": str(len(document))}
        request_headers.update(headers or {})
        return self.request("POST", "/tasks", document, request_headers)


class ApiContractTests(RunningApi):
    def test_create_read_complete_and_delete(self) -> None:
        status, _, body = self.post_task()
        self.assertEqual(status, 201)
        created = json.loads(body)["item"]
        self.assertEqual(created, {"id": 1, "title": "read the HTTP contract", "done": False})

        status, _, body = self.request("GET", "/tasks")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"], [created])
        self.assertEqual(self.request("GET", "/tasks/1")[0], 200)

        document = b'{"done":true}'
        status, _, body = self.request("PATCH", "/tasks/1", document, {
            "Content-Type": "application/json", "Content-Length": str(len(document))
        })
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["item"]["done"])
        status, _, body = self.request("PATCH", "/tasks/1", document, {
            "Content-Type": "application/json", "Content-Length": str(len(document))
        })
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["item"]["done"])
        self.assertEqual(TaskStore(self.data_path).get_task(1)["done"], True)
        reopened = b'{"done":false}'
        for _ in range(2):
            status, _, body = self.request("PATCH", "/tasks/1", reopened, {
                "Content-Type": "application/json", "Content-Length": str(len(reopened))
            })
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)["item"]["done"])
        self.assertFalse(TaskStore(self.data_path).get_task(1)["done"])
        self.assertEqual(self.request("DELETE", "/tasks/1")[0], 204)
        self.assertEqual(json.loads(self.request("GET", "/tasks")[2]), {"items": []})
        self.assertEqual(TaskStore(self.data_path).list_tasks(), [])

    def test_health_and_missing_task_contract(self) -> None:
        self.assertEqual(json.loads(self.request("GET", "/healthz")[2]), {"status": "ok"})
        self.assertEqual(self.post_task()[0], 201)
        status, _, body = self.request("GET", "/tasks/1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["item"], {"id": 1, "title": "read the HTTP contract", "done": False})
        status, _, body = self.request("GET", "/tasks/99")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "task_not_found")

        status, _, body = self.request("GET", "/tasks/abc")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_task_id")
        status, _, body = self.request("GET", "/tasks/" + "9" * 5000)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_task_id")

    def test_invalid_task_does_not_change_state(self) -> None:
        for body in (
            b'{"title":"  "}', b'{"title":4}', b'{"title":"ok","owner":"other"}',
            b'{"title":"\\ud800"}',
        ):
            status, _, _ = self.post_task(body)
            self.assertEqual(status, 400)
        self.assertEqual(json.loads(self.request("GET", "/tasks")[2]), {"items": []})

    def test_ticket_preview_projects_two_text_fields_without_touching_tasks(self) -> None:
        self.post_task()
        original = self.data_path.read_bytes()
        valid = json.dumps({"subject": "  下载失败  ", "body": "  页面返回 503  "}, ensure_ascii=False).encode("utf-8")
        status, _, response = self.request("POST", "/ticket-preview", valid, {
            "Content-Type": "application/json", "Content-Length": str(len(valid))
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(response), {"subject": "下载失败", "body": "页面返回 503"})

        boundary = json.dumps({"subject": "😀" * 160, "body": "😀" * 800}, ensure_ascii=False).encode("utf-8")
        status, _, response = self.request("POST", "/ticket-preview", boundary, {
            "Content-Type": "application/json", "Content-Length": str(len(boundary))
        })
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(response)["body"]), 800)

        for payload in (
            {"subject": "missing body"},
            {"subject": "x", "body": "y", "ownerId": "private"},
            {"subject": "   ", "body": "y"},
            {"subject": "😀" * 161, "body": "y"},
            {"subject": "x", "body": "y" * 801},
            {"subject": "x", "body": 4},
            {"subject": "x", "body": "before\nafter"},
            {"subject": "\ud800", "body": "y"},
            {"subject": "x", "body": "\udfff"},
        ):
            encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            status, _, response = self.request("POST", "/ticket-preview", encoded, {
                "Content-Type": "application/json", "Content-Length": str(len(encoded))
            })
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(response)["error"]["code"], "invalid_request")
        self.assertEqual(self.data_path.read_bytes(), original)

    def test_incomplete_body_timeout_rejects_without_writing_and_service_recovers(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=4) as connection:
            connection.sendall(b"POST /tasks HTTP/1.0\r\nHost: 127.0.0.1\r\n"
                               b"Content-Type: application/json\r\nContent-Length: 20\r\n\r\n{")
            response = http.client.HTTPResponse(connection)
            response.begin()
            self.assertEqual(response.status, 408)
            self.assertEqual(json.loads(response.read())["error"]["code"], "request_timeout")
        self.assertEqual(self.store.list_tasks(), [])
        self.assertFalse(self.data_path.exists())
        self.assertEqual(self.request("GET", "/healthz")[0], 200)

    def test_wrong_media_type_json_encoding_and_body_size_are_rejected(self) -> None:
        status, _, body = self.post_task(headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body)["error"]["code"], "unsupported_media_type")

        bad_utf8 = b'{"title":"\xff"}'
        status, _, body = self.post_task(bad_utf8)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_json")

        duplicate_keys = b'{"title":"first","title":"second"}'
        status, _, body = self.post_task(duplicate_keys)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_json")

        status, _, body = self.post_task(b"{")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_json")

        status, _, body = self.post_task(headers={"Content-Type": "application/json; charset=utf-16"})
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(body)["error"]["code"], "unsupported_media_type")

        # The handler must reject from the declared size before reading an untrusted body.
        status, _, body = self.request("POST", "/tasks", headers={
            "Content-Type": "application/json", "Content-Length": "4097"
        })
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(body)["error"]["code"], "request_too_large")

        body = b'{"title":"zero length prefix"}'
        status, _, response = self.post_task(body, headers={"Content-Length": "000000000000000000" + str(len(body))})
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(response)["item"]["title"], "zero length prefix")

    def test_missing_content_length_and_method_errors_are_json(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as connection:
            connection.sendall(
                b"POST /tasks HTTP/1.0\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\nConnection: close\r\n\r\n"
            )
            response_bytes = bytearray()
            while chunk := connection.recv(4096):
                response_bytes.extend(chunk)
        response_head, body = bytes(response_bytes).split(b"\r\n\r\n", 1)
        status = int(response_head.split(b"\r\n", 1)[0].split()[1])
        self.assertEqual(status, 411)
        self.assertEqual(json.loads(body)["error"]["code"], "length_required")

        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as connection:
            connection.sendall(
                b"POST /tasks HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\nContent-Length: 2\r\n"
                b"Content-Length: 2\r\nConnection: close\r\n\r\n{}"
            )
            response_bytes = bytearray()
            while chunk := connection.recv(4096):
                response_bytes.extend(chunk)
        response_head, body = bytes(response_bytes).split(b"\r\n\r\n", 1)
        status = int(response_head.split(b"\r\n", 1)[0].split()[1])
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_content_length")

        status, headers, body = self.request("PUT", "/tasks")
        self.assertEqual(status, 405)
        self.assertIn("POST", headers["Allow"])
        self.assertEqual(json.loads(body)["error"]["code"], "method_not_allowed")

        status, _, body = self.request("HEAD", "/tasks")
        self.assertEqual(status, 405)
        self.assertEqual(body, b"")

    def test_store_reloads_committed_tasks_from_disk(self) -> None:
        self.post_task()
        recovered = TaskStore(self.data_path)
        self.assertEqual(recovered.list_tasks(), [
            {"id": 1, "title": "read the HTTP contract", "done": False}
        ])

    def test_storage_failure_returns_500_and_rolls_back_the_request(self) -> None:
        with patch("task_store.os.replace", side_effect=OSError("simulated disk failure")):
            status, _, body = self.post_task()
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body)["error"]["code"], "storage_error")
        self.assertEqual(self.store.list_tasks(), [])
        self.assertFalse(self.data_path.exists())

    def test_lost_create_response_leaves_unknown_result_and_retry_duplicates(self) -> None:
        handler = self.server.RequestHandlerClass
        self.server.handle_error = lambda request, client_address: None
        with patch.object(handler, "_send_json", side_effect=BrokenPipeError("simulated disconnect")):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.post_task()

        self.assertEqual(self.store.list_tasks(), [
            {"id": 1, "title": "read the HTTP contract", "done": False}
        ])
        status, _, body = self.post_task()
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["item"]["id"], 2)
        self.assertEqual(len(TaskStore(self.data_path).list_tasks()), 2)


class TaskStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_path = Path(self.temporary.name) / "tasks.json"
        self.store = TaskStore(self.data_path)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_rejects_corrupt_file_without_changing_bytes(self) -> None:
        original = b'{not-json'
        self.data_path.write_bytes(original)
        with self.assertRaises(StoreError):
            TaskStore(self.data_path)
        self.assertEqual(self.data_path.read_bytes(), original)
        unsupported = b'{"version":2,"nextId":1,"items":[]}'
        self.data_path.write_bytes(unsupported)
        with self.assertRaisesRegex(StoreError, "version is not supported"):
            TaskStore(self.data_path)
        self.assertEqual(self.data_path.read_bytes(), unsupported)

    def test_stage_zero_task_file_is_read_then_migrated_on_first_write(self) -> None:
        original = (
            '[{"id":1,"title":"复习 HTTP 状态码","done":true},'
            '{"id":3,"title":"补一条回归测试","done":false}]'
        ).encode("utf-8")
        self.data_path.write_bytes(original)

        store = TaskStore(self.data_path)
        self.assertEqual(store.list_tasks(), [
            {"id": 1, "title": "复习 HTTP 状态码", "done": True},
            {"id": 3, "title": "补一条回归测试", "done": False},
        ])
        self.assertEqual(self.data_path.read_bytes(), original)

        created = store.create_task("从上一门课继续")
        self.assertEqual(created["id"], 4)
        migrated = json.loads(self.data_path.read_text(encoding="utf-8"))
        self.assertEqual(set(migrated), {"version", "nextId", "items"})
        self.assertEqual(migrated["version"], 1)
        self.assertEqual(migrated["nextId"], 5)
        self.assertEqual(migrated["items"][0], {"id": 1, "title": "复习 HTTP 状态码", "done": True})

    def test_versioned_stage_zero_handoff_is_consumed_and_migrated(self) -> None:
        payload = json.loads(Path("fixtures/stage0-handoff.v1.json").read_text(encoding="utf-8"))
        self.data_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        original = self.data_path.read_bytes()

        store = TaskStore(self.data_path)
        self.assertEqual(store.list_tasks(), payload["tasks"])
        self.assertEqual(self.data_path.read_bytes(), original)

        created = store.create_task("从版本化交接继续")
        self.assertEqual(created["id"], 4)
        migrated = json.loads(self.data_path.read_text(encoding="utf-8"))
        self.assertEqual(migrated["nextId"], 5)
        self.assertEqual(migrated["items"][:2], payload["tasks"])

    def test_unsupported_stage_zero_handoff_is_rejected_without_rewrite(self) -> None:
        payload = json.loads(Path("fixtures/stage0-handoff.v1.json").read_text(encoding="utf-8"))
        payload["consumer"]["course"] = "another-course"
        original = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.data_path.write_bytes(original)

        with self.assertRaisesRegex(StoreError, "handoff contract"):
            TaskStore(self.data_path)
        self.assertEqual(self.data_path.read_bytes(), original)

    def test_legacy_data_outside_current_contract_is_rejected_without_rewrite(self) -> None:
        too_many = [{"id": task_id, "title": "task", "done": False}
                    for task_id in range(1, TaskStore.MAX_ITEMS + 2)]
        too_long = [{"id": 1, "title": "x" * (TaskStore.MAX_TITLE_LENGTH + 1), "done": False}]
        duplicate_id = [
            {"id": 1, "title": "first", "done": False},
            {"id": 1, "title": "second", "done": False},
        ]
        for invalid in (too_many, too_long, duplicate_id):
            with self.subTest(size=len(invalid)):
                original = json.dumps(invalid, ensure_ascii=False).encode("utf-8")
                self.data_path.write_bytes(original)
                with self.assertRaises(StoreError):
                    TaskStore(self.data_path)
                self.assertEqual(self.data_path.read_bytes(), original)

    def test_failed_replace_rolls_back_memory_and_keeps_old_file(self) -> None:
        check_save_size_boundary(self)
        first = self.store.create_task("first task")
        original = self.data_path.read_bytes()
        with patch("task_store.os.replace", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(StoreError):
                self.store.set_done(first["id"], True)
        self.assertEqual(self.store.get_task(first["id"])["done"], False)
        self.assertEqual(self.data_path.read_bytes(), original)
        self.assertFalse(TaskStore(self.data_path).get_task(first["id"])["done"])
        self.assertEqual(list(self.data_path.parent.glob("*.tmp")), [])

    def test_title_limit_counts_codepoints_and_rejects_control_characters(self) -> None:
        created = self.store.create_task("🙂" * 120)
        self.assertEqual(len(created["title"]), 120)
        self.assertEqual(created["id"], 1)
        with self.assertRaises(TaskError):
            self.store.create_task("🙂" * 121)
        with self.assertRaises(TaskError):
            self.store.create_task("valid\ninvalid")
        with self.assertRaises(TaskError):
            self.store.create_task("\ud800")
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_task_limit_rejects_the_501st_item(self) -> None:
        items = [{"id": task_id, "title": f"task {task_id}", "done": False}
                 for task_id in range(1, 501)]
        self.data_path.write_text(json.dumps({"version": 1, "nextId": 501, "items": items}), encoding="utf-8")
        store = TaskStore(self.data_path)
        with self.assertRaises(TaskError) as caught:
            store.create_task("one too many")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(store.list_tasks()), 500)


class ServerLifecycleTests(unittest.TestCase):
    def test_listener_can_rebind_same_port_after_http_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_path = Path(temporary) / "tasks.json"
            first = CourseHTTPServer(("127.0.0.1", 0), make_handler(TaskStore(data_path)))
            address = first.server_address
            thread = threading.Thread(target=first.serve_forever, daemon=True)
            thread.start()
            try:
                connection = http.client.HTTPConnection(*address, timeout=3)
                connection.request("GET", "/healthz")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read()), {"status": "ok"})
                connection.close()
            finally:
                first.shutdown()
                thread.join(timeout=3)
                first.server_close()
            self.assertFalse(thread.is_alive())

            second = CourseHTTPServer(address, make_handler(TaskStore(data_path)))
            second.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
