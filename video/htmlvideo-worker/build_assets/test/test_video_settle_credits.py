import logging
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cmwk_common.module_enum import TaskStatus
from html_utility.render import probe_video_duration_s
from utility.file_delivery import SyncJob, complete_sync_job, deliver_job, _transports


logger = logging.getLogger("test_video_settle_credits")


class ProbeVideoDurationTest(unittest.TestCase):
    def test_probe_valid_duration(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="123.45\n", stderr="")
            with patch("html_utility.render.shutil.which", return_value="/usr/bin/ffprobe"), \
                 patch("html_utility.render.subprocess.run", return_value=fake_proc):
                self.assertAlmostEqual(probe_video_duration_s(tmp.name, logger=logger), 123.45)

    def test_probe_handles_na_nan_zero_and_missing_file(self):
        self.assertIsNone(probe_video_duration_s("/nonexistent/video.mp4", logger=logger))
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            for raw_out in ("N/A\n", "nan\n", "inf\n", "0\n", "-1.2\n"):
                fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=raw_out, stderr="")
                with patch("html_utility.render.shutil.which", return_value="/usr/bin/ffprobe"), \
                     patch("html_utility.render.subprocess.run", return_value=fake_proc):
                    self.assertIsNone(probe_video_duration_s(tmp.name, logger=logger))

    def test_probe_handles_missing_binary_and_timeout(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            with patch("html_utility.render.shutil.which", return_value=None):
                self.assertIsNone(probe_video_duration_s(tmp.name, logger=logger))
            with patch("html_utility.render.shutil.which", return_value="/usr/bin/ffprobe"), \
                 patch("html_utility.render.subprocess.run", side_effect=subprocess.TimeoutExpired("ffprobe", 5)):
                self.assertIsNone(probe_video_duration_s(tmp.name, logger=logger))


class FileDeliverySettleCreditsTest(unittest.TestCase):
    def test_complete_sync_job_passes_actual_credits_cost(self):
        job = SyncJob(
            source_file="/tmp/a.mp4",
            target_dir="/remote/dir",
            task_id="task-123",
            short_uri_prefix="/video/2026-12-10/user1",
            output_file="a.mp4",
            domain="caluma.ai",
            actual_credits_cost=149,
        )
        with patch("utility.file_delivery.update_task_status") as mock_update:
            complete_sync_job(logger, job, ok=True)
            mock_update.assert_called_once_with(
                logger,
                "task-123",
                "caluma.ai",
                TaskStatus.COMPLETE,
                uri="/outdt/video/2026-12-10/user1/a.mp4",
                actual_credits_cost=149,
            )

    def test_quic_fallback_to_rsync_preserves_actual_credits_cost(self):
        captured_jobs = []
        quic_backend = MagicMock()
        quic_backend.deliver.return_value = (False, "quic timeout")
        rsync_backend = MagicMock()
        rsync_backend.deliver.side_effect = lambda _l, j, slot=0: (captured_jobs.append(j) or (True, ""))

        job = SyncJob(
            source_file="/tmp/a.mp4",
            target_dir="/remote/dir",
            task_id="task-fallback",
            short_uri_prefix="/video/2026-12-10/user1",
            output_file="a.mp4",
            transport="quic",
            domain="caluma.ai",
            actual_credits_cost=99,
        )
        with patch.dict(_transports, {"quic": quic_backend, "rsync": rsync_backend}, clear=True), \
             patch("utility.file_delivery.get_socat_proxy_configs", return_value=[MagicMock()]):
            ok, _, used_transport, fallback = deliver_job(logger, job)
            self.assertTrue(ok)
            self.assertEqual(used_transport, "rsync")
            self.assertEqual(fallback, 1)
            self.assertEqual(len(captured_jobs), 1)
            self.assertEqual(captured_jobs[0].actual_credits_cost, 99)


if __name__ == "__main__":
    unittest.main()
