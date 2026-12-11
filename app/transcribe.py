"""Local speech-to-text with faster-whisper. Audio never leaves the lab server."""
from __future__ import annotations

import threading

_model = None
_lock = threading.Lock()


def _get_model(cfg: dict):
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel

            w = cfg.get("whisper", {})
            _model = WhisperModel(
                w.get("model", "large-v3"),
                device=w.get("device", "cuda"),
                compute_type=w.get("compute_type", "float16"),
            )
    return _model


def _ts(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def transcribe(path: str, cfg: dict, names: list[str]) -> tuple[str, float]:
    """Return (timestamped transcript, audio duration in seconds)."""
    model = _get_model(cfg)
    hint = "연구실 미팅 녹음입니다. 참석자: " + ", ".join(names)
    vocab = cfg.get("vocabulary") or []
    if vocab:
        hint += ". 용어: " + ", ".join(vocab)

    segments, info = model.transcribe(
        path,
        language=cfg.get("language", "ko"),
        vad_filter=True,
        beam_size=5,
        initial_prompt=hint,
        condition_on_previous_text=False,  # 긴 녹음에서 같은 문장 반복(환각) 줄이기
    )
    lines = [f"[{_ts(s.start)}] {s.text.strip()}" for s in segments if s.text.strip()]
    return "\n".join(lines), info.duration
