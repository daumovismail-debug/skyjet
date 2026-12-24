"""SkyJet Gemini Flash client using only Python standard library."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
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
- Если пользователь просит «загугли ...», «найди ...», «посмотри ...» или задаёт любой вопрос — СРАЗУ прочитай приложенные результаты из интернета (если есть) и дай чёткий, живой, короткий ответ голосом в "reply" (1-3 предложения), чтобы пользователю НЕ пришлось самому читать браузер. Ссылку в Google добавляй только с "optional": true.
- Если пользователь просит открыть приложение и написать кому-то — используй контакты из контекста, если они указаны, и верни действие open_url (https://wa.me/... или https://t.me/... или whatsapp://send?text=...).
- Если действие не требуется (просто вопрос), верни "actions": [].
- Используй iOS URL-схемы (tg://, whatsapp://, youtube://, maps://?q=..., shortcuts://run-shortcut?name=...) когда пользователь просит открыть приложение или выполнить системное действие на iPhone.
"""


def fetch_live_web_context(query: str, timeout: int = 4) -> List[str]:
    """Fetch live Russian snippets from Wikipedia RU + Google News RSS (free, no extra API key)."""
    clean_q = re.sub(
        r"^(?:открой\s+)?(?:загугли|погугли|найди|поищи|посмотри|узнай|гугл)\s+"
        r"(?:в\s+гугле\s+|в\s+интернете\s+|в\s+браузере\s+)?",
        "",
        (query or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    if not clean_q:
        return []

    snippets: List[str] = []
    # 1. Wikipedia RU search (great for definitions, concepts, people, places)
    try:
        wiki_q = re.sub(r"^(?:что\s+(?:это\s+)?означает|что\s+значит|что\s+такое|кто\s+такой)\s+(?:слово\s+)?", "", clean_q, flags=re.IGNORECASE).strip() or clean_q
        url = "https://ru.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": wiki_q, "format": "json", "srlimit": 2, "utf8": 1}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SkyJetVoice/2.2"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            items = json.loads(r.read().decode("utf-8", "ignore")).get("query", {}).get("search", [])
        for item in items:
            txt = re.sub(r"<[^>]+>", "", str(item.get("snippet") or "")).strip()
            if txt:
                snippets.append(f"Wikipedia ({item.get('title')}): {txt}")
    except Exception:
        pass

    # 2. Google News RU RSS (great for fresh events, rates, news, current info)
    try:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": clean_q, "hl": "ru", "gl": "RU", "ceid": "RU:ru"}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SkyJetVoice/2.2"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            root = ET.fromstring(r.read())
        for el in root.findall(".//item/title")[:3]:
            if el.text:
                snippets.append(f"Новости: {el.text.strip()}")
    except Exception:
        pass

    return snippets[:5]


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
    image_b64: Optional[str] = None,
    image_mime: str = "image/jpeg",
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

    web_hint = ""
    if re.search(
        r"\b(?:загугли|погугли|найди|поищи|посмотри|узнай|означает|значит|что такое|новости|курс|погода|сегодня|кто такой)\b",
        text,
        flags=re.IGNORECASE,
    ):
        web_items = fetch_live_web_context(text)
        if web_items:
            web_hint = " [Свежие данные из интернета: " + " | ".join(web_items) + "]"

    user_parts: List[Dict[str, Any]] = []
    if image_b64:
        clean_img_mime = (image_mime or "image/jpeg").split(";", 1)[0].strip().lower()
        user_parts.append({"inlineData": {"mimeType": clean_img_mime, "data": image_b64}})
    user_parts.append({"text": f"[Устройство: {platform}]{contact_hint}{web_hint} {text}"})
    contents.append({"role": "user", "parts": user_parts})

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
