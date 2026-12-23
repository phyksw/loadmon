# -*- coding: utf-8 -*-
"""받아쓰기: 녹음 파일을 이 PC 안에서 글로 바꾼다. 소리도 글도 밖으로 나가지 않는다.
이미 받아 둔 모델만 쓴다(새로 내려받지 않는다). 모델이 없으면 까닭을 알려 주고 멈춘다."""
import importlib.util
import os
import pathlib
import threading
import time

os.environ.setdefault("HF_HUB_OFFLINE", "1")          # 모델을 찾으러 인터넷에 나가지 않게
SIZES = ("small", "medium", "large-v3", "base")
WIN_H = "글 칸에서 Win+H(윈도우 받아쓰기)를 쓸 수 있지만, 소리가 마이크로소프트로 나가니 사내 기밀은 말하지 않는다"
_models, _lock = {}, threading.Lock()


def cached(size):
    """그 크기의 모델이 이 PC에 받아져 있나"""
    home = pathlib.Path(os.environ.get("HF_HOME") or pathlib.Path.home() / ".cache" / "huggingface")
    folder = pathlib.Path(os.environ.get("HF_HUB_CACHE") or home / "hub") / f"models--Systran--faster-whisper-{size}" / "snapshots"
    return folder.is_dir() and any(folder.glob("*/model.bin"))


def status():
    """받아쓰기를 쓸 수 있나: {'됨', '까닭', '모델'(받아져 있는 크기들)}"""
    if importlib.util.find_spec("faster_whisper") is None:
        return {"됨": False, "까닭": "이 PC에 받아쓰기 프로그램(faster-whisper)이 없다. " + WIN_H, "모델": []}
    have = [s for s in SIZES if cached(s)]
    return {"됨": bool(have), "까닭": "" if have else "받아 둔 받아쓰기 모델이 없다. " + WIN_H, "모델": have}


def transcribe(path, size="small", device="cpu", hint=""):
    """녹음 파일 → {'글', '초'(녹음 길이), '걸린 초', '모델', '장치'}. hint = 잘 알아듣게 미리 알려 주는 낱말들"""
    state = status()
    if not state["됨"]:
        raise RuntimeError(state["까닭"])
    if size not in state["모델"]:
        size = state["모델"][0]
    from faster_whisper import WhisperModel
    began = time.time()
    with _lock:                                        # 한 번에 하나씩(모델은 켜 둔 채로 다시 쓴다)
        key = (size, device)
        if key not in _models:
            _models[key] = WhisperModel(size, device=device, compute_type="int8" if device == "cpu" else "float16", local_files_only=True)
        model, info, text = _models[key], None, ""
        for vad in (True, False):                      # 말 없는 구간 거르기가 안 되는 PC면 그냥 받아쓴다
            try:
                parts, info = model.transcribe(str(path), language="ko", beam_size=5, vad_filter=vad, initial_prompt=hint or None,
                                               condition_on_previous_text=False)
                text = " ".join(p.text.strip() for p in parts).strip()
                break
            except Exception:
                if not vad:
                    raise
    return {"글": text, "초": round(getattr(info, "duration", 0) or 0, 1), "걸린 초": round(time.time() - began, 1), "모델": size, "장치": device}


def hint(data, limit=60):
    """계획에 나오는 낱말(이름들)을 받아쓰기에 미리 알려 준다 — 장비·이용권 이름 같은 말을 덜 틀린다."""
    words, seen = [], set()
    for key in ("갖출 것", "작업", "마일스톤", "정할 것"):
        for row in data.get(key) or []:
            for word in str(row.get("이름") or "").replace(",", " ").split():
                if len(word) >= 2 and word not in seen:
                    seen.add(word)
                    words.append(word)
    for row in (data.get("담당") or {}).values():
        if row.get("역할") and row["역할"] not in seen:
            seen.add(row["역할"])
            words.append(row["역할"])
    return ", ".join(words[:limit])
