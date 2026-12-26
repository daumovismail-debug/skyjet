"""SkyJet fast local command router (<5ms) for iPhone (iOS) and future macOS support."""

from __future__ import annotations

import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional


APP_SCHEMES_IOS: Dict[str, Dict[str, str]] = {
    "telegram": {
        "name": "Telegram",
        "url": "tg://",
        "aliases": "телеграм|телеграмм|телегу|тг|telegram|tg",
    },
    "whatsapp": {
        "name": "WhatsApp",
        "url": "whatsapp://",
        "aliases": "ватсап|ватсапп|вотсап|вацап|whatsapp|wa",
    },
    "youtube": {
        "name": "YouTube",
        "url": "youtube://",
        "aliases": "ютуб|ютьюб|youtube|yt",
    },
    "instagram": {
        "name": "Instagram",
        "url": "instagram://",
        "aliases": "инстаграм|инста|инсту|instagram|insta",
    },
    "maps": {
        "name": "Карты",
        "url": "maps://",
        "aliases": "карты|карта|apple maps|maps",
    },
    "yandex_maps": {
        "name": "Яндекс Карты",
        "url": "yandexmaps://",
        "aliases": "яндекс карты|яндекс навигатор|навигатор|yandex maps",
    },
    "notes": {
        "name": "Заметки",
        "url": "mobilenotes://",
        "aliases": "заметки|заметку|notes",
    },
    "calendar": {
        "name": "Календарь",
        "url": "calshow://",
        "aliases": "календарь|calendar",
    },
    "music": {
        "name": "Музыка",
        "url": "music://",
        "aliases": "музыка|музыку|apple music|music",
    },
    "spotify": {
        "name": "Spotify",
        "url": "spotify://",
        "aliases": "спотифай|spotify",
    },
    "photos": {
        "name": "Фото",
        "url": "photos-redirect://",
        "aliases": "фото|галерея|галерею|снимки|photos",
    },
    "settings": {
        "name": "Настройки",
        "url": "App-prefs://",
        "aliases": "настройки|настройка|settings",
    },
    "mail": {
        "name": "Почта",
        "url": "message://",
        "aliases": "почта|почту|mail",
    },
    "safari": {
        "name": "Safari",
        "url": "https://www.google.com",
        "aliases": "браузер|сафари|safari|гугл|google",
    },
    "tiktok": {
        "name": "TikTok",
        "url": "snssdk1233://",
        "aliases": "тикток|тик ток|tiktok",
    },
    "chatgpt": {
        "name": "ChatGPT",
        "url": "chatgpt://",
        "aliases": "чатгпт|чат гпт|chatgpt",
    },
}


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\s:+.,/?@#%-]", " ", text.lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


WAKE_PHRASE_RE = re.compile(
    r"(?:(?:старт|старс|ставь|стать)\s+(?:скай\w*|скаж\w*|скач\w*|sky\w*)|"
    r"(?:скай\s*д?ж?е?т|скайджет|sky\s*jet)\s*(?:старт|запуск)?|"
    r"запуск\s+(?:скай\w*|скаж\w*|sky\w*)|запускай\s+систему)",
    flags=re.IGNORECASE,
)

LOCK_PHRASE_RE = re.compile(
    r"^(?:заблокируй|закрой доступ|блокировка|заблокируй систему|lock|lock skyjet)$",
    flags=re.IGNORECASE,
)


CODEWORD_STT_ALIASES: Dict[str, List[str]] = {
    "комета": ["ко мне это", "ко мне", "камета", "коммент", "кометой", "комету", "комете", "кометах"],
    "кварц": ["кварт", "кварца", "кварцем"],
    "импульс": ["импульса", "импульсом", "импус"],
    "север": ["севера", "севером", "севере"],
}


def _matches_codeword(norm_text: str, secret: str) -> bool:
    """Match codeword even with Russian case endings or common iOS STT slips (e.g. 'ко мне это' -> 'комета')."""
    if not secret or not norm_text:
        return False
    if norm_text == secret or secret in norm_text:
        return True
    for alias in CODEWORD_STT_ALIASES.get(secret, []):
        if alias in norm_text:
            return True
    stem = secret[:-1] if len(secret) >= 5 else secret
    words = norm_text.split()
    for w in words:
        if len(stem) >= 4 and w.startswith(stem):
            return True
        if abs(len(w) - len(secret)) <= 1 and len(secret) >= 4:
            diffs = sum(1 for a, b in zip(w, secret) if a != b) + abs(len(w) - len(secret))
            if diffs <= 1:
                return True
    return False


def check_voice_guard(
    raw_text: str,
    guard_state: str = "locked",
    codeword: str = "комета",
    platform: str = "ios",
) -> Optional[Dict[str, Any]]:
    """Enforce 'Старт SkyJet' wake phrase + secret codeword before executing commands."""
    start = time.perf_counter()
    text = (raw_text or "").strip()
    norm = _normalize(text)
    secret = _normalize(codeword or "комета")

    def _resp(intent: str, reply: str, new_state: str, pending_command: str = "") -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "engine": "local",
            "intent": intent,
            "reply": reply,
            "guard_state": new_state,
            "actions": [],
            "needs_confirmation": False,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            "platform": platform,
        }
        if pending_command:
            payload["pending_command"] = pending_command
        return payload

    if guard_state == "unlocked":
        if LOCK_PHRASE_RE.match(norm):
            return _resp("lock", "SkyJet заблокирован. Для запуска скажите «Старт SkyJet».", "locked")
        return None

    if guard_state == "awaiting_codeword":
        if _matches_codeword(norm, secret):
            return _resp("unlock_success", "Доступ разрешён. Слушаю вас.", "unlocked")
        wake_m = WAKE_PHRASE_RE.search(text)
        if wake_m:
            tail = text[wake_m.end():].strip(" ,.:;!-")
            return _resp("wake_challenge", "Назовите кодовое слово.", "awaiting_codeword", tail)
        return _resp("unlock_denied", "Неверное кодовое слово. Попробуйте ещё раз.", "awaiting_codeword")

    # guard_state == "locked"
    wake_m = WAKE_PHRASE_RE.search(text)
    if wake_m:
        tail = text[wake_m.end():].strip(" ,.:;!-")
        return _resp("wake_challenge", "Назовите кодовое слово.", "awaiting_codeword", tail)
    return _resp("locked", "Система заблокирована. Скажите «Старт SkyJet».", "locked")


def _shortcut_url(name: str, text_input: str = "") -> str:
    params = {"name": name}
    if text_input:
        params["input"] = "text"
        params["text"] = text_input
    return "shortcuts://run-shortcut?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def _match_custom_macro(norm: str, macros: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for macro in macros:
        trigger = _normalize(str(macro.get("trigger", "")))
        if trigger and (norm == trigger or trigger in norm):
            return {
                "engine": "local",
                "intent": "macro",
                "reply": f"Запускаю макрос «{macro.get('name') or trigger}».",
                "actions": macro.get("actions", []),
                "needs_confirmation": False,
            }
    return None


def _try_math(norm: str) -> Optional[Dict[str, Any]]:
    match = re.search(
        r"(?:сколько будет|посчитай|вычисли)?\s*(-?\d+(?:[.,]\d+)?)\s*"
        r"(\+|\-|плюс|минус|умножить на|разделить на|поделить на|\*|x|х|/)\s*"
        r"(-?\d+(?:[.,]\d+)?)$",
        norm,
    )
    if not match:
        return None
    left = float(match.group(1).replace(",", "."))
    op = match.group(2)
    right = float(match.group(3).replace(",", "."))

    if op in ("+", "плюс"):
        res = left + right
    elif op in ("-", "минус"):
        res = left - right
    elif op in ("*", "x", "х", "умножить на"):
        res = left * right
    elif op in ("/", "разделить на", "поделить на"):
        if right == 0:
            return {
                "engine": "local",
                "intent": "math",
                "reply": "На ноль делить нельзя.",
                "actions": [],
                "needs_confirmation": False,
            }
        res = left / right
    else:
        return None

    formatted = str(int(res)) if res.is_integer() else f"{res:.4f}".rstrip("0").rstrip(".")
    return {
        "engine": "local",
        "intent": "math",
        "reply": f"Получается {formatted}.",
        "actions": [{"type": "copy_clipboard", "text": formatted, "label": f"Скопировать {formatted}"}],
        "needs_confirmation": False,
    }


def _strip_trailing_app(body_text: str) -> tuple[str, str]:
    """Strip trailing 'в WhatsApp' / 'в ватсап' / 'в Telegram' from message body."""
    m = re.search(
        r"[,.\s]+(?:в\s+|по\s+|через\s+)?(ватсап\w*|whatsapp|телеграм\w*|тг|telegram|смс|sms)\s*[.!?]*$",
        body_text,
        flags=re.IGNORECASE,
    )
    if not m:
        return body_text.strip(), ""
    cleaned = body_text[: m.start()].strip(" ,.:;—-")
    return (cleaned or body_text.strip()), m.group(1).lower()


def _clean_spoken_body(raw_body: str) -> tuple[str, str]:
    body, trailing_app = _strip_trailing_app(raw_body)
    body = re.sub(r"\s+и\s+отправь$", "", body, flags=re.IGNORECASE).strip()
    body = re.sub(
        r"^(?:то\s+что\s+|чтобы\s+они\s+знали[,\s]+|чтобы\s+|что\s+)",
        "",
        body,
        flags=re.IGNORECASE,
    ).strip() or body
    return body, trailing_app


def _match_contact(target_word: str, contacts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Match Russian contact names across grammatical cases (мама -> маме/маму)."""
    t = _normalize(target_word)
    if not t:
        return None
    for c in contacts:
        name = _normalize(str(c.get("name") or ""))
        if not name:
            continue
        stem = name[:-1] if len(name) >= 4 else name
        if t == name or (len(stem) >= 3 and t.startswith(stem)):
            return c
    return None


def route_local_command(
    raw_text: str,
    platform: str = "ios",
    macros: Optional[List[Dict[str, Any]]] = None,
    contacts: Optional[List[Dict[str, Any]]] = None,
    shortcut_send: bool = False,
) -> Optional[Dict[str, Any]]:
    """Try to resolve a command locally without any network/LLM latency."""
    start = time.perf_counter()
    text = (raw_text or "").strip()
    if not text:
        return None

    norm = _normalize(text)
    result: Optional[Dict[str, Any]] = None

    # 1. Custom user macros take top priority
    if macros:
        result = _match_custom_macro(norm, macros)

    # 2. Undo / Repeat
    if result is None and norm in ("отмени", "отмена", "назад", "undo"):
        result = {
            "engine": "local",
            "intent": "undo",
            "reply": "Отменяю последнее действие.",
            "actions": [{"type": "undo", "label": "Отменить последнее действие"}],
            "needs_confirmation": False,
        }
    elif result is None and norm in ("повтори", "ещё раз", "еще раз", "repeat"):
        result = {
            "engine": "local",
            "intent": "repeat",
            "reply": "Повторяю последнюю команду.",
            "actions": [{"type": "repeat", "label": "Повторить команду"}],
            "needs_confirmation": False,
        }

    # 2b. SkyJet v5.0 safety gate toggle, Mac bridge, memory, thoughts («Мысли»), WhatsApp reading & speed report
    if result is None and re.search(r"^(?:включи|активируй)\s+защит\w*", norm):
        result = {
            "engine": "local",
            "intent": "safety_toggle",
            "value": 1,
            "reply": "Включил защиту опасных действий: буду просить подтверждение перед массовой рассылкой и удалением.",
            "actions": [],
            "needs_confirmation": False,
        }
    elif result is None and re.search(r"^(?:выключи|отключи)\s+защит\w*", norm):
        result = {
            "engine": "local",
            "intent": "safety_toggle",
            "value": 0,
            "reply": "Выключил защиту действий — выполняю команды сразу без подтверждения.",
            "actions": [],
            "needs_confirmation": False,
        }
    elif result is None and re.search(r"(?:мак\s+в\s+сети|статус\s+мака|компьютер\s+в\s+сети|ноутбук\s+в\s+сети)", norm):
        result = {
            "engine": "local",
            "intent": "mac_status",
            "reply": "",
            "actions": [],
            "needs_confirmation": False,
        }
    elif result is None:
        mac_m = re.search(
            r"^(?:на\s+(?:маке|макбуке|компьютере|ноутбуке|компе)|через\s+(?:мак|компьютер|ноутбук))[,:\s]+(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if mac_m:
            result = {
                "engine": "local",
                "intent": "mac_task",
                "message": mac_m.group(1).strip(),
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }

    if result is None and re.search(
        r"(?:мои\s+привычки|что\s+на\s+автомате|какие\s+автоматы|статистика|чему\s+ты\s+научился|как\s+ты\s+стал\s+быстрее)",
        norm,
    ):
        result = {
            "engine": "local",
            "intent": "habits_report",
            "reply": "",
            "actions": [],
            "needs_confirmation": False,
        }

    if result is None:
        thought_m = re.search(
            r"^(?:мысль|инсайт|идея|запиши\s+мысль|новая\s+мысль)[,:\s—-]+(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if thought_m:
            result = {
                "engine": "local",
                "intent": "save_thought",
                "message": thought_m.group(1).strip(),
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }
        elif re.search(r"^(?:мои\s+мысли|покажи\s+мысли|какие\s+(?:у\s+меня\s+)?(?:были\s+)?мысли|мои\s+инсайты)", norm):
            q_m = re.search(r"(?:про|о|об)\s+(.+)$", norm)
            result = {
                "engine": "local",
                "intent": "recall_thoughts",
                "message": q_m.group(1).strip() if q_m else "",
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }

    if result is None:
        fact_m = re.search(r"^запомни[,:\s]+(?:что\s+)?(.+)", text, flags=re.IGNORECASE)
        if fact_m and not re.search(
            r"^\s*[а-яёa-z]{2,16}\s*[,:\s—-]+(?:\+?\d[\d\s\-()]{5,}|@[a-z0-9_]+)\s*$",
            fact_m.group(1),
            flags=re.IGNORECASE,
        ):
            result = {
                "engine": "local",
                "intent": "remember_fact",
                "message": fact_m.group(1).strip(),
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }
        elif re.search(r"(?:что\s+ты\s+(?:обо\s+мне\s+)?помнишь|моя\s+память|какие\s+у\s+меня\s+планы)", norm):
            result = {
                "engine": "local",
                "intent": "recall_facts",
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }
        else:
            forget_m = re.search(r"^забудь\s+(?:про\s+|о\s+)?(.+)", norm)
            if forget_m:
                result = {
                    "engine": "local",
                    "intent": "forget_fact",
                    "message": forget_m.group(1).strip(),
                    "reply": "",
                    "actions": [],
                    "needs_confirmation": False,
                }

    if result is None:
        read_wa_t = re.search(
            r"(?:что\s+(?:мне\s+)?написал[аи]?\s+([а-яёa-z]{2,20})|прочитай\s+(?:последние\s+)?(?:сообщения\s+)?от\s+([а-яёa-z]{2,20}))",
            norm,
        )
        if read_wa_t:
            who = (read_wa_t.group(1) or read_wa_t.group(2) or "").strip()
            result = {
                "engine": "local",
                "intent": "read_whatsapp",
                "target": who,
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }
        elif re.search(
            r"(?:новые\s+сообщения|что\s+нового\s+в\s+(?:ватсап\w*|whatsapp)|прочитай\s+(?:последние\s+)?сообщения|кто\s+(?:мне\s+)?написал)",
            norm,
        ):
            result = {
                "engine": "local",
                "intent": "read_whatsapp",
                "target": "",
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }

    if result is None:
        reply_last = re.search(r"^ответь\s+(?:ей|ему|им|туда)[,:\s]+(.+)", text, flags=re.IGNORECASE)
        if reply_last:
            body, _ = _clean_spoken_body(reply_last.group(1).strip())
            result = {
                "engine": "local",
                "intent": "reply_last_contact",
                "message": body,
                "reply": "",
                "actions": [],
                "needs_confirmation": False,
            }

    # 3. Quick Timer (e.g., "таймер на 5 минут", "поставь таймер 30 секунд")
    if result is None:
        timer_match = re.search(
            r"(?:таймер|засеки|timer)\s*(?:на)?\s*(\d+)\s*(секунд\w*|сек|минут\w*|мин|час\w*|sec|min|hour)?",
            norm,
        )
        if timer_match:
            amount = int(timer_match.group(1))
            unit = timer_match.group(2) or "минут"
            if unit.startswith(("сек", "sec")):
                seconds = amount
                unit_label = f"{amount} сек"
            elif unit.startswith(("час", "hour")):
                seconds = amount * 3600
                unit_label = f"{amount} ч"
            else:
                seconds = amount * 60
                unit_label = f"{amount} мин"
            result = {
                "engine": "local",
                "intent": "timer",
                "reply": f"Запускаю таймер на {unit_label}.",
                "actions": [
                    {"type": "start_timer", "seconds": seconds, "label": f"Таймер {unit_label}"},
                ],
                "needs_confirmation": False,
            }

    # 4. YouTube direct play / search ("найди мне подкаст ... в ютубе и включи", "включи на ютубе ...")
    if result is None:
        yt_match = re.search(
            r"(?:найди(?:\s+мне)?|поищи|включи|открой)\s+"
            r"(?:(?:на\s+|в\s+)?(?:ютуб\w*|youtube)\s+(.+)|"
            r"(.+?)\s+(?:на\s+|в\s+)?(?:ютуб\w*|youtube)(?:\s+и\s+(?:включи|запусти)(?:\s+его|\s+её|\s+их)?)?)$",
            norm,
        )
        if yt_match:
            query = re.sub(
                r"\s+и\s+(?:включи|запусти)(?:\s+его|\s+её|\s+их)?$",
                "",
                (yt_match.group(1) or yt_match.group(2) or "").strip(),
            )
            encoded = urllib.parse.quote(query)
            result = {
                "engine": "local",
                "intent": "youtube_search",
                "youtube_query": query,
                "reply": f"Включаю на YouTube: {query}.",
                "actions": [
                    {
                        "type": "open_url",
                        "url": f"https://www.youtube.com/results?search_query={encoded}",
                        "label": f"YouTube: {query}",
                    }
                ],
                "needs_confirmation": False,
            }

    # 5. Maps / Route search
    if result is None:
        map_match = re.search(
            r"(?:построй маршрут до|маршрут до|покажи на карте|найди на карте|как доехать до)\s+(.+)",
            norm,
        )
        if map_match:
            place = map_match.group(1).strip()
            encoded = urllib.parse.quote(place)
            result = {
                "engine": "local",
                "intent": "maps_search",
                "reply": f"Открываю маршрут: {place}.",
                "actions": [
                    {
                        "type": "open_url",
                        "url": f"maps://?q={encoded}",
                        "fallback_url": f"https://maps.apple.com/?q={encoded}",
                        "label": f"Карты: {place}",
                    }
                ],
                "needs_confirmation": False,
            }

    # 6. Explicit browser navigation ONLY ("открой в браузере <url/query>");
    # "загугли ...", "найди ...", "открой загугли ..." fall through to Gemini + live web reading
    # so SkyJet reads the web itself and speaks the answer aloud without kicking the user out!
    if result is None:
        search_match = re.search(
            r"^(?:открой\s+в\s+браузере|зайди\s+в\s+браузер\s+и\s+(?:найди|открой))\s+(.+)",
            norm,
        )
        if search_match:
            query = search_match.group(1).strip()
            is_question = bool(
                re.search(
                    r"\b(?:что\s+(?:это\s+)?означает|что\s+значит|что\s+такое|кто\s+такой|почему|зачем|как\s+работает|объясни|расскажи)\b",
                    query,
                )
            )
            if not is_question:
                encoded = urllib.parse.quote(query)
                result = {
                    "engine": "local",
                    "intent": "web_search",
                    "reply": f"Открываю в браузере: {query}.",
                    "actions": [
                        {
                            "type": "open_url",
                            "url": f"https://www.google.com/search?q={encoded}",
                            "label": f"Браузер: {query}",
                        }
                    ],
                    "needs_confirmation": False,
                }

    # 7. Quick Note (saved locally + optional iOS Shortcut)
    if result is None:
        note_match = re.search(r"^(?:запиши|создай заметку|заметка)\s+(.+)", norm)
        if note_match:
            # Preserve original casing from raw_text after the trigger phrase
            note_text = re.sub(
                r"^(?:запиши|создай заметку|заметка)\s+",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip()
            result = {
                "engine": "local",
                "intent": "save_note",
                "reply": f"Записал заметку: {note_text}.",
                "actions": [
                    {"type": "save_note", "text": note_text, "label": "Сохранить заметку"},
                    {
                        "type": "run_shortcut",
                        "name": "SkyJet Note",
                        "url": _shortcut_url("SkyJet Note", note_text),
                        "label": "В Apple Заметки (Shortcut)",
                        "optional": True,
                    },
                ],
                "needs_confirmation": False,
            }

    # 8. Reminder via iOS Shortcut
    if result is None:
        rem_match = re.search(r"^(?:напомни|создай напоминание|напоминание)\s+(.+)", norm)
        if rem_match:
            rem_text = re.sub(
                r"^(?:напомни|создай напоминание|напоминание)\s+",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip()
            result = {
                "engine": "local",
                "intent": "reminder",
                "reply": f"Создаю напоминание: {rem_text}.",
                "actions": [
                    {"type": "save_note", "text": f"⏰ {rem_text}", "label": "Сохранить в SkyJet"},
                    {
                        "type": "run_shortcut",
                        "name": "SkyJet Reminder",
                        "url": _shortcut_url("SkyJet Reminder", rem_text),
                        "label": "Создать в Apple Напоминаниях",
                    },
                ],
                "needs_confirmation": False,
            }

    # 9. System iOS Shortcut controls (flashlight, screenshot, wifi, low power)
    if result is None:
        if any(k in norm for k in ("фонарик", "flashlight")):
            mode = "off" if any(w in norm for w in ("выключи", "убери", "off")) else "on"
            result = {
                "engine": "local",
                "intent": "ios_shortcut",
                "reply": "Выключаю фонарик." if mode == "off" else "Включаю фонарик.",
                "actions": [
                    {
                        "type": "run_shortcut",
                        "name": "SkyJet Flashlight",
                        "url": _shortcut_url("SkyJet Flashlight", mode),
                        "label": f"Фонарик ({mode})",
                    }
                ],
                "needs_confirmation": False,
            }
        elif any(k in norm for k in ("скриншот", "снимок экрана", "screenshot")):
            result = {
                "engine": "local",
                "intent": "ios_shortcut",
                "reply": "Делаю скриншот через быструю команду.",
                "actions": [
                    {
                        "type": "run_shortcut",
                        "name": "SkyJet Screenshot",
                        "url": _shortcut_url("SkyJet Screenshot"),
                        "label": "Скриншот (Shortcut)",
                    }
                ],
                "needs_confirmation": False,
            }

    # 10. Phone call / SMS / WhatsApp draft (requires confirmation for safety)
    if result is None:
        call_match = re.search(r"^(?:позвони|набери|call)\s+(\+?[\d\s\-()]{5,})", text, flags=re.IGNORECASE)
        if call_match:
            phone = re.sub(r"[^\d+]", "", call_match.group(1))
            result = {
                "engine": "local",
                "intent": "call",
                "reply": f"Подготовил звонок на {phone}. Подтверди запуск.",
                "actions": [{"type": "open_url", "url": f"tel:{phone}", "label": f"Позвонить {phone}"}],
                "needs_confirmation": True,
            }

    if result is None:
        wa_match = re.search(
            r"^(?:напиши|отправь)\s+(?:в\s+)?(?:ватсап\w*|whatsapp)\s+(\+?[\d\-()]{6,})\s+(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if wa_match:
            phone = re.sub(r"[^\d]", "", wa_match.group(1))
            msg = wa_match.group(2).strip()
            encoded = urllib.parse.quote(msg)
            result = {
                "engine": "local",
                "intent": "whatsapp_message",
                "reply": f"Подготовил сообщение в WhatsApp: «{msg}». Подтверди отправку.",
                "actions": [
                    {
                        "type": "open_url",
                        "url": f"https://wa.me/{phone}?text={encoded}",
                        "label": f"Открыть WhatsApp ({phone})",
                    }
                ],
                "needs_confirmation": True,
            }

    # 10b. Named contact(s) messaging — supports single AND multiple recipients like:
    # "Напиши маме и папе в WhatsApp что нужно быть в 5 вечера", "Открой WhatsApp, напиши маме Привет"
    if result is None:
        msg_match = re.search(
            r"^(?:(?:открой|зайди\s+в|перейди\s+в|запусти)\s+(?:(?P<pre_app>ватсап\w*|whatsapp|телеграм\w*|тг|telegram)[,\s]+)?(?:и[,\s]+)?)?"
            r"(?:напиши|отправь(?:\s+сообщение)?)[,:\s]+"
            r"(?:(?:в\s+)?(?P<app1>ватсап\w*|whatsapp|телеграм\w*|тг|telegram)[,:\s]+)?"
            r"(?P<target>[а-яёa-z0-9_@-]{2,24}(?:\s+и\s+(?!что\b|чтобы\b|я\b|мы\b|ты\b|вы\b|он\b|она\b|они\b|отправ\w*|напиш\w*|в\b|по\b|через\b)[а-яёa-z0-9_@-]{2,24})?)[,:\s]+"
            r"(?:(?:в\s+)?(?P<app2>ватсап\w*|whatsapp|телеграм\w*|тг|telegram)[,:\s]+)?"
            r"(?P<bodytext>.+)",
            text,
            flags=re.IGNORECASE,
        )
        if msg_match:
            app_raw = (
                msg_match.group("app1")
                or msg_match.group("app2")
                or msg_match.group("pre_app")
                or "whatsapp"
            ).lower()
            target_raw = msg_match.group("target").strip(" ,.:;!?")
            targets = [t.strip(" ,.:;!?") for t in re.split(r"\s*(?:,|(?:\s+и\s+))\s*", target_raw) if t.strip(" ,.:;!?")]
            body_text, trailing_app = _clean_spoken_body(msg_match.group("bodytext").strip())
            app_raw = (
                msg_match.group("app1")
                or msg_match.group("app2")
                or msg_match.group("pre_app")
                or trailing_app
                or "whatsapp"
            ).lower()
            primary_target = targets[0] if targets else target_raw
            contact = _match_contact(primary_target, contacts or [])
            is_tg = any(k in app_raw for k in ("телеграм", "тг", "telegram"))

            if is_tg:
                handle = (contact.get("telegram") if contact else "") or (
                    primary_target if primary_target.startswith("@") else ""
                )
                handle = handle.lstrip("@")
                encoded = urllib.parse.quote(body_text)
                if handle:
                    url = f"https://t.me/{handle}?text={encoded}"
                    label = f"Открыть Telegram (@{handle})"
                else:
                    url = f"tg://msg?text={encoded}"
                    label = f"Открыть Telegram ({primary_target})"
                result = {
                    "engine": "local",
                    "intent": "telegram_message",
                    "targets": targets,
                    "message": body_text,
                    "reply": f"Открываю Telegram для {contact['name'] if contact else primary_target} с текстом «{body_text}».",
                    "actions": [{"type": "open_url", "url": url, "label": label}],
                    "needs_confirmation": False,
                }
            else:
                phone = _normalize_phone_digits(str(contact.get("phone") or "")) if contact else ""
                recipient_label = contact["name"] if contact else ", ".join(targets)
                encoded = urllib.parse.quote(body_text)
                if shortcut_send:
                    payload_text = f"{phone or recipient_label}|{body_text}"
                    url = _shortcut_url("SkyJet Send", payload_text)
                    label = f"Авто-отправка WhatsApp ({recipient_label})"
                    reply = f"Отправляю в WhatsApp для {recipient_label}: «{body_text}» через быструю команду."
                elif phone:
                    url = f"https://wa.me/{phone}?text={encoded}"
                    label = f"Открыть WhatsApp ({contact['name']})"
                    reply = f"Открываю WhatsApp для {contact['name']} с текстом «{body_text}»."
                else:
                    url = f"whatsapp://send?text={encoded}"
                    label = f"Открыть WhatsApp ({recipient_label})"
                    reply = (
                        f"Открываю WhatsApp с текстом «{body_text}». "
                        f"Чтобы сразу открывался чат с «{recipient_label}», добавь номер в ⚙️ Контакты."
                    )
                result = {
                    "engine": "local",
                    "intent": "whatsapp_contact_message",
                    "targets": targets,
                    "message": body_text,
                    "reply": reply,
                    "actions": [{"type": "run_shortcut" if shortcut_send else "open_url", "url": url, "label": label}],
                    "needs_confirmation": False,
                }

    # 11. Open URL directly
    if result is None:
        url_match = re.search(r"(?:открой|перейди на|open)\s+((?:https?://)?[a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?)", norm)
        if url_match:
            target = url_match.group(1)
            if not target.startswith(("http://", "https://")):
                target = "https://" + target
            result = {
                "engine": "local",
                "intent": "open_url",
                "reply": f"Открываю {url_match.group(1)}.",
                "actions": [{"type": "open_url", "url": target, "label": f"Открыть {url_match.group(1)}"}],
                "needs_confirmation": False,
            }

    # 12. Open known iPhone apps — ONLY for direct short commands (do NOT hijack compound multi-action requests!)
    if result is None:
        open_match = re.match(
            r"^(?:открой|зайди\s+в|перейди\s+в|запусти|включи|переключись\s+на|open|launch)\s+(.+)$",
            norm,
        )
        if open_match:
            tail = open_match.group(1).strip()
            for app_id, info in APP_SCHEMES_IOS.items():
                if re.fullmatch(rf"(?:приложение\s+)?(?:{info['aliases']})", tail):
                    result = {
                        "engine": "local",
                        "intent": f"open_app:{app_id}",
                        "reply": f"Открываю {info['name']}.",
                        "actions": [
                            {
                                "type": "open_url",
                                "url": info["url"],
                                "label": f"Открыть {info['name']}",
                            }
                        ],
                        "needs_confirmation": False,
                    }
                    break

    # 13. Quick math
    if result is None:
        result = _try_math(norm)

    if result is not None:
        result["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
        result["platform"] = platform
    return result


def _normalize_phone_digits(raw: str) -> str:
    digits = re.sub(r"[^\d]", "", raw or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


def _russian_contact_query(raw_name: str) -> str:
    """Convert Russian inflected name ('маме', 'папе', 'Артёму') into a Contact search stem ('Мам', 'Пап', 'Артём')."""
    w = _normalize(raw_name)
    if not w:
        return ""
    known = {
        "маме": "Мам",
        "маму": "Мам",
        "мама": "Мам",
        "мамочке": "Мамочк",
        "папе": "Пап",
        "папу": "Пап",
        "папа": "Пап",
        "брату": "Брат",
        "брата": "Брат",
        "сестре": "Сестр",
        "сестру": "Сестр",
        "жене": "Жен",
        "мужу": "Муж",
        "другу": "Друг",
    }
    if w in known:
        return known[w]
    # Strip common Russian dative/accusative endings so Contacts 'Name contains' finds the contact
    if len(w) >= 5 and w.endswith(("ому", "ему")):
        stem = w[:-3]
    elif len(w) >= 4 and w[-1] in ("е", "у", "ю", "и", "а", "я"):
        stem = w[:-1]
    else:
        stem = w
    return stem[:1].upper() + stem[1:]


def route_ios_shortcut_action(
    raw_text: str,
    contacts: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Return a flat JSON action dict tailored for native iOS Apple Shortcuts system control."""
    start = time.perf_counter()
    text = (raw_text or "").strip()
    if not text:
        return None
    norm = _normalize(text)

    def _flat(
        action: str,
        reply: str,
        *,
        target: str = "",
        target_query: str = "",
        phone: str = "",
        message: str = "",
        app: str = "",
        url: str = "",
        value: int = 0,
        continue_loop: bool = True,
    ) -> Dict[str, Any]:
        return {
            "engine": "local",
            "action": action,
            "reply": reply,
            "target": target,
            "target_query": target_query or (_russian_contact_query(target) if target else ""),
            "phone": phone,
            "message": message,
            "message_encoded": urllib.parse.quote(message) if message else "",
            "app": app,
            "url": url,
            "value": value,
            "value_float": round(value / 100.0, 2),
            "continue_loop": continue_loop,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }

    # 0. Learn contact by voice ("Запомни мама +79991234567", "Сохрани контакт папа @papa_tg")
    learn_c = re.search(
        r"^(?:запомни|сохрани(?:\s+контакт)?)\s+(?:контакт\s+)?(?P<name>[а-яёa-z]{2,20})[,:\s—-]+(?P<val>@?[a-z0-9_+().\-\s]{4,30})$",
        text,
        flags=re.IGNORECASE,
    )
    if learn_c:
        cname = learn_c.group("name").strip().capitalize()
        raw_val = learn_c.group("val").strip()
        if raw_val.startswith("@") or re.search(r"[a-z]", raw_val, flags=re.IGNORECASE):
            tg_val = raw_val.lstrip("@").strip()
            return _flat(
                "save_contact",
                f"Запомнил контакт {cname} в Telegram: @{tg_val}.",
                target=cname,
                message=tg_val,
                app="Telegram",
            )
        digits = re.sub(r"[^\d+]", "", raw_val)
        if len(re.sub(r"[^\d]", "", digits)) >= 6:
            return _flat(
                "save_contact",
                f"Запомнил контакт {cname}: {digits}.",
                target=cname,
                phone=digits,
                app="WhatsApp",
            )

    # 1. Stop continuous voice loop
    if norm in ("стоп", "хватит", "отбой", "выход", "закончили", "пока", "stop"):
        return _flat("stop", "Выключаюсь.", continue_loop=False)

    # 1b. SkyJet v5.0 safety gate toggle, Mac bridge, self-learning stats, memory, «Мысли», WhatsApp reading & context reply
    if re.search(r"^(?:включи|активируй)\s+защит\w*", norm):
        return _flat("safety_toggle", "Включил защиту опасных действий.", value=1)
    if re.search(r"^(?:выключи|отключи)\s+защит\w*", norm):
        return _flat("safety_toggle", "Выключил защиту действий.", value=0)
    if re.search(r"(?:мак\s+в\s+сети|статус\s+мака|компьютер\s+в\s+сети|ноутбук\s+в\s+сети)", norm):
        return _flat("mac_status", "")
    mac_sc_m = re.search(
        r"^(?:на\s+(?:маке|макбуке|компьютере|ноутбуке|компе)|через\s+(?:мак|компьютер|ноутбук))[,:\s]+(.+)",
        text,
        flags=re.IGNORECASE,
    )
    if mac_sc_m:
        return _flat("mac_task", "", message=mac_sc_m.group(1).strip())

    if re.search(r"(?:мои\s+привычки|что\s+на\s+автомате|какие\s+автоматы|статистика|чему\s+ты\s+научился|как\s+ты\s+стал\s+быстрее)", norm):
        return _flat("habits_report", "")
    if norm in ("повтори", "еще раз", "ещё раз", "repeat"):
        return _flat("repeat_last", "")

    # «Мысли» / Insights stream
    thought_m = re.search(r"^(?:мысль|инсайт|идея|запиши\s+мысль|новая\s+мысль)[,:\s—-]+(.+)", text, flags=re.IGNORECASE)
    if thought_m:
        return _flat("save_thought", "", message=thought_m.group(1).strip())
    if re.search(r"^(?:мои\s+мысли|покажи\s+мысли|какие\s+(?:у\s+меня\s+)?(?:были\s+)?мысли|мои\s+инсайты)", norm):
        q_m = re.search(r"(?:про|о|об)\s+(.+)$", norm)
        return _flat("recall_thoughts", "", message=(q_m.group(1).strip() if q_m else ""))

    # Personal memory facts ("Запомни, что я живу в Актобе", "Что ты обо мне помнишь?", "Забудь про ...")
    fact_m = re.search(r"^запомни[,:\s]+(?:что\s+)?(.+)", text, flags=re.IGNORECASE)
    if fact_m and not re.search(r"^\s*[а-яёa-z]{2,16}\s*[,:\s—-]+(?:\+?\d[\d\s\-()]{5,}|@[a-z0-9_]+)\s*$", fact_m.group(1), flags=re.IGNORECASE):
        return _flat("remember_fact", "", message=fact_m.group(1).strip())
    if re.search(r"(?:что\s+ты\s+(?:обо\s+мне\s+)?помнишь|моя\s+память|какие\s+у\s+меня\s+планы)", norm):
        return _flat("recall_facts", "")
    forget_m = re.search(r"^забудь\s+(?:про\s+|о\s+)?(.+)", norm)
    if forget_m:
        return _flat("forget_fact", "", message=forget_m.group(1).strip())

    # Read WhatsApp messages ("Что написала мама?", "Новые сообщения в WhatsApp", "Прочитай последние сообщения")
    read_wa_target = re.search(
        r"(?:что\s+(?:мне\s+)?написал[аи]?\s+([а-яёa-z]{2,20})|прочитай\s+(?:последние\s+)?(?:сообщения\s+)?от\s+([а-яёa-z]{2,20}))",
        norm,
    )
    if read_wa_target:
        who = (read_wa_target.group(1) or read_wa_target.group(2) or "").strip()
        return _flat("read_whatsapp", "", target=who)
    if re.search(r"(?:новые\s+сообщения|что\s+нового\s+в\s+(?:ватсап\w*|whatsapp)|прочитай\s+(?:последние\s+)?сообщения|кто\s+(?:мне\s+)?написал)", norm):
        return _flat("read_whatsapp", "", target="")

    # Reply to last discussed contact ("Ответь ей: скоро буду", "Ответь ему хорошо")
    reply_last = re.search(r"^ответь\s+(?:ей|ему|им|туда)[,:\s]+(.+)", text, flags=re.IGNORECASE)
    if reply_last:
        body, _ = _clean_spoken_body(reply_last.group(1).strip())
        return _flat("reply_last_contact", "", message=body)

    # Direct YouTube play ("Найди мне подкаст ... в ютубе и включи", "Включи на ютубе ...")
    yt_sc = re.search(
        r"(?:найди(?:\s+мне)?|поищи|включи|открой)\s+"
        r"(?:(?:на\s+|в\s+)?(?:ютуб\w*|youtube)\s+(.+)|"
        r"(.+?)\s+(?:на\s+|в\s+)?(?:ютуб\w*|youtube)(?:\s+и\s+(?:включи|запусти)(?:\s+его|\s+её|\s+их)?)?)$",
        norm,
    )
    if yt_sc:
        q = re.sub(
            r"\s+и\s+(?:включи|запусти)(?:\s+его|\s+её|\s+их)?$",
            "",
            (yt_sc.group(1) or yt_sc.group(2) or "").strip(),
        )
        if q:
            return _flat("play_youtube", f"Включаю на YouTube: {q}.", message=q, app="YouTube")

    # 2. Volume control ("громкость 50", "сделай тише", "сделай громче", "выключи звук")
    vol_num = re.search(r"(?:громкост\w*|звук)\s*(?:на)?\s*(\d{1,3})", norm)
    if vol_num:
        lvl = max(0, min(100, int(vol_num.group(1))))
        return _flat("set_volume", f"Ставлю громкость на {lvl} процентов.", value=lvl)
    if re.search(r"\b(?:тише|потише)\b", norm):
        return _flat("set_volume", "Делаю тише.", value=25)
    if re.search(r"\b(?:громче|погромче|на максимум)\b", norm):
        return _flat("set_volume", "Делаю громче.", value=85)
    if re.search(r"(?:выключи|убери)\s+звук|без\s+звука", norm):
        return _flat("set_volume", "Выключаю звук.", value=0)

    # 3. Brightness control ("яркость 80", "ярче", "темнее")
    br_num = re.search(r"яркост\w*\s*(?:на)?\s*(\d{1,3})", norm)
    if br_num:
        lvl = max(0, min(100, int(br_num.group(1))))
        return _flat("set_brightness", f"Ставлю яркость на {lvl} процентов.", value=lvl)
    if re.search(r"\b(?:ярче|поярче)\b", norm):
        return _flat("set_brightness", "Делаю экран ярче.", value=85)
    if re.search(r"\b(?:темнее|потемнее|убавь яркость)\b", norm):
        return _flat("set_brightness", "Уменьшаю яркость.", value=25)

    # 4. Flashlight / Wi-Fi / Bluetooth native toggles
    if re.search(r"фонарик|flashlight", norm):
        on = 0 if re.search(r"выключи|убери|off", norm) else 1
        return _flat("flashlight", "Включаю фонарик." if on else "Выключаю фонарик.", value=on)
    if re.search(r"вай\s*фай|wi-?fi", norm):
        on = 0 if re.search(r"выключи|отключи|off", norm) else 1
        return _flat("wifi", "Включаю Wi-Fi." if on else "Выключаю Wi-Fi.", value=on)
    if re.search(r"блютуз|блютус|bluetooth", norm):
        on = 0 if re.search(r"выключи|отключи|off", norm) else 1
        return _flat("bluetooth", "Включаю Bluetooth." if on else "Выключаю Bluetooth.", value=on)

    # 5. Native Timer / Reminder / Note
    t_match = re.search(r"(?:таймер|засеки)\s*(?:на)?\s*(\d+)\s*(минут\w*|мин|секунд\w*|сек)?", norm)
    if t_match:
        val = int(t_match.group(1))
        unit = t_match.group(2) or "мин"
        mins = max(1, val // 60) if unit.startswith("сек") else val
        return _flat("timer", f"Ставлю системный таймер на {mins} мин.", value=mins)

    rem_match = re.search(r"^(?:напомни|создай напоминание|напоминание)\s+(.+)", text, flags=re.IGNORECASE)
    if rem_match:
        msg = rem_match.group(1).strip()
        return _flat("reminder", f"Добавил напоминание: {msg}.", message=msg)

    note_match = re.search(r"^(?:запиши|создай заметку|заметка)\s+(.+)", text, flags=re.IGNORECASE)
    if note_match:
        msg = note_match.group(1).strip()
        return _flat("note", f"Записал в заметки: {msg}.", message=msg)

    # 6. Native WhatsApp / SMS / Telegram messaging (supports single & multi-recipient like "маме и папе")
    msg_match = re.search(
        r"^(?:(?:открой|зайди\s+в|перейди\s+в|запусти)\s+(?:(?P<pre_app>ватсап\w*|whatsapp|смс|sms|сообщения|телеграм\w*|тг|telegram)[,\s]+)?(?:и[,\s]+)?)?"
        r"(?:напиши|отправь(?:\s+сообщение)?)[,:\s]+"
        r"(?:(?:в\s+|по\s+)?(?P<app1>ватсап\w*|whatsapp|смс|sms|телеграм\w*|тг|telegram)[,:\s]+)?"
        r"(?P<target>[а-яёa-z0-9_@-]{2,24}(?:\s+и\s+(?!что\b|чтобы\b|я\b|мы\b|ты\b|вы\b|он\b|она\b|они\b|отправ\w*|напиш\w*|в\b|по\b|через\b)[а-яёa-z0-9_@-]{2,24})?)[,:\s]+"
        r"(?:(?:в\s+|по\s+)?(?P<app2>ватсап\w*|whatsapp|смс|sms|телеграм\w*|тг|telegram)[,:\s]+)?"
        r"(?P<bodytext>.+)",
        text,
        flags=re.IGNORECASE,
    )
    if msg_match:
        app_raw = (msg_match.group("app1") or msg_match.group("app2") or msg_match.group("pre_app") or "whatsapp").lower()
        target_raw = msg_match.group("target").strip(" ,.:;!?")
        targets = [t.strip(" ,.:;!?") for t in re.split(r"\s*(?:,|(?:\s+и\s+))\s*", target_raw) if t.strip(" ,.:;!?")]
        body_text, trailing_app = _clean_spoken_body(msg_match.group("bodytext").strip())
        app_raw = (
            msg_match.group("app1")
            or msg_match.group("app2")
            or msg_match.group("pre_app")
            or trailing_app
            or "whatsapp"
        ).lower()
        primary_target = targets[0] if targets else target_raw
        contact = _match_contact(primary_target, contacts or [])
        recipient = contact["name"] if contact else primary_target
        phone = str(contact.get("phone") or "") if contact else ""

        if any(k in app_raw for k in ("смс", "sms", "сообщения")):
            return _flat(
                "send_sms",
                f"Отправляю сообщение для {recipient}: {body_text}.",
                target=recipient,
                phone=phone,
                message=body_text,
            )
        if any(k in app_raw for k in ("телеграм", "тг", "telegram")):
            handle = (contact.get("telegram") if contact else "") or (primary_target if primary_target.startswith("@") else "")
            handle = handle.lstrip("@")
            encoded = urllib.parse.quote(body_text)
            clean_phone = re.sub(r"[^\d+]", "", phone) if phone else ""
            if handle:
                url = f"https://t.me/{handle}?text={encoded}"
                return _flat(
                    "open_url",
                    f"Открываю Telegram для {recipient} с текстом {body_text}.",
                    target=recipient,
                    phone=clean_phone,
                    message=body_text,
                    app="Telegram",
                    url=url,
                )
            if clean_phone:
                if not clean_phone.startswith("+"):
                    clean_phone = "+" + clean_phone
                url = f"tg://msg?to={urllib.parse.quote(clean_phone)}&text={encoded}"
                return _flat(
                    "open_url",
                    f"Открываю Telegram для {recipient} с текстом {body_text}.",
                    target=recipient,
                    phone=clean_phone,
                    message=body_text,
                    app="Telegram",
                    url=url,
                )
            return _flat(
                "send_telegram",
                f"Ищу {recipient} в контактах и открываю Telegram с текстом {body_text}.",
                target=recipient,
                phone="",
                message=body_text,
                app="Telegram",
                url=f"tg://msg?text={encoded}",
            )
        digits_wa = _normalize_phone_digits(phone)
        encoded_wa = urllib.parse.quote(body_text)
        wa_url = f"https://wa.me/{digits_wa}?text={encoded_wa}" if digits_wa else f"whatsapp://send?text={encoded_wa}"
        res_wa = _flat(
            "send_whatsapp",
            f"Отправляю в WhatsApp для {', '.join(targets)}: {body_text}.",
            target=recipient,
            phone=phone,
            message=body_text,
            app="WhatsApp",
            url=wa_url,
        )
        res_wa["targets"] = targets
        return res_wa

    # 7. Native Call
    call_match = re.search(r"^(?:позвони|набери|call)\s+(.+)", text, flags=re.IGNORECASE)
    if call_match:
        who = call_match.group(1).strip(" ,.:;!?")
        contact = _match_contact(who, contacts or [])
        recipient = contact["name"] if contact else who
        phone = str(contact.get("phone") or "") if contact else (re.sub(r"[^\d+]", "", who) if re.search(r"\d{5,}", who) else "")
        return _flat("call", f"Звоню: {recipient}.", target=recipient, phone=phone)

    # 8. Native Open App (short direct command only)
    open_match = re.match(r"^(?:открой|зайди\s+в|перейди\s+в|запусти|включи)\s+(.+)$", norm)
    if open_match:
        tail = open_match.group(1).strip()
        for app_id, info in APP_SCHEMES_IOS.items():
            if re.fullmatch(rf"(?:приложение\s+)?(?:{info['aliases']})", tail):
                return _flat("open_app", f"Открываю {info['name']}.", app=info["name"], url=info["url"])

    return None
