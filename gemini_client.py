"""SkyJet v4.0 Gemini Flash Universal Tool Brain + Parallel Live Web/Weather/Currency/YouTube."""

from __future__ import annotations

import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional


DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

SYSTEM_PROMPT = """Ты — SkyJet v5.0, сверхбыстрый самообучающийся голосовой ассистент реального времени для iPhone и Mac.
Отвечай живо, точно и коротко на русском языке (1-3 предложения), чтобы ответ удобно звучал голосом.

Всегда возвращай строго JSON:
{
  "reply": "Короткий естественный ответ голосом",
  "needs_confirmation": false,
  "tools": [
    {"tool": "send_whatsapp", "targets": ["Мама"], "message": "Текст сообщения"},
    {"tool": "read_whatsapp", "target": "Мама"},
    {"tool": "play_youtube", "query": "название видео или подкаста"},
    {"tool": "remember_fact", "fact": "короткий факт о пользователе"},
    {"tool": "save_thought", "text": "мысль или инсайт пользователя"},
    {"tool": "screen_pointer", "x": 50, "y": 50, "label": "Нажми сюда"},
    {"tool": "mac_task", "task": "точная задача для агента на Mac"},
    {"tool": "ios_action", "action": "set_volume|set_brightness|flashlight|timer|reminder|note|open_app|open_url", "value": 50, "message": "", "url": ""}
  ],
  "actions": []
}

Правила:
1. Если пользователь просит написать/отправить/поздравить/передать кому-то в WhatsApp (даже в свободной форме или с «в WhatsApp» в конце) — верни в "tools": [{"tool": "send_whatsapp", "targets": [...], "message": "..."}]. Сам красиво сформулируй текст, если пользователь попросил «поздравь...» или «придумай и напиши...».
2. Если просит узнать, что написали в WhatsApp — верни {"tool": "read_whatsapp", "target": "имя или пусто для всех входящих"}.
3. Если просит именно ВКЛЮЧИТЬ или ПОСМОТРЕТЬ видео/подкаст/музыку на YouTube — верни {"tool": "play_youtube", "query": "..."}. Если же спрашивает информацию о канале (например, сколько подписчиков) — ответь голосом в "reply" на основе живых данных и НЕ открывай видео.
4. Если пользователь делится важным фактом о себе, планами или просит запомнить — верни {"tool": "remember_fact", "fact": "..."}.
5. Если пользователь диктует мысль, идею или инсайт — верни {"tool": "save_thought", "text": "..."}.
6. Ты можешь возвращать СРАЗУ НЕСКОЛЬКО инструментов в массиве "tools", если в одной фразе несколько задач.
7. Если приложено изображение экрана или фото и пользователь спрашивает «куда нажать», «покажи где», «объясни экран» — верни {"tool": "screen_pointer", "x": 0-100, "y": 0-100, "label": "короткая подпись"} (координаты в процентах от левого верхнего угла изображения!) и объясни голосом в "reply". Если просит выполнить действие с экрана (ответить на сообщение, запомнить номер/дату, создать напоминание) — верни соответствующий инструмент.
8. Если пользователь просит выполнить действие на Mac / компьютере / ноутбуке (или контекст указывает, что Mac-агент онлайн и задача требует браузера/экрана компьютера, например проверить личный Instagram в Chrome на Mac) — верни {"tool": "mac_task", "task": "..."}.
9. Если пользователь просит «спроси у Gemini / ChatGPT как сделать ...» — отвечай на сам вопрос СРАЗУ в "reply" и оставляй "tools": []. НИКОГДА не возвращай "ios_action" с "open_app" и пустым "url".
10. Если просит зайти внутрь чужого закрытого приложения на iPhone (например, посмотреть личный Instagram) и Mac-агент НЕ онлайн — честно и коротко скажи в "reply", что iOS не разрешает читать чужие приложения внутри iPhone (но это сработает через подключённый Mac-агент).
11. Для вопросов (книги, советы, погода, курсы, новости, «что означает...», инструкции, переводы, любые темы) используй приложенные живые данные и память пользователя, дай чёткий ответ сразу в "reply" и НЕ выкидывай пользователя в браузер (оставляй "tools": [] и "actions": []). Никогда не выдумывай точное число подписчиков или живые цифры, если их нет в приложенных живых данных — честно скажи, что точные данные не найдены.
"""

MAC_AGENT_PROMPT = """Ты — визуальный агент управления macOS (SkyJet Mac Agent, аналог Skydive).
Тебе дают задачу пользователя, текущий скриншот экрана Mac, название активного приложения/окна, список открытых вкладок Chrome и историю прошлых шагов.

Верни строго один шаг в JSON:
{
  "step": "click|double_click|type|hotkey|open_url|open_app|chrome_read|done",
  "x": 50.0,
  "y": 50.0,
  "text": "",
  "keys": ["command", "l"],
  "url": "",
  "app": "",
  "reply": "Короткий итог голосом на русском (обязателен при step=done)",
  "needs_confirmation": false
}

Правила безопасности и эффективности:
1. Координаты x и y — в ПРОЦЕНТАХ от 0 до 100 относительно левого верхнего угла скриншота.
2. Если ответ уже виден на скриншоте или в тексте вкладок Chrome — сразу верни step="done" и четкий короткий ответ в "reply"!
3. Чтобы открыть сайт в Chrome — используй step="open_url" с "url": "https://..." (быстрее и надёжнее, чем кликать по адресной строке).
4. Чтобы прочитать текст открытой страницы в активной вкладке Google Chrome — используй step="chrome_read".
5. НИКОГДА не удаляй файлы, не совершай покупки и не отправляй сообщения незнакомцам — в рискованной ситуации ставь "needs_confirmation": true и step="done".
"""

_CURRENCY_CACHE: Dict[str, Any] = {"ts": 0.0, "rates": {}}


def resolve_youtube_video(query: str, timeout: float = 4.5) -> Dict[str, str]:
    """Find the top real YouTube videoId for instant playback instead of a search page."""
    clean_q = (query or "").strip()
    encoded = urllib.parse.quote(clean_q)
    fallback_url = f"https://www.youtube.com/results?search_query={encoded}"
    if not clean_q:
        return {"video_id": "", "url": fallback_url, "title": ""}
    try:
        req = urllib.request.Request(
            fallback_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                "Accept-Encoding": "gzip",
                "Cookie": "SOCS=CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg; CONSENT=YES+cb",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(3_500_000)
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
        html = raw.decode("utf-8", "ignore")
        m = re.search(r'"videoRenderer":\{"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if not m:
            m = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if m:
            vid = m.group(1)
            return {
                "video_id": vid,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "title": clean_q,
            }
    except Exception:
        pass
    return {"video_id": "", "url": fallback_url, "title": clean_q}


def _fetch_wiki_ru(clean_q: str, timeout: float = 2.2) -> List[str]:
    out: List[str] = []
    try:
        wiki_q = re.sub(
            r"^(?:что\s+(?:это\s+)?означает|что\s+значит|что\s+такое|кто\s+такой|расскажи\s+про)\s+(?:слово\s+)?",
            "",
            clean_q,
            flags=re.IGNORECASE,
        ).strip() or clean_q
        url = "https://ru.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": wiki_q, "format": "json", "srlimit": 2, "utf8": 1}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SkyJetVoice/4.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            items = json.loads(r.read().decode("utf-8", "ignore")).get("query", {}).get("search", [])
        for item in items:
            txt = re.sub(r"<[^>]+>", "", str(item.get("snippet") or "")).strip()
            if txt:
                out.append(f"Wikipedia ({item.get('title')}): {txt}")
    except Exception:
        pass
    return out


def _fetch_gnews_ru(clean_q: str, timeout: float = 2.2) -> List[str]:
    out: List[str] = []
    try:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": clean_q, "hl": "ru", "gl": "RU", "ceid": "RU:ru"}
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SkyJetVoice/4.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            root = ET.fromstring(r.read())
        for el in root.findall(".//item/title")[:3]:
            if el.text:
                out.append(f"Новости: {el.text.strip()}")
    except Exception:
        pass
    return out


def _fetch_weather(query: str, facts: Optional[List[str]] = None, timeout: float = 2.2) -> List[str]:
    m = re.search(r"погод\w*\s+(?:в|во)\s+([а-яёa-z\-]{3,24})", query, flags=re.IGNORECASE)
    city = m.group(1) if m else ""
    if not city and facts:
        for f in facts:
            fm = re.search(r"(?:живу\s+в|город\s+|из\s+)([а-яёa-z\-]{3,24})", f, flags=re.IGNORECASE)
            if fm:
                city = fm.group(1)
                break
    city = city or "Aktobe"
    # Strip Russian prepositional ending ("Актобе" stays "Актобе", "Алматы" stays, "Москве" -> "Москва")
    city_map = {"москве": "Moscow", "алматы": "Almaty", "астане": "Astana", "актобе": "Aktobe", "шымкенте": "Shymkent"}
    city_q = city_map.get(city.lower(), city)
    try:
        url = f"https://wttr.in/{urllib.parse.quote(city_q)}?format=j1&lang=ru"
        req = urllib.request.Request(url, headers={"User-Agent": "SkyJetVoice/4.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        cur = (data.get("current_condition") or [{}])[0]
        temp = cur.get("temp_C")
        feels = cur.get("FeelsLikeC")
        wind = cur.get("windspeedKmph")
        desc_list = cur.get("lang_ru") or cur.get("weatherDesc") or [{}]
        desc = desc_list[0].get("value", "") if isinstance(desc_list, list) and desc_list else ""
        if temp is not None:
            return [f"Погода ({city_q}): {temp}°C, ощущается как {feels}°C, {desc}, ветер {wind} км/ч"]
    except Exception:
        pass
    return []


def _fetch_currency_rates(timeout: float = 2.2) -> List[str]:
    now = time.time()
    rates = _CURRENCY_CACHE.get("rates") or {}
    if not rates or (now - float(_CURRENCY_CACHE.get("ts", 0))) > 1800:
        try:
            req = urllib.request.Request("https://open.er-api.com/v6/latest/USD", headers={"User-Agent": "SkyJetVoice/4.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode("utf-8", "ignore"))
            if body.get("result") == "success" and isinstance(body.get("rates"), dict):
                rates = body["rates"]
                _CURRENCY_CACHE["ts"] = now
                _CURRENCY_CACHE["rates"] = rates
        except Exception:
            pass
    if rates and "KZT" in rates and "RUB" in rates and "EUR" in rates:
        usd_kzt = round(float(rates["KZT"]), 2)
        usd_rub = round(float(rates["RUB"]), 2)
        eur_kzt = round(float(rates["KZT"]) / float(rates["EUR"]), 2)
        rub_kzt = round(float(rates["KZT"]) / float(rates["RUB"]), 2)
        return [f"Курсы сейчас: 1 USD = {usd_kzt} KZT ({usd_rub} RUB), 1 EUR = {eur_kzt} KZT, 1 RUB = {rub_kzt} KZT"]
    return []


def _fetch_youtube_channel_info(query: str, timeout: float = 3.0) -> List[str]:
    """Fetch public YouTube channel title + subscriber count from YouTube search HTML."""
    clean = re.sub(
        r"(?:можешь|пожалуйста|открой|найди|посмотри|скажи|мне|сколько|у\s+него|у\s+неё|подписчик\w*|канал\w*|на\s+ютуб\w*|в\s+ютуб\w*|youtube)",
        " ",
        query,
        flags=re.IGNORECASE,
    )
    clean = re.sub(r"\s+", " ", clean).strip(" ,.?!:-")
    if not clean:
        return []
    try:
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                "Accept-Encoding": "gzip",
                "Cookie": "SOCS=CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg; CONSENT=YES+cb",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(3_500_000)
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
        html = raw.decode("utf-8", "ignore")
        m_ch = re.search(
            r'"channelRenderer":\{.*?"title":\{"simpleText":"([^"]+)"\}.*?"videoCountText":\{"simpleText":"([^"]+)"\}',
            html,
        )
        m_sub = re.search(r'"subscriberCountText":\{"(?:accessibility":\{[^}]+\},)?"simpleText":"([^"]+)"', html)
        if m_ch:
            return [f"YouTube канал «{m_ch.group(1)}»: {m_ch.group(2)}"]
        if m_sub:
            return [f"YouTube канал ({clean}): {m_sub.group(1)}"]
    except Exception:
        pass
    return []


def fetch_live_web_context(query: str, facts: Optional[List[str]] = None, timeout: float = 2.4) -> List[str]:
    """Fetch live weather, currency, Wikipedia, YouTube channel info, and Google News IN PARALLEL."""
    clean_q = re.sub(
        r"^(?:открой\s+)?(?:загугли|погугли|найди|поищи|посмотри|узнай|гугл)\s+"
        r"(?:в\s+гугле\s+|в\s+интернете\s+|в\s+браузере\s+)?",
        "",
        (query or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    if not clean_q:
        return []

    low = query.lower()
    tasks = []
    if re.search(r"погод|температур|дожд|снег|холодно|тепло", low):
        tasks.append(lambda: _fetch_weather(query, facts=facts, timeout=timeout))
    if re.search(r"курс|доллар|евро|тенге|рубл|валют|usd|eur|kzt|rub", low):
        tasks.append(lambda: _fetch_currency_rates(timeout=timeout))
    if re.search(r"канал|подписчик", low):
        tasks.append(lambda: _fetch_youtube_channel_info(query, timeout=min(3.0, timeout + 0.6)))
    if re.search(r"загугли|погугли|найди|поищи|посмотри|узнай|означает|значит|что такое|кто такой|новост|сегодня|году|книг", low):
        tasks.append(lambda: _fetch_wiki_ru(clean_q, timeout=timeout))
        tasks.append(lambda: _fetch_gnews_ru(clean_q, timeout=timeout))

    if not tasks:
        return []

    snippets: List[str] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futs = [pool.submit(fn) for fn in tasks]
        try:
            for fut in as_completed(futs, timeout=timeout + 0.3):
                try:
                    snippets.extend(fut.result() or [])
                except Exception:
                    pass
        except Exception:
            pass
    return snippets[:6]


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
        "tools": data.get("tools") if isinstance(data.get("tools"), list) else [],
        "actions": data.get("actions") if isinstance(data.get("actions"), list) else [],
        "needs_confirmation": bool(data.get("needs_confirmation", False)),
    }


TRANSCRIBE_PROMPT = (
    "Ты — точный распознаватель русской и английской речи для голосового ассистента SkyJet. "
    "Расшифруй ТОЛЬКО то, что произнёс человек в аудио. "
    "Если в аудио тишина, шум или нет речи — верни пустую строку. "
    "Учитывай частые слова пользователя: Старт SkyJet, Комета, WhatsApp, Telegram, YouTube, браузер, мысль, инсайт. "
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
    facts: Optional[List[str]] = None,
    last_contact: str = "",
    mac_online: bool = False,
    image_b64: Optional[str] = None,
    image_mime: str = "image/jpeg",
    platform: str = "ios",
    model: str = DEFAULT_MODEL,
    timeout: int = 12,
) -> Dict[str, Any]:
    """Call Gemini Flash Lite with memory, dialog context, live parallel web context, and executable tools."""
    start = time.perf_counter()
    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return {
            "engine": "fallback",
            "intent": "needs_api_key",
            "reply": (
                "Для сложных запросов нужен бесплатный ключ Gemini. "
                "Нажми на шестерёнку в правом верхнем углу и вставь ключ из Google AI Studio."
            ),
            "tools": [],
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

    ctx_bits: List[str] = [f"Устройство: {platform}"]
    if mac_online:
        ctx_bits.append("Mac-агент: ОНЛАЙН (можешь вызывать инструмент mac_task для работы с браузером и экраном Mac)")
    if last_contact:
        ctx_bits.append(f"Последний собеседник в диалоге: {last_contact}")
    if facts:
        ctx_bits.append("Память о пользователе: " + "; ".join(facts[:12]))
    if contacts:
        summary = ", ".join(f"{c.get('name')}" for c in contacts[:15] if c.get("name"))
        if summary:
            ctx_bits.append(f"Контакты: {summary}")

    web_items = fetch_live_web_context(text, facts=facts)
    if web_items:
        ctx_bits.append("Живые данные из интернета: " + " | ".join(web_items))

    user_parts: List[Dict[str, Any]] = []
    if image_b64:
        clean_img_mime = (image_mime or "image/jpeg").split(";", 1)[0].strip().lower()
        user_parts.append({"inlineData": {"mimeType": clean_img_mime, "data": image_b64}})
    user_parts.append({"text": f"[{' | '.join(ctx_bits)}] {text}"})
    contents.append({"role": "user", "parts": user_parts})

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 320,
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

    last_err_code = 0
    last_detail = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            candidates = body.get("candidates") or []
            parts = candidates[0]["content"]["parts"] if candidates else []
            raw_reply = "".join(p.get("text", "") for p in parts)
            parsed = parse_gemini_json(raw_reply)
            for act in parsed.get("actions", []):
                if isinstance(act, dict) and act.get("type") == "open_url":
                    if "google.com/search" in str(act.get("url") or "").lower():
                        act["optional"] = True
            parsed["engine"] = "gemini"
            parsed["intent"] = "ai_plan"
            parsed["model"] = model
            parsed["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
            parsed["platform"] = platform
            return parsed
        except urllib.error.HTTPError as exc:
            last_err_code = exc.code
            last_detail = exc.read().decode("utf-8", errors="ignore")[:200]
            if exc.code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.55)
                continue
            return {
                "engine": "gemini_error",
                "intent": "error",
                "reply": f"Ошибка Gemini API ({last_err_code}). Попробуй ещё раз.",
                "error": last_detail,
                "tools": [],
                "actions": [],
                "needs_confirmation": False,
                "latency_ms": round((time.perf_counter() - start) * 1000, 2),
                "platform": platform,
            }
        except Exception as exc:
            return {
                "engine": "gemini_error",
                "intent": "error",
                "reply": "Не удалось связаться с Gemini. Проверь интернет.",
                "error": str(exc),
                "tools": [],
                "actions": [],
                "needs_confirmation": False,
                "latency_ms": round((time.perf_counter() - start) * 1000, 2),
                "platform": platform,
            }
    return {
        "engine": "gemini_error",
        "intent": "error",
        "reply": f"Ошибка Gemini API ({last_err_code}). Попробуй ещё раз.",
        "error": last_detail,
        "tools": [],
        "actions": [],
        "needs_confirmation": False,
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        "platform": platform,
    }


def ask_gemini_mac_step(
    task: str,
    screen_b64: Optional[str] = None,
    window_info: str = "",
    chrome_context: str = "",
    step_history: Optional[List[str]] = None,
    api_key: Optional[str] = None,
    model: str = DEFAULT_MODEL,
    timeout: int = 14,
) -> Dict[str, Any]:
    """Plan the next visual desktop action for SkyJet Mac Agent (Skydive-style loop)."""
    start = time.perf_counter()
    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return {"step": "done", "reply": "На сервере не настроен ключ Gemini.", "latency_ms": 0}

    ctx = [f"Задача пользователя: {task}"]
    if window_info:
        ctx.append(f"Активное окно Mac: {window_info}")
    if chrome_context:
        ctx.append(f"Контекст Chrome: {chrome_context[:1800]}")
    if step_history:
        ctx.append("Уже выполненные шаги: " + " -> ".join(step_history[-5:]))

    parts: List[Dict[str, Any]] = []
    if screen_b64:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": screen_b64}})
    parts.append({"text": "\n".join(ctx)})

    payload = {
        "systemInstruction": {"parts": [{"text": MAC_AGENT_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.15,
            "maxOutputTokens": 260,
            "responseMimeType": "application/json",
        },
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            cands = body.get("candidates") or []
            out_parts = cands[0]["content"]["parts"] if cands else []
            raw = "".join(p.get("text", "") for p in out_parts).strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.lower().startswith("json"):
                    raw = raw[4:].strip()
            data = json.loads(raw) if raw else {}
            data.setdefault("step", "done")
            data.setdefault("reply", "Готово.")
            data["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
            return data
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.5)
                continue
            return {"step": "done", "reply": f"Ошибка Gemini при планировании шага ({exc.code})."}
        except Exception as exc:
            return {"step": "done", "reply": f"Не удалось спланировать шаг: {exc}"}
    return {"step": "done", "reply": "Не удалось выполнить шаг на Mac."}
