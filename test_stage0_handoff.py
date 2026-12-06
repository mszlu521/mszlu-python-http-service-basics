import json
from pathlib import Path
import tempfile
import unittest

from task_store import TaskStore


class Stage0HandoffTests(unittest.TestCase):
    def test_stage_zero_facts_survive_copy_and_first_stage_one_write(self) -> None:
        payload = json.loads(Path("fixtures/stage0-handoff.v1.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["producer"]["course"], "python-programming-foundations")
        self.assertEqual(payload["consumer"]["course"], "python-http-service-basics")
        self.assertEqual(payload["taskContract"]["stateField"], "done")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stage0-copy.json"
            path.write_text(json.dumps(payload["tasks"], ensure_ascii=False), encoding="utf-8")
            original = path.read_bytes()
            store = TaskStore(path)
            self.assertEqual(store.list_tasks(), payload["tasks"])
            self.assertEqual(path.read_bytes(), original)
            created = store.create_task("迁移后新增")
            self.assertEqual(created["id"], 4)
            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["items"][:2], payload["tasks"])


if __name__ == "__main__":
    unittest.main()
