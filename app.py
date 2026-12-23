"""Local-only video indexing demo. No external audio service is used by default."""
import io
import json
import logging
import math
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import wave
from collections import Counter
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge

# Legacy tracked static artifacts are deliberately not served.
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=100 * 1024 * 1024,
                  MAX_FORM_PARTS=4, MAX_FORM_MEMORY_SIZE=500 * 1024,
                  TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"])
WORKSPACE = tempfile.TemporaryDirectory(prefix="video-index-")
JOB_ROOT = Path(WORKSPACE.name)
JOB_ID = re.compile(r"[A-Za-z0-9_-]{43}\Z")
FRAME_NAME = re.compile(r"frame_\d{4}\.jpg\Z")
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".avi", ".webm", ".mkv"}
MAX_JOBS = 8
MAX_DURATION = 600
MAX_FRAMES = 120
MAX_DIMENSION = 3840
INPUT_OPTS = ["-protocol_whitelist", "file,pipe", "-format_whitelist",
              "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi"]
jobs = {}
jobs_lock = threading.Lock()
# Development server access logs would disclose capability URLs. Log route names instead.
logging.getLogger("werkzeug").setLevel(logging.WARNING)


def media_command(args, timeout):
    return subprocess.run(args, check=True, capture_output=True, timeout=timeout).stdout


def get_video_metadata(video_path):
    probe = json.loads(media_command(
        ["ffprobe", "-v", "error", *INPUT_OPTS, "-show_format", "-show_streams",
         "-of", "json", str(video_path)], 15))
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    duration = float(probe.get("format", {}).get("duration") or video.get("duration"))
    width, height = int(video["width"]), int(video["height"])
    if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION:
        raise ValueError("invalid video duration")
    if not 0 < width <= MAX_DIMENSION or not 0 < height <= MAX_DIMENSION:
        raise ValueError("invalid video dimensions")
    return {"duration": duration, "resolution": f"{width}x{height}",
            "codec": str(video.get("codec_name", "unknown"))}, any(
                stream["codec_type"] == "audio" for stream in probe["streams"])


def extract_frames(source, directory):
    media_command(["ffmpeg", "-nostdin", "-v", "error", *INPUT_OPTS, "-i", str(source),
                   "-map", "0:v:0", "-an", "-vf", "fps=1/5:start_time=0:round=up", "-frames:v", str(MAX_FRAMES),
                   "-threads", "1", str(directory / "frame_%04d.jpg")], 90)
    return sorted(p.name for p in directory.glob("frame_*.jpg") if FRAME_NAME.fullmatch(p.name))


def extract_audio(source, directory):
    path = directory / "audio.wav"
    media_command(["ffmpeg", "-nostdin", "-v", "error", *INPUT_OPTS, "-i", str(source),
                   "-map", "0:a:0", "-vn", "-t", str(MAX_DURATION), "-ac", "1", "-ar", "16000",
                   "-c:a", "pcm_s16le", str(path)], 60)
    return path


def analyze_audio(audio_path):
    # Called only when both the operator and the uploader explicitly opt in.
    import speech_recognition as sr
    recognizer = sr.Recognizer()
    recognizer.operation_timeout = 10
    keywords = Counter()
    with wave.open(str(audio_path), "rb") as source:
        sample_rate = source.getframerate()
        for _ in range(math.ceil(source.getnframes() / (10 * sample_rate))):
            pcm = source.readframes(10 * sample_rate)
            if not pcm:
                break
            try:
                text = recognizer.recognize_google(
                    sr.AudioData(pcm, sample_rate, source.getsampwidth()), language="fr-FR")
                keywords.update(text.lower().split())
            except (sr.UnknownValueError, sr.RequestError):
                # Do not log transcripts or raw provider exceptions.
                continue
    total = sum(keywords.values())
    return {word: count / total * 100 for word, count in keywords.items()} if total else {}


def job_path(job_id):
    return JOB_ROOT / job_id


def find_job(job_id):
    if not JOB_ID.fullmatch(job_id):
        return None
    with jobs_lock:
        return jobs.get(job_id)


def process_video(job_id, source, transcribe):
    directory = job_path(job_id)
    started = time.monotonic()
    try:
        metadata, has_audio = get_video_metadata(source)
        frames = extract_frames(source, directory)
        audio = extract_audio(source, directory) if has_audio else None
        keywords = analyze_audio(audio) if transcribe and audio else {}
        result = {
            "metadata": metadata,
            "frames": [f"/artifact/{job_id}/{name}" for name in frames],
            "keywords": keywords,
            "audio": f"/artifact/{job_id}/audio.wav" if audio else None,
            "processing_time": time.monotonic() - started,
            "transcription_enabled": transcribe,
        }
        with jobs_lock:
            jobs[job_id] = {"status": "completed", "result": result}
    except Exception:
        # The error is intentionally generic: subprocess stderr may contain file names or content.
        with jobs_lock:
            jobs[job_id] = {"status": "error"}
        app.logger.warning("Video processing failed")


@app.after_request
def defensive_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    app.logger.info("Local request %s %s %d", request.method, request.endpoint or "not_found", response.status_code)
    return response


@app.errorhandler(RequestEntityTooLarge)
def upload_too_large(_error):
    return jsonify(error="Fichier trop volumineux (100 MB maximum)"), 413


@app.route("/")
def home():
    nonce = secrets.token_urlsafe(24)
    response = app.make_response(render_template("index.html", script_nonce=nonce,
                                                       transcription_available=os.getenv("ENABLE_GOOGLE_TRANSCRIPTION") == "1"))
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
        "img-src 'self'; media-src 'self'; connect-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )
    return response


@app.route("/upload", methods=["POST"])
def upload():
    # Local browser cross-origin requests should not start expensive work.
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin != request.host_url.rstrip("/")):
        return jsonify(error="Requête inter-origine refusée"), 403
    file = request.files.get("video")
    if file is None or not file.filename:
        return jsonify(error="Aucun fichier vidéo reçu"), 400
    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        return jsonify(error="Format vidéo non supporté"), 400
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)
    if size == 0:
        return jsonify(error="Fichier vidéo vide"), 400
    transcribe = request.form.get("transcribe") == "yes"
    if transcribe and os.getenv("ENABLE_GOOGLE_TRANSCRIPTION") != "1":
        return jsonify(error="La transcription Google est désactivée sur ce serveur"), 400
    with jobs_lock:
        if len(jobs) >= MAX_JOBS or any(j["status"] == "processing" for j in jobs.values()):
            return jsonify(error="Limite locale de traitements atteinte; attendez ou redémarrez la démo"), 429
        job_id = secrets.token_urlsafe(32)
        jobs[job_id] = {"status": "processing"}
    directory = job_path(job_id)
    try:
        directory.mkdir(mode=0o700)
        source = directory / ("source" + suffix)
        with source.open("xb") as output:
            file.save(output)
        if source.stat().st_size == 0:
            raise ValueError("empty upload")
        threading.Thread(target=process_video, args=(job_id, source, transcribe), daemon=True).start()
    except Exception:
        with jobs_lock:
            jobs[job_id] = {"status": "error"}
        return jsonify(error="Impossible de démarrer le traitement"), 400
    return jsonify(message="Traitement démarré", filename=job_id), 202


@app.route("/results/<job_id>")
def get_results(job_id):
    job = find_job(job_id)
    if job is None:
        return jsonify(error="Aucun résultat trouvé"), 404
    if job["status"] == "processing":
        return jsonify(status="processing"), 202
    if job["status"] == "error":
        return jsonify(error="Traitement vidéo échoué"), 422
    return jsonify(job["result"])


@app.route("/artifact/<job_id>/<name>")
def artifact(job_id, name):
    job = find_job(job_id)
    if job is None or job["status"] != "completed":
        abort(404)
    result = job["result"]
    if FRAME_NAME.fullmatch(name) and f"/artifact/{job_id}/{name}" in result["frames"]:
        return send_from_directory(job_path(job_id), name, mimetype="image/jpeg")
    if name == "audio.wav" and result["audio"] == f"/artifact/{job_id}/audio.wav":
        return send_from_directory(job_path(job_id), name, mimetype="audio/wav")
    abort(404)


@app.route("/download/report/<job_id>")
def download(job_id):
    job = find_job(job_id)
    if job is None or job["status"] != "completed":
        abort(404)
    report = io.BytesIO(json.dumps(job["result"], ensure_ascii=False).encode("utf-8"))
    return send_file(report, as_attachment=True, download_name="video-report.json", mimetype="application/json")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)
