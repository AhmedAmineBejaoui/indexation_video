from flask import Flask, render_template, request, jsonify, send_file
import os
import threading
import ffmpeg
import speech_recognition as sr
from pydub import AudioSegment
from collections import Counter
import time
import json
import tempfile
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = "uploads"
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # 500MB

FRAMES_FOLDER = "static/frames"
AUDIO_OUTPUT = "static/output_audio.wav"
RESULTS_FILE = "static/results.json"

# Initialisation des dossiers
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(FRAMES_FOLDER, exist_ok=True)

# État global du traitement
processing_status = {}
results_data = {}

def get_video_metadata(video_path):
    try:
        probe = ffmpeg.probe(video_path)
        video_stream = next(s for s in probe['streams'] if s['codec_type'] == 'video')
        return {
            'duration': float(video_stream['duration']),
            'resolution': f"{video_stream['width']}x{video_stream['height']}",
            'codec': video_stream['codec_name']
        }
    except Exception as e:
        print(f"Erreur métadonnées: {str(e)}")
        return {}

def extract_frames(video_path, output_folder, frame_interval):
    try:
        metadata = get_video_metadata(video_path)
        frame_rate = int(metadata.get('duration', 30))
        
        frames = []
        for i in range(0, int(metadata['duration'] * frame_rate), frame_interval):
            frame_path = os.path.join(output_folder, f"frame_{i:06d}.jpg")
            (
                ffmpeg.input(video_path, ss=i/frame_rate)
                .output(frame_path, vframes=1, loglevel="error")
                .run(overwrite_output=True)
            )
            frames.append(f"/static/frames/{os.path.basename(frame_path)}")
        return frames
    except Exception as e:
        print(f"Erreur extraction frames: {str(e)}")
        return []

def analyze_audio(audio_path):
    recognizer = sr.Recognizer()
    audio = AudioSegment.from_wav(audio_path)
    chunks = audio[::10000]  # 10 second chunks
    
    keywords = Counter()
    for i, chunk in enumerate(chunks):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temp_file:
            temp_path = temp_file.name

        try:
            chunk.export(temp_path, format="wav")
            with sr.AudioFile(temp_path) as source:
                audio_data = recognizer.record(source)
                text = recognizer.recognize_google(audio_data, language='fr-FR')
                keywords.update(text.lower().split())
        except Exception as e:
            print(f"Erreur reconnaissance: {str(e)}")
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
    
    total = sum(keywords.values())
    if total == 0:
        return {}

    return {word: (count/total)*100 for word, count in keywords.items()}

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload():
    if 'video' not in request.files:
        return jsonify({'error': 'Aucun fichier reçu'}), 400
    
    file = request.files['video']
    filename = secure_filename(file.filename)
    save_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(save_path)
    
    processing_status[filename] = {
        'status': 'processing',
        'progress': 0,
        'start_time': time.time()
    }
    
    threading.Thread(target=process_video, args=(save_path, filename)).start()
    return jsonify({'message': 'Traitement démarré', 'filename': filename})

@app.route('/results/<filename>')
def get_results(filename):
    if filename in results_data:
        return jsonify(results_data[filename])
    return jsonify({'error': 'Aucun résultat trouvé'}), 404

@app.route('/download/<type>')
def download(type):
    if type == 'report':
        return send_file(RESULTS_FILE, as_attachment=True)
    return jsonify({'error': 'Type non supporté'}), 400

def process_video(video_path, filename):
    try:
        metadata = get_video_metadata(video_path)
        
        # Extraction des frames
        processing_status[filename]['progress'] = 30
        frames = extract_frames(video_path, FRAMES_FOLDER, 60)
        
        # Extraction audio
        processing_status[filename]['progress'] = 60
        (
            ffmpeg.input(video_path)
            .output(AUDIO_OUTPUT, ac=1, ar=16000, loglevel="error")
            .run(overwrite_output=True)
        )
        
        # Analyse audio
        processing_status[filename]['progress'] = 80
        keywords = analyze_audio(AUDIO_OUTPUT)
        
        # Sauvegarde des résultats
        results_data[filename] = {
            'metadata': metadata,
            'frames': frames,
            'keywords': keywords,
            'audio': '/static/output_audio.wav',
            'processing_time': time.time() - processing_status[filename]['start_time']
        }
        
        with open(RESULTS_FILE, 'w') as f:
            json.dump(results_data[filename], f)
        
        processing_status[filename] = {
            'status': 'completed',
            'progress': 100
        }
        
    except Exception as e:
        processing_status[filename] = {
            'status': 'error',
            'error': str(e)
        }

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)