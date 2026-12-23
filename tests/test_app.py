import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as demo


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = patch.object(demo, "JOB_ROOT", Path(self.tmp.name))
        root.start()
        self.addCleanup(root.stop)
        with demo.jobs_lock:
            demo.jobs.clear()
        self.client = demo.app.test_client()

    def post(self, content=b"fixture", name="video.mp4", **fields):
        return self.client.post("/upload", data={"video": (io.BytesIO(content), name), **fields})

    def test_home_and_headers(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("script-src 'nonce-", response.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn(b"cdnjs", response.data)
        self.assertNotIn(b"innerHTML", response.data)
        self.assertEqual(self.client.get("/", headers={"Host": "untrusted.example"}).status_code, 400)

    def test_upload_validation(self):
        self.assertEqual(self.client.post("/upload").status_code, 400)
        self.assertEqual(self.post(name="file.html").status_code, 400)
        self.assertEqual(self.post(content=b"").status_code, 400)
        self.assertEqual(self.client.post("/upload", headers={"Origin": "https://untrusted.example"},
                                         data={"video": (io.BytesIO(b"x"), "v.mp4")}).status_code, 403)
        with patch.dict(os.environ, {"ENABLE_GOOGLE_TRANSCRIPTION": "0"}):
            self.assertEqual(self.post(transcribe="yes").status_code, 400)
        with patch.dict(demo.app.config, {"MAX_CONTENT_LENGTH": 200}):
            self.assertEqual(self.post(content=b"x" * 201).status_code, 413)
        self.assertEqual(demo.jobs, {})

    def test_job_id_and_limit(self):
        with patch.object(demo.threading, "Thread") as thread:
            response = self.post(content=b"x" * 100000, name="../../private.mp4")
            self.assertEqual(response.status_code, 202)
            job = response.json["filename"]
            self.assertRegex(job, r"^[A-Za-z0-9_-]{43}$")
            args = thread.call_args.kwargs["args"]
            self.assertEqual(args, (job, Path(self.tmp.name) / job / "source.mp4", False))
            self.assertEqual(self.client.get("/results/" + job).status_code, 202)
            self.assertEqual(self.post().status_code, 429)
            self.assertEqual(self.client.get("/download/report/" + job).status_code, 404)
            self.assertEqual(self.client.get("/artifact/" + job + "/source.mp4").status_code, 404)
            self.assertEqual(self.client.get("/static/frames/frame_0001.jpg").status_code, 404)

    def test_transcription_requires_operator_and_uploader(self):
        with patch.dict(os.environ, {"ENABLE_GOOGLE_TRANSCRIPTION": "1"}), patch.object(demo.threading, "Thread") as thread:
            response = self.post(transcribe="yes")
            self.assertEqual(response.status_code, 202)
            self.assertIs(thread.call_args.kwargs["args"][2], True)

    def test_artifact_and_report_scoped_to_job(self):
        first, second = "A" * 43, "B" * 43
        for job, data in ((first, b"first"), (second, b"second")):
            path = demo.job_path(job)
            path.mkdir()
            (path / "frame_0001.jpg").write_bytes(data)
            (path / "source.mp4").write_bytes(b"not public")
            demo.jobs[job] = {"status": "completed", "result": {
                "frames": [f"/artifact/{job}/frame_0001.jpg"], "audio": None, "keywords": {},
                "metadata": {"codec": data.decode()}}}
        for job, expected in ((first, b"first"), (second, b"second")):
            response = self.client.get(f"/artifact/{job}/frame_0001.jpg")
            self.assertEqual(response.data, expected)
            response.close()
            self.assertEqual(self.client.get(f"/artifact/{job}/source.mp4").status_code, 404)
            response = self.client.get(f"/download/report/{job}")
            self.assertIn(expected, response.data)
            response.close()
        self.assertEqual(self.client.get("/results/" + "C" * 43).status_code, 404)
        self.assertEqual(self.client.get("/download/report").status_code, 404)

    def test_failed_worker_does_not_expose_details(self):
        job = "C" * 43
        demo.job_path(job).mkdir()
        demo.jobs[job] = {"status": "processing"}
        with patch.object(demo, "get_video_metadata", side_effect=ValueError("synthetic-sensitive-detail")):
            demo.process_video(job, demo.job_path(job) / "source.mp4", False)
        response = self.client.get("/results/" + job)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(b"synthetic-sensitive-detail", response.data)

    def test_local_video_processing(self):
        self.assertIsNotNone(shutil.which("ffmpeg"), "FFmpeg required for integration test")
        self.assertIsNotNone(shutil.which("ffprobe"), "ffprobe required for integration test")
        job = "D" * 43
        directory = demo.job_path(job)
        directory.mkdir()
        source = directory / "source.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x120:r=10",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "1",
                        "-c:v", "mpeg4", "-c:a", "aac", str(source)], check=True, timeout=20)
        demo.jobs[job] = {"status": "processing"}
        with patch.object(demo, "analyze_audio", side_effect=AssertionError("external service unexpectedly invoked")) as external:
            demo.process_video(job, source, False)
            external.assert_not_called()
        response = self.client.get("/results/" + job)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["metadata"]["resolution"], "160x120")
        self.assertGreater(len(response.json["frames"]), 0)
        self.assertEqual(response.json["keywords"], {})
        self.assertFalse(response.json["transcription_enabled"])
        audio = self.client.get(response.json["audio"])
        self.assertEqual(audio.status_code, 200)
        audio.close()


if __name__ == "__main__":
    unittest.main()
