# -*- coding: utf-8 -*-
"""Unit & isolation tests for standalone videocreate-worker."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUILD_ASSETS_DIR = Path(__file__).resolve().parent.parent
SERVICE_ROOT = BUILD_ASSETS_DIR.parent


def _collect_imports(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


class VideoCreateWorkerAuditTest(unittest.TestCase):
    def test_no_intent_files_or_imports(self):
        self.assertFalse((BUILD_ASSETS_DIR / "videointent_task.py").exists())
        self.assertFalse((BUILD_ASSETS_DIR / "htmlvideo_task.py").exists())
        self.assertFalse((BUILD_ASSETS_DIR / "html_utility" / "intent.py").exists())
        self.assertFalse((BUILD_ASSETS_DIR / "skills" / "aiflow-identify-intent").exists())

        imports = _collect_imports(BUILD_ASSETS_DIR / "videocreate_task.py")
        self.assertNotIn("html_utility.intent", imports)

    def test_dockerfile_compose_and_start_script(self):
        df = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM htmlframes-image:0.1", df)
        self.assertIn('CMD ["./start_videocreate-task.sh"]', df)

        compose = (SERVICE_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("name: videocreate", compose)
        self.assertIn("image: videocreate-worker-image:0.1", compose)
        self.assertIn(".env_usmqdb", compose)
        self.assertIn(".env_modelkey", compose)
        self.assertIn(".env_videocreate", compose)
        self.assertLess(compose.index(".env_modelkey"), compose.index(".env_videocreate"))
        self.assertIn("driver: nvidia", compose)
        self.assertNotIn("/app/data/uploads", compose)
        for idx in ("1", "2", "3"):
            self.assertIn(f"container_name: videocreate-worker-{idx}", compose)
            self.assertIn(f"HOSTNAME=videocreate-worker-{idx}", compose)
            self.assertIn(f"device_ids: ['{idx}']", compose)
            self.assertIn(f"videocreate-worker-{idx}-logs:/app/log", compose)
            self.assertIn(f"ssh_control/videocreate-worker-{idx}:/app/data/ssh_control", compose)

        modelkey_example = (SERVICE_ROOT / "conf" / "env_modelkey_example").read_text(encoding="utf-8")
        create_example = (SERVICE_ROOT / "conf" / "env_videocreate_example").read_text(encoding="utf-8")
        self.assertIn("ANTHROPIC_AUTH_TOKEN=", modelkey_example)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN=", create_example)
        self.assertIn("MAIN_SERVER_HOST=", create_example)
        self.assertIn("MAIN_SERVER_PORT=", create_example)
        self.assertIn("LOCAL_NGINX_HOST=", create_example)
        self.assertIn("LOCAL_NGINX_PORT=", create_example)

        start_sh = (BUILD_ASSETS_DIR / "start_videocreate-task.sh").read_text(encoding="utf-8")
        self.assertIn("-A videocreate_task worker", start_sh)
        self.assertIn("-Q us_videocreate_queue", start_sh)
        self.assertNotIn("us_videointent_queue", start_sh)

    def test_runtime_import_without_torch(self):
        script = r"""
import json, sys
sys.modules["torch"] = None
import videocreate_task
from celery_worker import celery_app

print(json.dumps({
    "has_intent_task": "task_video_intent" in celery_app.tasks,
    "has_create_task": "task_video_create" in celery_app.tasks,
    "routes": celery_app.conf.task_routes,
    "torch_is_none": videocreate_task.torch is None,
}))
"""
        with tempfile.TemporaryDirectory(prefix="create-test-") as td:
            env = {
                **os.environ,
                "PYTHONPATH": str(BUILD_ASSETS_DIR),
                "VIDEOCREATE_LOG_FILE": os.path.join(td, "videocreate.log"),
                "VIDEOCREATE_OUTPUT_DIR": os.path.join(td, "videos"),
                "HTMLVIDEO_SKIP_STARTUP_INIT": "1",
            }
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(BUILD_ASSETS_DIR),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
            res = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(res["has_intent_task"])
        self.assertTrue(res["has_create_task"])
        self.assertEqual(res["routes"], {"task_video_create": {"queue": "us_videocreate_queue"}})
        self.assertTrue(res["torch_is_none"])


if __name__ == "__main__":
    unittest.main()
