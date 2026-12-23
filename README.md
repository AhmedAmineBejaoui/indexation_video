<!-- portfolio-language-guide -->
# indexation_video

**English** · [Deutsch](#deutsch) · [Français](#français)

Explore the indexation_video source code and existing documentation. · HTML

<details>
<summary>Deutsch</summary>

## Deutsch

Quellcode und vorhandene Dokumentation von indexation_video entdecken. · HTML

</details>

<details>
<summary>Français</summary>

## Français

Découvrir le code source et la documentation existante de indexation_video. · HTML

</details>

---


## Run a local demo

Python 3.11+ and FFmpeg/ffprobe must be installed locally. Use a virtual environment:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. This is a **single-process local demo**, not an authenticated multi-user service. Do not expose it through a public tunnel, reverse proxy, or production server. It does not serve the legacy tracked `static/` directory. Uploads and outputs are created in a private temporary directory and are retained only for the running process (an abnormal termination may leave files behind). Treat generated job links as sensitive capability links; anyone with a valid link and local access may retrieve that job's results. Existing repository assets and history are not modified.

The maximum request size is 100 MiB, duration 10 minutes, dimension 3840 pixels per side, one processing job at a time, up to eight retained jobs. Restarting the demo clears its job registry. Use only authorized media; resource limits and format restrictions are not a security sandbox for FFmpeg. Keep your system FFmpeg patched.

### Optional external transcription

By default, audio extraction is local and no external transcription requests are made. After reviewing Google's handling of audio and obtaining permission from the people recorded, an operator may install SpeechRecognition separately (`python -m pip install SpeechRecognition`) and start with `ENABLE_GOOGLE_TRANSCRIPTION=1 python app.py`. Only when the uploader also checks the opt-in box is extracted audio submitted to Google. This optional external service is not required for local analysis.

### API and tests

- `POST /upload`: multipart field `video`, optional opt-in field `transcribe=yes`; returns HTTP 202 and an opaque job identifier in the legacy `filename` key.
- `GET /results/<job_id>`: HTTP 202 while processing, 200 for completed results or 422 for a failed job.
- `GET /artifact/<job_id>/<name>`: only generated JPEG frames or WAV audio of a completed job.
- `GET /download/report/<job_id>`: per-job JSON report.

```sh
python -m unittest discover -s tests -v
```

Tests use temporary fixtures and synthesized video/audio only. No stored user media or external speech service is required.
