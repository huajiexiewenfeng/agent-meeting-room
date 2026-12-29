"""Optional, local speech adapters. No network, model downloads or audio temp files."""
import io
from pathlib import Path
import re
import struct
import threading
import wave

from rooms import Problem, num, require, text

RATE = 16000
MAX_SECONDS = 60
MAX_BYTES = 44 + RATE * 2 * MAX_SECONDS
MAX_TURN_BYTES = 44 + RATE * 2 * 24
MIME = 'audio/wav'


def pcm(data):
    """Only the browser encoder's mono PCM format is accepted for inline audio."""
    n = len(data) - 44
    require(RATE // 2 <= n <= MAX_BYTES - 44 and n % 2 == 0, '语音长度应为 0.25 至 60 秒', 400)
    header = struct.pack('<4sI8sIHHIIHH4sI', b'RIFF', n + 36, b'WAVEfmt ', 16,
                         1, 1, RATE, RATE * 2, 2, 16, b'data', n)
    require(data[:44] == header, '语音需要单声道 16 kHz、16 位 PCM WAV', 415)
    return memoryview(data)[44:]


def answer(db, uid, req):
    """Never read back arbitrary text, another conversation or a private consultation."""
    mid = num(req, 'id')
    if req.get('scope') == 'room':
        row = db.get("""SELECT e.body FROM events e
            JOIN seats a ON a.rid=e.rid AND a.id=e.author AND a.device<>''
            JOIN seats s ON s.rid=e.rid AND s.uid=? AND s.device='' AND s.active
            WHERE e.rid=? AND e.seq=? AND e.kind='message'""", uid, text(req, 'room', 32), mid)
    elif req.get('scope') == 'dm' and 'question' in req:
        # Autoplay is narrower than manual listening. Match this exact turn in
        # the viewer's own conversation, including the listener's original lane.
        row = db.get("""SELECT a.body FROM private_messages a
            JOIN private_threads t ON a.tid=t.id
            JOIN private_messages q ON q.id=a.ref AND q.tid=a.tid AND q.lane=a.lane
            WHERE a.id=? AND t.viewer=? AND t.bot=? AND a.outbound=0 AND a.state='done'
            AND q.id=? AND q.continuous=1 AND q.outbound=1 AND q.state='done'""",
            mid, uid, num(req, 'bot'), num(req, 'question'))
    elif req.get('scope') == 'dm':
        row = db.get("""SELECT m.body FROM private_messages m
            JOIN private_threads t ON m.tid=t.id WHERE m.id=? AND t.viewer=? AND t.bot=?
            AND m.outbound=0 AND m.state='done'""", mid, uid, num(req, 'bot'))
    else:
        row = None
    require(row, '没有可朗读的 AI 回答', 404)
    return row['body']


def sentences(body):
    # Keep the first audible sentence short. Do not read out code blocks or URLs.
    body = re.sub(r'\x60{3}[\s\S]*?(?:\x60{3}|$)|https?://[^\s。，？！；、]+', '（详见文字）', body, flags=re.I)
    body = re.sub(r'[\x60#*_>|~]', ' ', body)
    body = re.sub(r'[ \t]+', ' ', body).strip()
    parts = []
    # Split at natural pauses. Keep a list number with its text (and decimals
    # intact), so the next numbered point isn't read before a synthesis gap.
    for sentence in re.split(r'(?<=[。？！?!；;])|\n+|(?<=\.)[ \t]+', body):
        sentence = sentence.strip()
        if not re.search(r'\w', sentence):
            continue
        if parts and re.fullmatch(r'[0-9]{1,5}\.', parts[-1]):
            sentence = parts.pop() + ' ' + sentence
        numbered = re.match(r'(?:\d+[.、）)]|[一二三四五六七八九十]+、)', sentence)
        # Bound each request rather than truncating the answer. Keep an early
        # comma as the first break. Subsequent clips can be generated ahead.
        while sentence:
            end = len(sentence)
            if end > 32:
                pause = re.search(r'[，,、]', sentence[9:32])
                if pause:
                    end = 9 + pause.end()
                elif end > 72:
                    end = max(40, sentence.rfind(' ', 40, 72))
            piece = sentence[:end].strip()
            sentence = sentence[end:].strip()
            if not re.search(r'\w', piece):
                continue
            if (parts and not numbered and (len(parts)>1 or len(parts[0])<7)
                    and len(parts[-1])+len(piece)<32):
                parts[-1] += ' ' + piece
            else:
                parts.append(piece)
    require(parts, '这条消息没有可朗读的文字', 400)
    return parts


class Speech:
    """Blocking work runs outside the SQLite lock, one bounded request per engine."""
    def __init__(self, recognize=None, synthesize=None, chinese=None):
        self.chinese = chinese
        self.recognize = recognize
        self.synthesize = synthesize
        self.asr_lock = threading.Lock()
        self.tts_lock = threading.Lock()

    def capabilities(self):
        return dict(asr=bool(self.recognize), tts=bool(self.synthesize), maxSeconds=MAX_SECONDS)

    def transcribe(self, data, language='auto'):
        samples = pcm(data)
        require(self.recognize, '此服务器未启用语音转写，可以手动填写文字', 503)
        require(self.asr_lock.acquire(timeout=3), '转写繁忙，请稍后重试', 429)
        try:
            recognizer=self.chinese if language=='zh' and self.chinese else self.recognize
            transcript = recognizer(samples).strip()
            require(transcript and re.search(r'\w', transcript), '没有听清，请重录或手动填写', 422)
            return text(dict(transcript=transcript), 'transcript', 4000)
        except Problem:
            raise
        except Exception:
            raise Problem('转写失败，请重试或手动填写', 503) from None
        finally:
            self.asr_lock.release()

    def speak(self, words, floor=None, part=0):
        require(self.synthesize, '此服务器未启用语音合成', 503)
        require(self.tts_lock.acquire(timeout=12 if floor is not None else 3), '朗读繁忙，请稍后重试', 429)
        try:
            if floor is None:
                return self.synthesize(words)
            # One shared, bounded window per speaking turn, including the next
            # prefetched clip. A slow listener may request an evicted clip again.
            clips = floor.setdefault('clips', {})
            if part not in clips:
                audio = self.synthesize(words)
                if len(clips) >= 4:
                    del clips[next(iter(clips))]
                clips[part] = audio
            return clips[part]
        except Exception:
            raise Problem('朗读暂不可用，请查看文字回答', 503) from None
        finally:
            self.tts_lock.release()


def local(asr_dir=None, tts_dir=None, threads=3):
    """Opt-in only. Without models the server still needs just the standard library."""
    if not asr_dir and not tts_dir:
        return Speech()
    import numpy as np
    import sherpa_onnx as so

    def model(root, name):
        path = Path(root) / name
        if not path.is_file():
            raise FileNotFoundError(path)
        return str(path)

    recognize = synthesize = chinese = None
    if asr_dir:
        def load(language):
            return so.OfflineRecognizer.from_sense_voice(
                model=model(asr_dir, 'model.int8.onnx'), tokens=model(asr_dir, 'tokens.txt'),
                num_threads=threads, language=language, use_itn=True)
        auto,zh=load('auto'),None

        def chinese(raw):
            nonlocal zh
            if zh is None:
                zh=load('zh')
            return recognize(raw,zh)

        def recognize(raw,asr=auto):
            samples = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
            # Long recordings are split at a quiet boundary, never at an arbitrary byte.
            result = []
            while len(samples):
                cut = len(samples)
                if cut > 25 * RATE:
                    windows = samples[20 * RATE:25 * RATE].reshape(-1, RATE // 20)
                    cut = 20 * RATE + int(np.argmin((windows ** 2).mean(axis=1))) * (RATE // 20)
                clip, samples = samples[:cut], samples[cut:]
                if np.max(np.abs(clip)) < 0.003:
                    continue
                stream = asr.create_stream()
                stream.accept_waveform(RATE, clip)
                asr.decode_stream(stream)
                result.append(stream.result.text.strip())
            return ' '.join(result)

    if tts_dir:
        cfg = so.OfflineTtsConfig(
            model=so.OfflineTtsModelConfig(
                vits=so.OfflineTtsVitsModelConfig(
                    model=model(tts_dir, 'model.onnx'), lexicon=model(tts_dir, 'lexicon.txt'),
                    tokens=model(tts_dir, 'tokens.txt')),
                num_threads=threads),
            rule_fsts=','.join(model(tts_dir, x) for x in ['date.fst', 'number.fst']))
        if not cfg.validate():
            raise ValueError('语音合成模型配置错误')
        tts = so.OfflineTts(cfg)

        def synthesize(words):
            audio = tts.generate(words, sid=0, speed=1.05)
            samples = np.asarray(audio.samples)
            if not samples.size or samples.size > audio.sample_rate * MAX_SECONDS:
                raise ValueError('意外的语音长度')
            output = io.BytesIO()
            with wave.open(output, 'wb') as dest:
                dest.setparams((1, 2, audio.sample_rate, 0, 'NONE', ''))
                dest.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
            return output.getvalue()

    return Speech(recognize, synthesize, chinese)
