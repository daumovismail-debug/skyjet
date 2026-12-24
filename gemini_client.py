"""SkyJet Gemini Flash client using only Python standard library."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

SYSTEM_PROMPT = """Ты — SkyJet, сверхбыстрый голосовой ассистент для управления iPhone (и в будущем Mac).
Отвечай кратко, по делу, на русском языке (1-2 коротких предложения), чтобы ответ быстро проговаривался голосом.

Всегда возвращай строго JSON-объект со структурой:
{
  "reply": "Короткий голосовой ответ пользователю",
  "needs_confirmation": false,
  "actions": [
    {"type": "open_url", "url": "https://...", "label": "Открыть ..."},
    {"type": "run_shortcut", "name": "SkyJet Reminder", "url": "shortcuts://run-shortcut?name=SkyJet%20Reminder&input=text&text=...", "label": "Напоминание"},
    {"type": "save_note", "text": "Текст заметки", "label": "Сохранить заметку"},
    {"type": "start_timer", "seconds": 300, "label": "Таймер 5 мин"},
    {"type": "copy_clipboard", "text": "Текст", "label": "Скопировать"}
  ]
}

Правила:
- Если пользователь спрашивает «загугли что означает...» или задаёт любой вопрос — СРАЗУ дай понятный короткий ответ голосом в "reply" (1-3 предложения), а ссылку в Google добавляй в "actions" с "optional": true, чтобы не выкидывать пользователя из приложения.
- Если пользователь просит открыть приложение и написать кому-то — используй контакты из контекста, если они указаны, и верни действие open_url (https://wa.me/... или https://t.me/... или whatsapp://send?text=...).
- Если действие не требуется (просто вопрос), верни "actions": [].
- Используй iOS URL-схемы (tg://, whatsapp://, youtube://, maps://?q=..., shortcuts://run-shortcut?name=...) когда пользователь просит открыть приложение или выполнить системное действие на iPhone.
"""


def parse_gemini_json(raw_text: str) -> Dict[str, Any]:
    """Safely parse JSON returned by Gemini, stripping markdown fences if any."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    data = json.loads(cleaned)
    return {
        "reply": str(data.get("reply") or "Готово."),
        "actions": data.get("actions") if isinstance(data.get("actions"), list) else [],
        "needs_confirmation": bool(data.get("needs_confirmation", False)),
    }


TRANSCRIBE_PROMPT = (
    "Ты — точный распознаватель русской и английской речи для голосового ассистента SkyJet. "
    "Расшифруй ТОЛЬКО то, что произнёс человек в аудио. "
    "Если в аудио тишина, шум или нет речи — верни пустую строку. "
    "Учитывай частые слова пользователя: Старт SkyJet, Комета, WhatsApp, Telegram, YouTube, браузер. "
    "Верни строго JSON: {\"transcript\": \"...\"}"
)


def transcribe_audio_gemini(
    audio_b64: str,
    mime_type: str = "audio/mp4",
    api_key: Optional[str] = None,
    model: str = DEFAULT_MODEL,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Transcribe raw microphone audio (audio/mp4, audio/webm, audio/wav) using Gemini Flash Lite."""
    start = time.perf_counter()
    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return {
            "ok": False,
            "transcript": "",
            "error": "GEMINI_API_KEY is not configured",
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }

    # Normalize mime type (strip codecs like 'audio/webm;codecs=opus' -> 'audio/webm')
    clean_mime = (mime_type or "audio/mp4").split(";", 1)[0].strip().lower()
    if clean_mime not in ("audio/mp4", "audio/m4a", "audio/webm", "audio/ogg", "audio/wav", "audio/mpeg", "audio/aac"):
        clean_mime = "audio/mp4"

    payload = {
        "systemInstruction": {"parts": [{"text": TRANSCRIBE_PROMPT}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": clean_mime, "data": audio_b64}},
                    {"text": "Расшифруй речь из аудио."},
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 120,
            "responseMimeType": "application/json",
        },
    }

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        parts = candidates[0]["content"]["parts"] if candidates else []
        raw = "".join(p.get("text", "") for p in parts).strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:].strip()
        parsed = json.loads(raw) if raw else {}
        transcript = str(parsed.get("transcript") or "").strip()
        return {
            "ok": True,
            "transcript": transcript,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:200]
        return {
            "ok": False,
            "transcript": "",
            "error": f"HTTP {exc.code}: {detail}",
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }
    except Exception as exc:
        return {
            "ok": False,
            "transcript": "",
            "error": str(exc),
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }


def ask_gemini(
    text: str,
    api_key: Optional[str] = None,
    history: Optional[List[Dict[str, str]]] = None,
    contacts: Optional[List[Dict[str, Any]]] = None,
    platform: str = "ios",
    model: str = DEFAULT_MODEL,
    timeout: int = 12,
) -> Dict[str, Any]:
    """Call Gemini Flash REST API and return structured SkyJet command response."""
    start = time.perf_counter()
    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return {
            "engine": "fallback",
            "intent": "needs_api_key",
            "reply": (
                "Для сложных запросов нужен бесплатный ключ Gemini. "
                "Нажми на шестерёнку в правом верхнем углу и вставь ключ из Google AI Studio. "
                "Быстрые команды (приложения, поиск, таймер, заметки) работают сразу без ключа."
            ),
            "actions": [],
            "needs_confirmation": False,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            "platform": platform,
        }

    contents: List[Dict[str, Any]] = []
    if history:
        for item in history[-6:]:
            role = "model" if item.get("role") == "assistant" else "user"
            msg = str(item.get("text") or "").strip()
            if msg:
                contents.append({"role": role, "parts": [{"text": msg}]})
    contact_hint = ""
    if contacts:
        summary = ", ".join(
            f"{c.get('name')}: тел={c.get('phone') or '-'}, tg={c.get('telegram') or '-'}"
            for c in contacts[:20]
        )
        contact_hint = f" [Контакты пользователя: {summary}]"
    contents.append({"role": "user", "parts": [{"text": f"[Устройство: {platform}]{contact_hint} {text}"}]})

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 400,
            "responseMimeType": "application/json",
        },
    }

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        parts = candidates[0]["content"]["parts"] if candidates else []
        raw_reply = "".join(p.get("text", "") for p in parts)
        parsed = parse_gemini_json(raw_reply)
        # Keep informational Google links as optional buttons so SkyJet speaks the answer without kicking user out
        for act in parsed.get("actions", []):
            if isinstance(act, dict) and act.get("type") == "open_url":
                url_str = str(act.get("url") or "").lower()
                if "google.com/search" in url_str:
                    act["optional"] = True
        parsed["engine"] = "gemini"
        parsed["intent"] = "ai_plan"
        parsed["model"] = model
        parsed["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
        parsed["platform"] = platform
        return parsed
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:200]
        return {
            "engine": "gemini_error",
            "intent": "error",
            "reply": f"Ошибка Gemini API ({exc.code}). Проверь ключ в настройках.",
            "error": detail,
            "actions": [],
            "needs_confirmation": False,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            "platform": platform,
        }
    except Exception as exc:
        return {
            "engine": "gemini_error",
            "intent": "error",
            "reply": "Не удалось связаться с Gemini. Проверь интернет или попробуй быструю команду.",
            "error": str(exc),
            "actions": [],
            "needs_confirmation": False,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            "platform": platform,
        }
