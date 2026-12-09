"""GPU/CPU Faster-Whisper STT + Multi-Voice Offline Marvel FRIDAY Neural TTS."""

import io
import os
from pathlib import Path
import re
import threading
import wave

import numpy as np

# Ensure Ollama's bundled CUDA 12 DLLs (cublas64_12.dll) are on Windows PATH before ctranslate2 loads
_OLLAMA_CUDA_DIRS = [
    Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v12")),
    Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v13")),
]
for _cdir in _OLLAMA_CUDA_DIRS:
    if _cdir.is_dir():
        _cstr = str(_cdir)
        if _cstr.lower() not in os.environ.get("PATH", "").lower():
            os.environ["PATH"] = _cstr + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(_cstr)
            except Exception:
                pass

try:
    from faster_whisper import WhisperModel
except Exception:
    WhisperModel = None

try:
    from piper import PiperVoice
    from piper.config import SynthesisConfig
except Exception:
    PiperVoice = None
    SynthesisConfig = None

try:
    import sherpa_onnx
    import soundfile as sf
except Exception:
    sherpa_onnx = None
    sf = None

BASE_DIR = Path(__file__).resolve().parent
VOICES_DIR = BASE_DIR / "voices"
POCKET_DIR = VOICES_DIR / "sherpa-onnx-pocket-tts-2026-01-26"
CUSTOM_REF_WAV = VOICES_DIR / "friday_custom_ref.wav"

# Curated offline neural voices: Krish's custom uploaded voice clone + fast Piper presets
VOICE_PRESETS = {
    "friday-custom": {
        "label": "Custom FRIDAY — Your Uploaded Studio Voice (Cloned)",
        "engine": "pocket-clone",
        "file": "friday_custom_ref.wav",
    },
    "mcu-tipperary": {
        "label": "MCU FRIDAY — Kerry Style (Southern Irish · Cork)",
        "file": "vctk.onnx",
        "speaker_id": 8,      # VCTK p283: 23yo Female, Cork/Munster Southern Ireland
        "length_scale": 0.93,
        "noise_scale": 0.62,
    },
    "mcu-dublin": {
        "label": "MCU FRIDAY — Warm Dublin Irish",
        "file": "vctk.onnx",
        "speaker_id": 58,     # VCTK p288: 22yo Female, Dublin Ireland
        "length_scale": 0.95,
        "noise_scale": 0.62,
    },
    "mcu-dublin-crisp": {
        "label": "MCU FRIDAY — Tactical Dublin Irish",
        "file": "vctk.onnx",
        "speaker_id": 56,     # VCTK p295: 23yo Female, Dublin Ireland
        "length_scale": 0.92,
        "noise_scale": 0.60,
    },
    "mcu-athlone": {
        "label": "MCU FRIDAY — Midlands Irish (Athlone)",
        "file": "vctk.onnx",
        "speaker_id": 41,     # VCTK p266: 22yo Female, Athlone Ireland
        "length_scale": 0.94,
        "noise_scale": 0.62,
    },
    "cori-hd": {
        "label": "Stark OS HD — Cori (22kHz Studio AI)",
        "file": "cori_high.onnx",
        "speaker_id": None,
        "length_scale": 0.95,
        "noise_scale": 0.65,
    },
    "alba-celtic": {
        "label": "Stark Celtic — Alba (Warm Celtic)",
        "file": "alba.onnx",
        "speaker_id": None,
        "length_scale": 0.95,
        "noise_scale": 0.65,
    },
    "prudence-ai": {
        "label": "Stark Tactical — Prudence (Calm Operator)",
        "file": "semaine.onnx",
        "speaker_id": 0,      # Semaine Prudence
        "length_scale": 0.95,
        "noise_scale": 0.65,
    },
    "friday-irish": {
        "label": "Classic Jenny — Clean British/Celtic",
        "file": "friday.onnx",
        "speaker_id": None,
        "length_scale": 0.96,
        "noise_scale": 0.65,
    },
    "mute": {
        "label": "Muted (Text Only)",
        "file": "",
        "speaker_id": None,
        "length_scale": 1.0,
        "noise_scale": 0.65,
    },
}


_WAKE_WORD_RE = r"(?:fridays?|fry\s*days?|fri[\s\-]+days?|frideys?|fraidays?)"


def extract_wake_command(transcript: str) -> tuple[bool, str]:
    """Detect wake word 'friday' in a spoken transcript and return (woke, remaining_command)."""
    raw = (transcript or "").strip()
    if not raw:
        return False, ""
    low = re.sub(r"\s+", " ", raw.lower()).strip()
    # Ignore casual calendar phrases like "on Friday", "next Friday", "this Friday", "last Friday"
    if re.search(r"\b(on|this|next|last|by|until|till|every)\s+fridays?\b[.!?]*$", low) and len(re.findall(_WAKE_WORD_RE, low)) == 1:
        return False, ""

    # 1. Leading optional greeting + "friday" + optional command
    m = re.match(
        rf"^[\s,.\-!?]*(?:(?:hey|hi|yo|ok|okay|hello|wake\s+up|listen)\s*[,.\-!?]*\s*)*(?:{_WAKE_WORD_RE}|fredd(?:y|ie))\b[\s,.:;\-!?]*(.*)$",
        raw,
        flags=re.IGNORECASE,
    )
    if m:
        cmd = m.group(1).strip(" ,.-!?")
        if re.fullmatch(r"(please|there|you\s+there|are\s+you\s+there|online|awake|boss)?[?.!]*", cmd, flags=re.IGNORECASE):
            cmd = ""
        return True, cmd

    # 2. "Friday" spoken amidst background room/TV audio or at end of a direct request:
    # Always inspect the LAST occurrence of "Friday" so preceding background TV chatter is discarded!
    matches = list(re.finditer(rf"\b{_WAKE_WORD_RE}\b", raw, flags=re.IGNORECASE))
    if matches:
        last_m = matches[-1]
        after = raw[last_m.end():].strip(" ,.:;-!?")
        if re.fullmatch(r"(please|there|you\s+there|are\s+you\s+there|online|awake|boss)?[?.!]*", after, flags=re.IGNORECASE):
            after = ""
        if after:
            return True, after

        # Nothing spoken after "Friday": check if user said a short single-clause question ending in ", Friday?"
        before = raw[:last_m.start()].strip()
        before = re.sub(r"[\s,]*(?:hey|hi|ok|okay|yo)$", "", before, flags=re.IGNORECASE).strip(" ,")
        if (
            before
            and not re.search(r"[.!?]", before)
            and len(before.split()) <= 9
            and re.match(r"^(what|who|where|when|why|how|can|could|please|turn|switch|go|open|read|list|find|search|send|beam|tell|show|check)\b", before, flags=re.IGNORECASE)
        ):
            return True, before

        return True, ""

    return False, ""


def list_voice_presets() -> list[dict]:
    out = []
    for vid, meta in VOICE_PRESETS.items():
        if vid == "mute":
            out.append({"id": vid, "label": meta["label"]})
        elif meta.get("engine") == "pocket-clone":
            if POCKET_DIR.is_dir() and CUSTOM_REF_WAV.is_file():
                out.append({"id": vid, "label": meta["label"]})
        elif (VOICES_DIR / meta["file"]).is_file():
            out.append({"id": vid, "label": meta["label"]})
    return out


class VoiceEngine:
    def __init__(self, whisper_model: str = "base.en"):
        self._model_name = whisper_model
        self._model = None
        self._device = "unloaded"
        self._pipers: dict[str, object] = {}
        self._pocket_tts = None
        self._pocket_ref_samples = None
        self._pocket_ref_sr = 24000
        self._lock = threading.Lock()
        self._tts_lock = threading.Lock()

    @property
    def device(self) -> str:
        return self._device

    def _load_cpu(self):
        with self._lock:
            m = WhisperModel(self._model_name, device="cpu", compute_type="int8")
            self._model = m
            self._device = "CPU int8"
            print(f"[STT] Loaded Faster-Whisper '{self._model_name}' on CPU int8", flush=True)
            return self._model

    def _ensure_whisper(self):
        if self._model is not None:
            return self._model
        if WhisperModel is None:
            raise RuntimeError("faster-whisper is not installed.")
        with self._lock:
            if self._model is not None:
                return self._model
            ollama_cuda = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v12"))
            if ollama_cuda.is_dir() and hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(str(ollama_cuda))
                except Exception:
                    pass
            try:
                m = WhisperModel(self._model_name, device="cuda", compute_type="float16")
                self._model = m
                self._device = "CUDA GPU"
                print(f"[STT] Loaded Faster-Whisper '{self._model_name}' on CUDA GPU", flush=True)
                return self._model
            except Exception as e:
                print(f"[STT] CUDA init skipped ({e}), using fast CPU int8", flush=True)
                m = WhisperModel(self._model_name, device="cpu", compute_type="int8")
                self._model = m
                self._device = "CPU int8"
                print(f"[STT] Loaded Faster-Whisper '{self._model_name}' on CPU int8", flush=True)
                return self._model

    def _ensure_piper(self, model_filename: str = "vctk.onnx"):
        if not model_filename or PiperVoice is None:
            return None
        if model_filename in self._pipers:
            return self._pipers[model_filename]
        mpath = VOICES_DIR / model_filename
        if not mpath.is_file():
            fallback = VOICES_DIR / "friday.onnx"
            if fallback.is_file():
                mpath = fallback
                model_filename = "friday.onnx"
            else:
                return None
        with self._tts_lock:
            if model_filename in self._pipers:
                return self._pipers[model_filename]
            # Keep at most 3 ONNX voice models cached in RAM
            while len(self._pipers) >= 3:
                oldest = next(iter(self._pipers))
                self._pipers.pop(oldest, None)
            pv = PiperVoice.load(str(mpath))
            self._pipers[model_filename] = pv
            print(f"[TTS] Loaded local Piper neural model ({mpath.name})", flush=True)
            return pv

    @staticmethod
    def _filter_segments(segments) -> str:
        hallucinations = {
            "thank you.", "thank you", "thanks for watching.", "thanks for watching",
            "you", ".", "..", "...", "subtitles by the amara.org community",
        }
        parts = []
        for s in segments:
            txt = (s.text or "").strip()
            if not txt:
                continue
            nsp = float(getattr(s, "no_speech_prob", 0.0) or 0.0)
            if nsp > 0.80 and txt.lower().strip(" !?,") in hallucinations:
                continue
            if nsp > 0.90:
                continue
            parts.append(txt)
        return " ".join(parts).strip()

    def _run_whisper(self, model, audio: np.ndarray, use_vad: bool, prompt: str | None) -> str:
        beam = 3 if self._device == "CUDA GPU" else 1
        kwargs = {
            "language": "en",
            "beam_size": beam,
            "initial_prompt": prompt,
            "condition_on_previous_text": False,
            "temperature": 0.0,
            "vad_filter": use_vad,
        }
        if use_vad:
            kwargs["vad_parameters"] = {
                "threshold": 0.25,
                "min_speech_duration_ms": 120,
                "min_silence_duration_ms": 480,
                "speech_pad_ms": 420,
            }
        try:
            segments, _info = model.transcribe(audio, **kwargs)
            return self._filter_segments(segments)
        except Exception as e:
            if self._device == "CUDA GPU" and any(k in str(e).lower() for k in ("cublas", "cudnn", "cuda")):
                print(f"[STT] CUDA runtime fallback ({e}) -> switching to CPU int8", flush=True)
                model = self._load_cpu()
                kwargs["beam_size"] = 1
                segments, _info = model.transcribe(audio, **kwargs)
                return self._filter_segments(segments)
            raise

    def transcribe_wav(self, wav_bytes: bytes, wake_hint: bool = False) -> str:
        model = self._ensure_whisper()
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sw != 2:
            raise RuntimeError(f"Unsupported WAV sample width: {sw}")
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            audio = audio.reshape(-1, ch).mean(axis=1)
        if len(audio) < int(sr * 0.16):
            return ""
        if sr != 16000:
            new_len = int(round(len(audio) * 16000 / sr))
            audio = np.interp(
                np.linspace(0, len(audio) - 1, new_len, dtype=np.float32),
                np.arange(len(audio), dtype=np.float32),
                audio,
            ).astype(np.float32)

        # Remove DC offset and measure true signal energy
        audio = audio - float(np.mean(audio))
        rms = float(np.sqrt(np.mean(audio * audio)))
        peak = float(np.max(np.abs(audio)))
        if rms < 0.0016 and peak < 0.008:
            return ""

        # Software Auto-Gain Control (boosts quiet phone mic capture up to ~-3 dBFS without harsh clipping)
        p98 = float(np.percentile(np.abs(audio), 98.5))
        gain = min(18.0, max(1.0, 0.72 / max(p98, 1e-4)))
        audio = np.clip(audio * gain, -0.98, 0.98).astype(np.float32)

        dur_s = len(audio) / 16000.0
        prompt = "Hey Friday. Friday." if wake_hint else None

        # Short wake clips skip VAD so unvoiced 'F' in 'Friday' is never clipped; longer clips try VAD first with non-VAD fallback
        if wake_hint and dur_s <= 6.0:
            return self._run_whisper(model, audio, use_vad=False, prompt=prompt)

        txt = self._run_whisper(model, audio, use_vad=True, prompt=prompt)
        if not txt and rms >= 0.0024 and dur_s <= 14.0:
            txt = self._run_whisper(model, audio, use_vad=False, prompt=prompt)
        return txt

    @staticmethod
    def _clean_for_speech(text: str) -> str:
        t = re.sub(r"```[\s\S]*?```", " code snippet ", text)
        t = re.sub(r"`([^`]+)`", r"\1", t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
        t = re.sub(r"\*([^*]+)\*", r"\1", t)
        t = re.sub(r"https?://\S+", "a link", t)
        t = re.sub(r"[#>_~|]", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        return t[:900]

    @staticmethod
    def _polish_wav_audio(raw_wav: bytes) -> bytes:
        """Normalize loudness + subtle high-clarity presence boost for crisp J6 playback."""
        try:
            with wave.open(io.BytesIO(raw_wav), "rb") as wf:
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            if len(samples) < 64:
                return raw_wav
            # Remove DC offset + subtle high-frequency air/presence pre-emphasis blend
            samples = samples - np.mean(samples)
            diff = np.empty_like(samples)
            diff[0] = 0.0
            diff[1:] = samples[1:] - samples[:-1]
            samples = samples + 0.14 * diff
            peak = float(np.max(np.abs(samples)))
            if peak > 10.0:
                samples = samples * (28500.0 / peak)
            pcm = np.clip(samples, -32767, 32767).astype(np.int16).tobytes()
            out = io.BytesIO()
            with wave.open(out, "wb") as wf_out:
                wf_out.setnchannels(1)
                wf_out.setsampwidth(2)
                wf_out.setframerate(sr)
                wf_out.writeframes(pcm)
            return out.getvalue()
        except Exception:
            return raw_wav

    def _ensure_pocket_clone(self):
        if self._pocket_tts is not None and self._pocket_ref_samples is not None:
            return self._pocket_tts
        if sherpa_onnx is None or sf is None or not POCKET_DIR.is_dir() or not CUSTOM_REF_WAV.is_file():
            return None
        with self._tts_lock:
            if self._pocket_tts is not None and self._pocket_ref_samples is not None:
                return self._pocket_tts
            pcfg = sherpa_onnx.OfflineTtsPocketModelConfig(
                lm_flow=str(POCKET_DIR / "lm_flow.onnx"),
                lm_main=str(POCKET_DIR / "lm_main.onnx"),
                encoder=str(POCKET_DIR / "encoder.onnx"),
                decoder=str(POCKET_DIR / "decoder.onnx"),
                text_conditioner=str(POCKET_DIR / "text_conditioner.onnx"),
                vocab_json=str(POCKET_DIR / "vocab.json"),
                token_scores_json=str(POCKET_DIR / "token_scores.json"),
                voice_embedding_cache_capacity=8,
            )
            tcfg = sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    pocket=pcfg,
                    num_threads=max(4, min(8, (os.cpu_count() or 8) // 2)),
                    provider="cpu",
                )
            )
            ref_s, ref_sr = sf.read(str(CUSTOM_REF_WAV), dtype="float32")
            self._pocket_ref_samples = ref_s
            self._pocket_ref_sr = int(ref_sr)
            self._pocket_tts = sherpa_onnx.OfflineTts(tcfg)
            print("[TTS] Loaded Custom FRIDAY Zero-Shot Voice Cloner (Pocket-TTS ONNX)", flush=True)
            return self._pocket_tts

    def synthesize_wav(self, text: str, voice_id: str = "friday-custom") -> bytes:
        vid = (voice_id or "friday-custom").strip()
        if vid == "mute":
            return b""
        clean = self._clean_for_speech(text)
        if not clean:
            return b""

        preset = VOICE_PRESETS.get(vid) or VOICE_PRESETS.get("friday-custom") or VOICE_PRESETS["mcu-tipperary"]
        if preset.get("engine") == "pocket-clone":
            ptts = self._ensure_pocket_clone()
            if ptts is not None:
                try:
                    # Ensure clean terminal punctuation so final words never clip
                    if clean[-1] not in ".!?":
                        clean = clean + "."
                    gcfg = sherpa_onnx.GenerationConfig()
                    gcfg.reference_audio = self._pocket_ref_samples
                    gcfg.reference_sample_rate = self._pocket_ref_sr
                    gcfg.num_steps = 5
                    gcfg.extra = {"frames_after_eos": "5"}
                    with self._tts_lock:
                        gen = ptts.generate(clean, gcfg)
                    arr = np.asarray(gen.samples, dtype=np.float32)
                    if len(arr) > 64:
                        pcm16 = np.clip(arr * 32767.0, -32767, 32767).astype(np.int16).tobytes()
                        buf_p = io.BytesIO()
                        with wave.open(buf_p, "wb") as wf_p:
                            wf_p.setnchannels(1)
                            wf_p.setsampwidth(2)
                            wf_p.setframerate(int(gen.sample_rate))
                            wf_p.writeframes(pcm16)
                        return self._polish_wav_audio(buf_p.getvalue())
                except Exception as e:
                    print(f"[TTS] Custom clone fallback ({e})", flush=True)
            preset = VOICE_PRESETS["mcu-tipperary"]

        piper = self._ensure_piper(preset["file"])
        if piper is None:
            return b""
        syn_cfg = None
        if SynthesisConfig is not None:
            syn_cfg = SynthesisConfig(
                speaker_id=preset.get("speaker_id"),
                length_scale=preset.get("length_scale", 0.94),
                noise_scale=preset.get("noise_scale", 0.63),
                normalize_audio=True,
            )
        buf = io.BytesIO()
        with self._tts_lock:
            with wave.open(buf, "wb") as wf:
                if syn_cfg is not None:
                    piper.synthesize_wav(clean, wf, syn_config=syn_cfg)
                else:
                    piper.synthesize_wav(clean, wf)
        return self._polish_wav_audio(buf.getvalue())
