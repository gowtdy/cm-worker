# -*- coding: utf-8 -*-
"""Unit & isolation tests for standalone videointent-worker."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class VideoIntentWorkerAuditTest(unittest.TestCase):
    def test_zero_heavy_imports(self):
        imports = _collect_imports(BUILD_ASSETS_DIR / "videointent_task.py")
        forbidden_prefixes = (
            "torch",
            "utility.gpu_util",
            "utility.file_delivery",
            "utility.socat_rsyc_util",
            "utility.quic_http_transport",
            "config.settings",
            "html_utility.create_pipeline",
            "html_utility.render",
            "html_utility.frame_html",
        )
        for mod in imports:
            for bad in forbidden_prefixes:
                self.assertFalse(
                    mod == bad or mod.startswith(bad + "."),
                    f"videointent_task.py must not import {mod!r}",
                )

    def test_dockerfile_and_compose_config(self):
        df = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("ARG BASE_IMAGE=python-image:0.4", df)
        self.assertIn("FROM ${BASE_IMAGE}", df)
        self.assertIn("@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}", df)
        self.assertIn("poppler-utils", df)
        self.assertIn("pypdf", df)
        self.assertIn("IS_SANDBOX=1", df)
        self.assertIn("CLAUDE_CONFIG_DIR=/app/log/claude", df)
        self.assertIn('CMD ["./start_videointent-task.sh"]', df)
        self.assertNotIn("/app/.claude/skills", df)

        compose = (SERVICE_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("name: videointent", compose)
        self.assertIn("image: videointent-worker-image:0.1", compose)
        self.assertIn("container_name: videointent-worker", compose)
        self.assertIn(".env_usmqdb", compose)
        self.assertIn(".env_modelkey", compose)
        self.assertIn(".env_videointent", compose)
        self.assertLess(compose.index(".env_modelkey"), compose.index(".env_videointent"))
        self.assertNotIn("nvidia", compose)
        self.assertNotIn("ssh_control", compose)
        self.assertNotIn("/mnt/ssh-keys", compose)

        modelkey_example = (SERVICE_ROOT / "conf" / "env_modelkey_example").read_text(encoding="utf-8")
        intent_example = (SERVICE_ROOT / "conf" / "env_videointent_example").read_text(encoding="utf-8")
        self.assertIn("ANTHROPIC_AUTH_TOKEN=", modelkey_example)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN=", intent_example)
        self.assertNotIn("MAIN_SERVER_HOST=", intent_example)
        self.assertNotIn("LOCAL_NGINX_HOST=", intent_example)

        start_sh = (BUILD_ASSETS_DIR / "start_videointent-task.sh").read_text(encoding="utf-8")
        self.assertIn("-A videointent_task worker", start_sh)
        self.assertIn("-Q us_videointent_queue", start_sh)
        self.assertNotIn("us_videocreate_queue", start_sh)

    def test_runtime_import_and_isolation(self):
        script = r"""
import json, os, sys, threading
sys.modules["torch"] = None
import videointent_task
from celery_worker import celery_app

rel1, full1 = videointent_task._resolve_intent_paths("u1", "taskA", "2026-12-21", 123)
rel2, full2 = videointent_task._resolve_intent_paths("u1", "taskB", "2026-12-21", 123)
thread_names = [t.name for t in threading.enumerate()]

print(json.dumps({
    "has_intent_task": "task_video_intent" in celery_app.tasks,
    "has_create_task": "task_video_create" in celery_app.tasks,
    "routes": celery_app.conf.task_routes,
    "delivery_threads": [n for n in thread_names if "file-delivery" in n],
    "dir1": os.path.dirname(full1),
    "dir2": os.path.dirname(full2),
    "rel1": rel1,
}))
"""
        with tempfile.TemporaryDirectory(prefix="intent-test-") as td:
            env = {
                **os.environ,
                "PYTHONPATH": str(BUILD_ASSETS_DIR),
                "VIDEOINTENT_LOG_FILE": os.path.join(td, "videointent.log"),
                "VIDEOINTENT_OUTPUT_DIR": os.path.join(td, "intents"),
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
        self.assertTrue(res["has_intent_task"])
        self.assertFalse(res["has_create_task"])
        self.assertEqual(res["routes"], {"task_video_intent": {"queue": "us_videointent_queue"}})
        self.assertEqual(res["delivery_threads"], [])
        self.assertNotEqual(res["dir1"], res["dir2"])
        self.assertTrue(res["rel1"].endswith("intent.json"))

    def test_intent_prompt_and_upload_http_fallback(self):
        from html_utility import intent as intent_mod
        from html_utility import claude_cli

        prompt = intent_mod._build_identify_intent_prompt("Buy quality companies.")
        self.assertFalse(prompt.lstrip().startswith("/"))
        self.assertNotIn("/aiflow-identify-intent", prompt)
        self.assertIn("Skill", claude_cli._PROFILES["intent"]["deny_tools"])
        self.assertEqual(claude_cli._PROFILES["intent"]["tools"], "")

        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = b"remote text payload"
        with tempfile.TemporaryDirectory() as empty_dir, \
             mock.patch.dict(os.environ, {
                 "HTMLVIDEO_UPLOADS_DIR": empty_dir,
                 "LOCAL_NGINX_HOST": "192.168.3.9",
                 "LOCAL_NGINX_PORT": "7089",
                 "HTMLVIDEO_UPLOAD_FETCH_TIMEOUT": "18",
             }, clear=False), \
             mock.patch("html_utility.intent.urllib.request.urlopen", return_value=fake_resp) as m_open:
            text = intent_mod.load_upload_content("/uploads/2026/a.txt", logger=mock.MagicMock())
            self.assertEqual(text, "remote text payload")
            m_open.assert_called_once_with("http://192.168.3.9:7089/uploads/2026/a.txt", timeout=18.0)

        with tempfile.TemporaryDirectory() as empty_dir, \
             mock.patch.dict(os.environ, {
                 "HTMLVIDEO_UPLOADS_DIR": empty_dir,
                 "LOCAL_NGINX_HOST": "https://files.example.com",
                 "LOCAL_NGINX_PORT": "7089",
                 "HTMLVIDEO_UPLOAD_FETCH_TIMEOUT": "18",
             }, clear=False), \
             mock.patch("html_utility.intent.urllib.request.urlopen", return_value=fake_resp) as m_open:
            text = intent_mod.load_upload_content("/uploads/2026/a.txt", logger=mock.MagicMock())
            self.assertEqual(text, "remote text payload")
            m_open.assert_called_once_with("https://files.example.com/uploads/2026/a.txt", timeout=18.0)


if __name__ == "__main__":
    unittest.main()
