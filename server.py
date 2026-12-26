"""SkyJet v4.0 HTTP server — self-learning local router + pattern compiler + Gemini tool brain + WhatsApp."""

from __future__ import annotations

import gzip
import json
import mimetypes
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from gemini_client import DEFAULT_MODEL, ask_gemini, resolve_youtube_video, transcribe_audio_gemini
from memory_engine import BrainMemory, DEFAULT_STATE_FILE
from router import APP_SCHEMES_IOS, check_voice_guard, route_ios_shortcut_action, route_local_command
from whatsapp_client import (
    fetch_whatsapp_contacts,
    find_whatsapp_chat_id,
    get_cached_contacts_count,
    get_chat_history,
    get_recent_incoming,
    get_whatsapp_status,
    is_green_api_configured,
    send_whatsapp_message,
    start_contacts_warmer,
)


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
MACROS_FILE = DATA_DIR / "macros.json"
HABITS_FILE = DATA_DIR / "habits.json"
CONTACTS_FILE = DATA_DIR / "contacts.json"

_MACROS_LOCK = threading.Lock()
_HABITS_LOCK = threading.Lock()
_CONTACTS_LOCK = threading.Lock()
_RECENT_SHORTCUTS: List[Dict[str, Any]] = []

# Start clean: no pre-baked macros to memorize; SkyJet learns from user's own speech
DEFAULT_MACROS: List[Dict[str, Any]] = []
AUTO_PROMOTE_THRESHOLD = 3


def load_contacts(contacts_path: Path = CONTACTS_FILE) -> List[Dict[str, Any]]:
    with _CONTACTS_LOCK:
        if not contacts_path.exists():
            return []
        try:
            data = json.loads(contacts_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def upsert_contact(
    name: str,
    phone: str = "",
    telegram: str = "",
    contacts_path: Path = CONTACTS_FILE,
) -> List[Dict[str, Any]]:
    with _CONTACTS_LOCK:
        contacts = []
        if contacts_path.exists():
            try:
                data = json.loads(contacts_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    contacts = data
            except Exception:
                contacts = []
        norm = name.strip().lower()
        existing = next((c for c in contacts if str(c.get("name", "")).strip().lower() == norm), None)
        if existing is None:
            contacts.append({"name": name.strip(), "phone": phone, "telegram": telegram})
        else:
            if phone:
                existing["phone"] = phone
            if telegram:
                existing["telegram"] = telegram
        contacts_path.parent.mkdir(parents=True, exist_ok=True)
        contacts_path.write_text(json.dumps(contacts, ensure_ascii=False, indent=2), encoding="utf-8")
        return contacts


def load_habits(habits_path: Path = HABITS_FILE) -> List[Dict[str, Any]]:
    with _HABITS_LOCK:
        if not habits_path.exists():
            return []
        try:
            data = json.loads(habits_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def save_habits(habits: List[Dict[str, Any]], habits_path: Path = HABITS_FILE) -> None:
    with _HABITS_LOCK:
        habits_path.parent.mkdir(parents=True, exist_ok=True)
        habits_path.write_text(json.dumps(habits, ensure_ascii=False, indent=2), encoding="utf-8")


def record_habit(
    phrase: str,
    actions: List[Dict[str, Any]],
    habits_path: Path = HABITS_FILE,
    macros_path: Path = MACROS_FILE,
) -> Dict[str, Any]:
    """Track spoken phrase frequency and auto-promote repeated commands into instant macros."""
    cleaned = " ".join((phrase or "").strip().split())
    norm = cleaned.lower()
    if not norm:
        return {"count": 0, "auto_promoted": False}

    habits = load_habits(habits_path)
    entry = next((h for h in habits if h.get("norm") == norm), None)
    if entry is None:
        entry = {
            "phrase": cleaned,
            "norm": norm,
            "count": 1,
            "actions": actions or [],
            "promoted": False,
        }
        habits.append(entry)
    else:
        entry["count"] = int(entry.get("count", 0)) + 1
        entry["phrase"] = cleaned
        if actions:
            entry["actions"] = actions

    auto_promoted = False
    if entry["count"] >= AUTO_PROMOTE_THRESHOLD and entry.get("actions") and not entry.get("promoted"):
        macros = load_macros(macros_path)
        if not any(m.get("trigger") == norm for m in macros):
            macros.append(
                {
                    "id": f"auto-{abs(hash(norm)) % 100000}",
                    "name": f"Авто: {cleaned[:28]}",
                    "trigger": norm,
                    "actions": entry["actions"],
                    "auto": True,
                }
            )
            save_macros(macros, macros_path)
        entry["promoted"] = True
        auto_promoted = True

    habits.sort(key=lambda h: int(h.get("count", 0)), reverse=True)
    save_habits(habits[:50], habits_path)
    return {"count": entry["count"], "auto_promoted": auto_promoted}


def load_macros(macros_path: Path = MACROS_FILE) -> List[Dict[str, Any]]:
    with _MACROS_LOCK:
        if not macros_path.exists():
            macros_path.parent.mkdir(parents=True, exist_ok=True)
            macros_path.write_text(json.dumps(DEFAULT_MACROS, ensure_ascii=False, indent=2), encoding="utf-8")
            return list(DEFAULT_MACROS)
        try:
            data = json.loads(macros_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else list(DEFAULT_MACROS)
        except Exception:
            return list(DEFAULT_MACROS)


def save_macros(macros: List[Dict[str, Any]], macros_path: Path = MACROS_FILE) -> None:
    with _MACROS_LOCK:
        macros_path.parent.mkdir(parents=True, exist_ok=True)
        macros_path.write_text(json.dumps(macros, ensure_ascii=False, indent=2), encoding="utf-8")


def _base_shortcut_payload(
    *,
    engine: str = "local",
    action: str = "speak",
    reply: str = "Готово.",
    target: str = "",
    target_query: str = "",
    phone: str = "",
    message: str = "",
    app: str = "",
    url: str = "",
    value: int = 0,
    continue_loop: bool = True,
    latency_ms: float = 0.0,
) -> Dict[str, Any]:
    return {
        "engine": engine,
        "action": action,
        "reply": reply,
        "target": target,
        "target_query": target_query,
        "phone": phone,
        "message": message,
        "message_encoded": quote(message) if message else "",
        "app": app,
        "url": url,
        "value": value,
        "value_float": round(value / 100.0, 2),
        "continue_loop": continue_loop,
        "latency_ms": round(float(latency_ms), 2),
    }


class SkyJetHandler(BaseHTTPRequestHandler):
    server_version = "SkyJet/4.0"
    macros_path: Path = MACROS_FILE
    habits_path: Path = HABITS_FILE
    contacts_path: Path = CONTACTS_FILE
    brain: BrainMemory = BrainMemory(DEFAULT_STATE_FILE)

    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("SKYJET_QUIET") != "1":
            super().log_message(format, *args)

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > 6_000_000:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_HEAD(self) -> None:
        self._handle_get(head_only=True)

    def do_GET(self) -> None:
        self._handle_get(head_only=False)

    def _handle_get(self, head_only: bool = False) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "app": "SkyJet",
                    "version": "4.0.0",
                    "gemini_configured": bool(os.environ.get("GEMINI_API_KEY")),
                    "gemini_model": DEFAULT_MODEL,
                    "whatsapp_configured": is_green_api_configured(),
                    "contacts_cached": get_cached_contacts_count(),
                },
            )
            return

        if path == "/api/brain/stats":
            snap = self.brain.get_stats_snapshot()
            snap["whatsapp_configured"] = is_green_api_configured()
            snap["contacts_cached"] = get_cached_contacts_count()
            self._send_json(HTTPStatus.OK, snap)
            return

        if path == "/api/memory":
            self._send_json(HTTPStatus.OK, {"facts": self.brain.list_facts()})
            return

        if path == "/api/thoughts":
            qs = parse_qs(parsed.query)
            q = str((qs.get("q") or [""])[0]).strip()
            self._send_json(HTTPStatus.OK, {"thoughts": self.brain.list_thoughts(q)})
            return

        if path == "/api/whatsapp/status":
            st = get_whatsapp_status()
            if st.get("authorized"):
                st["contacts_count"] = len(fetch_whatsapp_contacts())
            self._send_json(HTTPStatus.OK, st)
            return

        if path == "/api/macros":
            self._send_json(HTTPStatus.OK, {"macros": load_macros(self.macros_path)})
            return

        if path == "/api/habits":
            self._send_json(
                HTTPStatus.OK,
                {
                    "habits": load_habits(self.habits_path),
                    "auto_promote_threshold": AUTO_PROMOTE_THRESHOLD,
                },
            )
            return

        if path == "/api/contacts":
            self._send_json(HTTPStatus.OK, {"contacts": load_contacts(self.contacts_path)})
            return

        if path == "/api/shortcut/recent":
            self._send_json(HTTPStatus.OK, {"recent": _RECENT_SHORTCUTS[-10:]})
            return

        # Serve /ios clean setup page alias
        if path in ("/ios", "/ios/"):
            rel = "ios.html"
        else:
            rel = "index.html" if path in ("/", "") else unquote(path).lstrip("/")
        candidate = (STATIC_DIR / rel).resolve()
        if not str(candidate).startswith(str(STATIC_DIR.resolve())) or not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        mime, _ = mimetypes.guess_type(str(candidate))
        is_binary = candidate.suffix == ".shortcut"
        if candidate.suffix == ".json":
            mime = "application/manifest+json" if candidate.name == "manifest.json" else "application/json"
        elif candidate.suffix == ".js":
            mime = "application/javascript"
        elif candidate.suffix == ".svg":
            mime = "image/svg+xml"
        elif is_binary:
            mime = "application/x-apple-shortcuts"
        content = candidate.read_bytes()
        # Inline CSS and JS into index.html so mobile Safari loads in 1 round-trip
        if candidate.name == "index.html":
            html = content.decode("utf-8")
            css_file = STATIC_DIR / "styles.css"
            js_file = STATIC_DIR / "app.js"
            if css_file.is_file():
                html = html.replace(
                    '<link rel="stylesheet" href="/styles.css" />',
                    f"<style>{css_file.read_text(encoding='utf-8')}</style>",
                )
            if js_file.is_file():
                html = html.replace(
                    '<script src="/app.js"></script>',
                    f"<script>{js_file.read_text(encoding='utf-8')}</script>",
                )
            content = html.encode("utf-8")

        use_gzip = (not is_binary) and ("gzip" in (self.headers.get("Accept-Encoding") or "").lower())
        compressed = False
        if use_gzip and len(content) > 512:
            content = gzip.compress(content, compresslevel=6)
            compressed = True

        self.send_response(HTTPStatus.OK)
        if is_binary:
            ascii_name = candidate.name if candidate.name.isascii() else "SkyJet.shortcut"
            self.send_header("Content-Type", mime)
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(candidate.name)}',
            )
            self.send_header("X-Content-Type-Options", "nosniff")
        else:
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache" if candidate.name == "index.html" else "public, max-age=86400")
        self.end_headers()
        if not head_only:
            self.wfile.write(content)

    # ------------------------------------------------------------------
    # Shared v4.0 Brain & Tool Helpers
    # ------------------------------------------------------------------
    def _build_habits_and_speed_reply(self) -> str:
        habits = load_habits(self.habits_path)
        autos = [h for h in habits if h.get("promoted")]
        stats = self.brain.get_stats_snapshot()
        parts: List[str] = []
        parts.append(f"На автомате уже {len(autos)} команд.")
        if stats["total_requests"] > 0:
            parts.append(
                f"Мгновенных ответов: {stats['fast_percent']}%, средняя скорость {stats['avg_latency_ms']} мс."
            )
        if stats["compiled_patterns"]:
            words = ", ".join(p["prefix"] for p in stats["compiled_patterns"][:4])
            parts.append(f"Выучил твои слова-триггеры: {words}.")
        if stats["facts_count"] or stats["thoughts_count"]:
            parts.append(f"В памяти {stats['facts_count']} фактов и {stats['thoughts_count']} мыслей.")
        if habits:
            top_str = ", ".join(f"«{h['phrase']}» ({h['count']} раза)" for h in habits[:2])
            parts.append(f"Чаще всего: {top_str}.")
        return " ".join(parts)

    def _format_whatsapp_read(
        self,
        target: str,
        contacts: List[Dict[str, Any]],
    ) -> Tuple[str, str]:
        """Read WhatsApp incoming messages (read-only) and return (spoken_reply, contact_name)."""
        if not is_green_api_configured():
            return "Чтение WhatsApp пока не подключено на сервере.", ""

        if target:
            found = find_whatsapp_chat_id(target, local_contacts=contacts)
            if not found:
                return f"Не нашёл контакт {target} в WhatsApp.", ""
            chat_id, display = found
            msgs = get_chat_history(chat_id, count=6)
            incoming = [m for m in msgs if m.get("type") == "incoming"]
            picked = incoming[:3] if incoming else msgs[:2]
            if not picked:
                return f"Последних текстовых сообщений от {display} пока нет.", display
            snippets = "; ".join(f"«{m['text']}»" for m in picked)
            return f"Сообщения от {display}: {snippets}.", display

        items = get_recent_incoming(minutes=1440, limit=5)
        if not items:
            return "За последние сутки новых входящих сообщений в WhatsApp нет.", ""
        lines = [f"{it['sender']}: «{it['text']}»" for it in items[:3]]
        return "Новые сообщения в WhatsApp. " + ". ".join(lines) + ".", items[0]["sender"]

    def _handle_memory_or_thoughts_local(
        self,
        intent: str,
        message: str,
    ) -> Optional[str]:
        if intent == "remember_fact":
            fact = self.brain.add_fact(message)
            if not fact:
                return "Скажи, что именно запомнить."
            return f"Запомнил: {fact['text']}."
        if intent == "recall_facts":
            facts = self.brain.list_facts()
            if not facts:
                return "Пока в личной памяти ничего нет — скажи «Запомни, что...», и я сохраню."
            joined = "; ".join(f["text"] for f in facts[:5])
            return f"Я помню о тебе: {joined}."
        if intent == "forget_fact":
            removed = self.brain.delete_fact_matching(message)
            if removed:
                return f"Удалил из памяти ({removed})."
            return f"В памяти не нашлось записей про «{message}»."
        if intent == "save_thought":
            item = self.brain.add_thought(message)
            if not item:
                return "Скажи мысль, и я сохраню её в твой поток «Мысли»."
            tag_str = ", ".join(item.get("tags") or [])
            return f"Сохранил в «Мысли» (#{tag_str}): {item['text']}."
        if intent == "recall_thoughts":
            items = self.brain.list_thoughts(message)
            if not items:
                return (
                    f"Мыслей про «{message}» пока нет."
                    if message
                    else "Поток «Мысли» пока пуст. Просто скажи: «Мысль: ...»."
                )
            joined = "; ".join(t["text"] for t in items[:4])
            return f"Твои последние мысли: {joined}."
        return None

    def _execute_compiled_pattern(
        self,
        matched: Dict[str, Any],
        contacts: List[Dict[str, Any]],
        for_shortcut: bool,
        req_t0: float,
    ) -> Tuple[Dict[str, Any], str]:
        tool = matched.get("tool")
        last_contact = ""
        if tool == "send_whatsapp":
            targets = matched.get("targets") or []
            msg = str(matched.get("message") or "").strip()
            if is_green_api_configured() and targets and msg:
                outcome = self._send_to_whatsapp_targets(targets, msg, contacts)
                if outcome["sent"]:
                    names = ", ".join(s["name"] for s in outcome["sent"])
                    last_contact = outcome["sent"][0]["name"]
                    reply = f"Отправил в WhatsApp для {names}: {msg}."
                    lat = round((time.perf_counter() - req_t0) * 1000, 2)
                    if for_shortcut:
                        res = _base_shortcut_payload(
                            engine="pattern",
                            action="speak",
                            reply=reply,
                            target=last_contact,
                            message=msg,
                            url=f"https://wa.me/{outcome['sent'][0]['digits']}",
                            latency_ms=lat,
                        )
                        res["sent_to"] = outcome["sent"]
                        res["pattern"] = matched.get("pattern", "")
                        return res, last_contact
                    return {
                        "engine": "pattern",
                        "intent": "whatsapp_contact_message",
                        "pattern": matched.get("pattern", ""),
                        "reply": f"✅ {reply}",
                        "whatsapp_sent": outcome["sent"],
                        "actions": [
                            {
                                "type": "open_url",
                                "url": f"https://wa.me/{s['digits']}",
                                "label": f"Чат: {s['name']}",
                                "optional": True,
                            }
                            for s in outcome["sent"]
                        ],
                        "needs_confirmation": False,
                        "latency_ms": lat,
                    }, last_contact
            # Offline / non-Green-API fallback
            target_str = targets[0] if targets else ""
            last_contact = target_str
            encoded = quote(msg)
            wa_url = f"whatsapp://send?text={encoded}"
            lat = round((time.perf_counter() - req_t0) * 1000, 2)
            reply = f"Отправляю в WhatsApp для {target_str}: {msg}."
            if for_shortcut:
                res = _base_shortcut_payload(
                    engine="pattern",
                    action="send_whatsapp",
                    reply=reply,
                    target=target_str,
                    target_query=target_str[:1].upper() + target_str[1:] if target_str else "",
                    message=msg,
                    app="WhatsApp",
                    url=wa_url,
                    latency_ms=lat,
                )
                res["targets"] = targets
                res["pattern"] = matched.get("pattern", "")
                return res, last_contact
            return {
                "engine": "pattern",
                "intent": "whatsapp_contact_message",
                "pattern": matched.get("pattern", ""),
                "targets": targets,
                "message": msg,
                "reply": reply,
                "actions": [{"type": "open_url", "url": wa_url, "label": f"WhatsApp ({target_str})"}],
                "needs_confirmation": False,
                "latency_ms": lat,
            }, last_contact

        if tool == "play_youtube":
            q = str(matched.get("query") or "").strip()
            yt = resolve_youtube_video(q)
            lat = round((time.perf_counter() - req_t0) * 1000, 2)
            reply = f"Включаю на YouTube: {q}."
            if for_shortcut:
                res = _base_shortcut_payload(
                    engine="pattern",
                    action="open_url",
                    reply=reply,
                    app="YouTube",
                    url=yt["url"],
                    message=q,
                    latency_ms=lat,
                )
                res["video_id"] = yt.get("video_id", "")
                return res, ""
            return {
                "engine": "pattern",
                "intent": "youtube_search",
                "reply": reply,
                "video_id": yt.get("video_id", ""),
                "actions": [{"type": "open_url", "url": yt["url"], "label": f"▶ YouTube: {q}"}],
                "needs_confirmation": False,
                "latency_ms": lat,
            }, ""

        # save_thought
        item = self.brain.add_thought(str(matched.get("text") or ""))
        lat = round((time.perf_counter() - req_t0) * 1000, 2)
        reply = f"Сохранил в «Мысли»: {item.get('text', '')}."
        if for_shortcut:
            return _base_shortcut_payload(engine="pattern", action="speak", reply=reply, latency_ms=lat), ""
        return {
            "engine": "pattern",
            "intent": "save_thought",
            "reply": reply,
            "actions": [],
            "needs_confirmation": False,
            "latency_ms": lat,
        }, ""

    def _execute_gemini_tools(
        self,
        tools: List[Dict[str, Any]],
        user_text: str,
        contacts: List[Dict[str, Any]],
        for_shortcut: bool,
    ) -> Dict[str, Any]:
        """Execute structured tools returned by Gemini Flash (WhatsApp, YouTube, memory, thoughts, iOS)."""
        extra_replies: List[str] = []
        web_actions: List[Dict[str, Any]] = []
        shortcut_override: Dict[str, Any] = {}
        last_contact = ""
        side_effect_ran = False
        executed_tools: List[str] = []

        for t in tools:
            if not isinstance(t, dict):
                continue
            tname = str(t.get("tool") or "").strip().lower()
            if not tname:
                continue

            if tname == "send_whatsapp":
                raw_targets = t.get("targets")
                if isinstance(raw_targets, list):
                    targets = [str(x).strip() for x in raw_targets if str(x).strip()]
                elif t.get("target"):
                    targets = [str(t.get("target")).strip()]
                else:
                    targets = []
                msg = str(t.get("message") or "").strip()
                if not targets or not msg:
                    continue
                side_effect_ran = True
                executed_tools.append("send_whatsapp")
                self.brain.learn_pattern(user_text, "send_whatsapp")
                if is_green_api_configured():
                    outcome = self._send_to_whatsapp_targets(targets, msg, contacts)
                    if outcome["sent"]:
                        names = ", ".join(s["name"] for s in outcome["sent"])
                        last_contact = outcome["sent"][0]["name"]
                        extra_replies.append(f"Отправил в WhatsApp для {names}: {msg}.")
                        for s in outcome["sent"]:
                            web_actions.append(
                                {
                                    "type": "open_url",
                                    "url": f"https://wa.me/{s['digits']}",
                                    "label": f"Чат: {s['name']}",
                                    "optional": True,
                                }
                            )
                    elif outcome["errors"]:
                        extra_replies.append(f"Ошибка отправки WhatsApp: {outcome['errors'][0]}.")
                    elif outcome["missing"]:
                        extra_replies.append(f"Не нашёл в контактах WhatsApp: {', '.join(outcome['missing'])}.")
                else:
                    last_contact = targets[0]
                    encoded = quote(msg)
                    wa_url = f"whatsapp://send?text={encoded}"
                    shortcut_override.update(
                        {
                            "action": "send_whatsapp",
                            "target": targets[0],
                            "target_query": targets[0],
                            "message": msg,
                            "message_encoded": encoded,
                            "app": "WhatsApp",
                            "url": wa_url,
                        }
                    )
                    web_actions.append({"type": "open_url", "url": wa_url, "label": f"WhatsApp ({targets[0]})"})

            elif tname == "read_whatsapp":
                side_effect_ran = True
                executed_tools.append("read_whatsapp")
                target = str(t.get("target") or "").strip()
                read_reply, resolved = self._format_whatsapp_read(target, contacts)
                if resolved:
                    last_contact = resolved
                extra_replies.append(read_reply)

            elif tname == "play_youtube":
                query = str(t.get("query") or "").strip()
                if not query:
                    continue
                side_effect_ran = True
                executed_tools.append("play_youtube")
                self.brain.learn_pattern(user_text, "play_youtube")
                yt = resolve_youtube_video(query)
                shortcut_override.update(
                    {
                        "action": "open_url",
                        "url": yt["url"],
                        "app": "YouTube",
                        "video_id": yt.get("video_id", ""),
                    }
                )
                web_actions.append({"type": "open_url", "url": yt["url"], "label": f"▶ YouTube: {query}"})

            elif tname == "remember_fact":
                fact_text = str(t.get("fact") or t.get("text") or "").strip()
                if fact_text:
                    side_effect_ran = True
                    executed_tools.append("remember_fact")
                    self.brain.add_fact(fact_text)

            elif tname == "save_thought":
                thought_text = str(t.get("text") or "").strip()
                if thought_text:
                    side_effect_ran = True
                    executed_tools.append("save_thought")
                    self.brain.add_thought(thought_text)
                    self.brain.learn_pattern(user_text, "save_thought")

            elif tname == "ios_action":
                act = str(t.get("action") or "").strip().lower()
                if act in ("set_volume", "set_brightness", "flashlight", "timer", "reminder", "note", "open_app", "open_url"):
                    val = int(t.get("value") or 0)
                    msg = str(t.get("message") or "").strip()
                    url = str(t.get("url") or "").strip()
                    if act in ("open_app", "open_url") and not url:
                        app_hint = str(t.get("app") or msg or "").strip().lower()
                        for info in APP_SCHEMES_IOS.values():
                            if app_hint and app_hint in (info["name"].lower(), *info["aliases"].split("|")):
                                url = info["url"]
                                break
                        if not url:
                            # Never return open_app/open_url with empty url — stay in speak mode!
                            continue
                    side_effect_ran = True
                    executed_tools.append(f"ios_action:{act}")
                    shortcut_override.update(
                        {
                            "action": act,
                            "value": val,
                            "value_float": round(val / 100.0, 2),
                            "message": msg,
                            "message_encoded": quote(msg) if msg else "",
                            "url": url,
                        }
                    )
                    if act == "timer" and val > 0:
                        web_actions.append({"type": "start_timer", "seconds": val * 60, "label": f"Таймер {val} мин"})
                    elif act in ("note", "reminder") and msg:
                        web_actions.append({"type": "save_note", "text": msg, "label": "Сохранить заметку"})
                    elif act in ("open_app", "open_url") and url:
                        web_actions.append({"type": "open_url", "url": url, "label": "Открыть"})

        return {
            "extra_replies": extra_replies,
            "web_actions": web_actions,
            "shortcut_override": shortcut_override,
            "last_contact": last_contact,
            "side_effect_ran": side_effect_ran,
            "executed_tools": executed_tools,
        }

    # ------------------------------------------------------------------
    # POST Endpoints
    # ------------------------------------------------------------------
    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
            return

        if path == "/api/memory":
            fact_text = str(body.get("fact") or body.get("text") or "").strip()
            if not fact_text:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Field 'fact' or 'text' is required"})
                return
            fact = self.brain.add_fact(fact_text)
            self._send_json(HTTPStatus.CREATED, {"fact": fact, "facts": self.brain.list_facts()})
            return

        if path == "/api/thoughts":
            thought_text = str(body.get("text") or "").strip()
            tags = body.get("tags") if isinstance(body.get("tags"), list) else None
            if not thought_text:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Field 'text' is required"})
                return
            item = self.brain.add_thought(thought_text, tags=tags)
            self._send_json(HTTPStatus.CREATED, {"thought": item, "thoughts": self.brain.list_thoughts()})
            return

        if path == "/api/shortcut":
            self._handle_shortcut_post(body)
            return

        if path == "/api/voice":
            audio_b64 = str(body.get("audio") or "").strip()
            mime_type = str(body.get("mimeType") or "audio/mp4")
            if not audio_b64:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty audio payload"})
                return

            api_key = str(body.get("apiKey") or "").strip() or None
            stt = transcribe_audio_gemini(audio_b64=audio_b64, mime_type=mime_type, api_key=api_key)
            if not stt.get("ok"):
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "engine": "voice_error",
                        "intent": "stt_error",
                        "transcript": "",
                        "reply": "Не удалось распознать голос через сервер. Проверь интернет или API-ключ.",
                        "error": stt.get("error", ""),
                        "actions": [],
                        "needs_confirmation": False,
                        "latency_ms": stt.get("latency_ms", 0),
                    },
                )
                return

            text = stt.get("transcript", "").strip()
            if not text:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "engine": "voice",
                        "intent": "no_speech",
                        "transcript": "",
                        "reply": "",
                        "actions": [],
                        "needs_confirmation": False,
                        "latency_ms": stt.get("latency_ms", 0),
                    },
                )
                return

            result = self._execute_command_pipeline(text=text, body=body)
            result["transcript"] = text
            result["stt_latency_ms"] = stt.get("latency_ms", 0)
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/command":
            text = str(body.get("text") or "").strip()
            if not text:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty command text"})
                return
            result = self._execute_command_pipeline(text=text, body=body)
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/habits/promote":
            phrase = str(body.get("phrase") or "").strip()
            norm = " ".join(phrase.lower().split())
            habits = load_habits(self.habits_path)
            entry = next((h for h in habits if h.get("norm") == norm), None)
            actions = body.get("actions") or (entry.get("actions") if entry else [])
            if not norm or not actions:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Phrase and at least one action are required to promote"},
                )
                return
            macros = load_macros(self.macros_path)
            if not any(m.get("trigger") == norm for m in macros):
                macros.append(
                    {
                        "id": f"auto-{abs(hash(norm)) % 100000}",
                        "name": f"Авто: {phrase[:28]}",
                        "trigger": norm,
                        "actions": actions,
                        "auto": True,
                    }
                )
                save_macros(macros, self.macros_path)
            if entry:
                entry["promoted"] = True
                save_habits(habits, self.habits_path)
            self._send_json(HTTPStatus.OK, {"macros": macros, "habits": habits})
            return

        if path == "/api/macros":
            name = str(body.get("name") or "").strip()
            trigger = str(body.get("trigger") or "").strip().lower()
            actions = body.get("actions")
            if not name or not trigger or not isinstance(actions, list) or not actions:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Fields 'name', 'trigger', and non-empty 'actions' are required"},
                )
                return
            macros = load_macros(self.macros_path)
            macro_id = f"macro-{len(macros) + 1}-{abs(hash(trigger)) % 10000}"
            new_macro = {"id": macro_id, "name": name, "trigger": trigger, "actions": actions}
            macros.append(new_macro)
            save_macros(macros, self.macros_path)
            self._send_json(HTTPStatus.CREATED, {"macro": new_macro, "macros": macros})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})

    def _finalize_shortcut(
        self,
        sc_res: Dict[str, Any],
        *,
        session_id: str,
        user_text: str,
        last_contact: str = "",
        req_t0: float,
    ) -> None:
        total_ms = round((time.perf_counter() - req_t0) * 1000, 2)
        sc_res["latency_ms"] = total_ms
        self.brain.record_telemetry(str(sc_res.get("engine") or "local"), total_ms)
        if user_text:
            self.brain.update_session(
                session_id,
                user_text,
                str(sc_res.get("reply") or ""),
                last_contact=last_contact,
            )
            _RECENT_SHORTCUTS.append(
                {
                    "text": user_text,
                    "action": sc_res.get("action"),
                    "target_query": sc_res.get("target_query", ""),
                }
            )
            del _RECENT_SHORTCUTS[:-20]
        self._send_json(HTTPStatus.OK, sc_res)

    def _handle_shortcut_post(self, body: Dict[str, Any]) -> None:
        req_t0 = time.perf_counter()
        text = str(body.get("text") or "").strip()
        screenshot = str(body.get("screenshot") or "").strip() or None
        screenshot_mime = str(body.get("screenshotMime") or "image/jpeg")
        if not text and not screenshot:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty shortcut request"})
            return

        session_id = str(body.get("sessionId") or "iphone-kometa").strip() or "iphone-kometa"
        session = self.brain.get_session(session_id)
        client_contacts = body.get("contacts") if isinstance(body.get("contacts"), list) else []
        contacts = client_contacts + load_contacts(self.contacts_path)
        api_key = str(body.get("apiKey") or "").strip() or None

        # Optional codeword guard inside Shortcut
        if bool(body.get("guardEnabled")):
            guard_state = str(body.get("guardState") or "locked")
            codeword = str(body.get("codeword") or "комета")
            g = check_voice_guard(text, guard_state=guard_state, codeword=codeword, platform="ios_shortcut")
            if g is not None:
                res = _base_shortcut_payload(
                    engine="local",
                    action="speak",
                    reply=g["reply"],
                    latency_ms=g["latency_ms"],
                )
                res["guard_state"] = g["guard_state"]
                self._send_json(HTTPStatus.OK, res)
                return

        # Fast Layers (when no screenshot is attached)
        if not screenshot:
            norm_in = " ".join(text.lower().split())
            if norm_in in ("повтори", "еще раз", "ещё раз", "repeat") and _RECENT_SHORTCUTS:
                text = _RECENT_SHORTCUTS[-1]["text"]
                norm_in = " ".join(text.lower().split())

            # Layer 0.5: Compiled self-learned speech pattern (< 3ms, zero LLM!)
            compiled = self.brain.match_compiled_pattern(text)
            if compiled is not None:
                sc_res, lc = self._execute_compiled_pattern(compiled, contacts, for_shortcut=True, req_t0=req_t0)
                self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, last_contact=lc, req_t0=req_t0)
                return

            # Layer 0.7: Already-promoted exact autopilot macros
            promoted_macros = load_macros(self.macros_path)
            matched_auto = next(
                (m for m in promoted_macros if m.get("trigger") and m["trigger"] == norm_in and m.get("shortcut_payload")),
                None,
            )
            if matched_auto is not None:
                sc_res = dict(matched_auto["shortcut_payload"])
                sc_res["engine"] = "autopilot"
                sc_res["autopilot"] = True
                lc = ""
                if sc_res.get("orig_action") == "send_whatsapp" and is_green_api_configured():
                    sc_res = self._dispatch_autonomous_whatsapp_shortcut(sc_res, contacts)
                    if sc_res.get("sent_to"):
                        lc = sc_res["sent_to"][0]["name"]
                h_info = record_habit(text, sc_res.get("actions", []), habits_path=self.habits_path, macros_path=self.macros_path)
                sc_res["habit_count"] = h_info["count"]
                self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, last_contact=lc, req_t0=req_t0)
                return

            # Layer 1: Ultra-fast local iOS action router (< 2ms)
            sc_res = route_ios_shortcut_action(text, contacts=contacts)
            if sc_res is not None:
                orig_action = sc_res.get("action")
                last_contact = ""

                if orig_action == "habits_report":
                    sc_res["action"] = "speak"
                    sc_res["reply"] = self._build_habits_and_speed_reply()
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                    return

                if orig_action == "repeat_last":
                    sc_res["action"] = "speak"
                    sc_res["reply"] = "Пока нечего повторять — скажи команду."
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                    return

                mem_reply = self._handle_memory_or_thoughts_local(str(orig_action or ""), str(sc_res.get("message") or ""))
                if mem_reply is not None:
                    sc_res["action"] = "speak"
                    sc_res["reply"] = mem_reply
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                    return

                if orig_action == "read_whatsapp":
                    read_reply, resolved = self._format_whatsapp_read(str(sc_res.get("target") or ""), contacts)
                    sc_res["action"] = "speak"
                    sc_res["reply"] = read_reply
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, last_contact=resolved, req_t0=req_t0)
                    return

                if orig_action == "reply_last_contact":
                    prev_who = session.get("last_contact", "")
                    msg_body = str(sc_res.get("message") or "").strip()
                    if not prev_who:
                        sc_res["action"] = "speak"
                        sc_res["reply"] = "Не знаю кому ответить — назови имя контакта."
                        self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                        return
                    sc_res["action"] = "send_whatsapp"
                    sc_res["target"] = prev_who
                    sc_res["target_query"] = prev_who
                    sc_res["targets"] = [prev_who]
                    sc_res["message"] = msg_body
                    sc_res["message_encoded"] = quote(msg_body)
                    sc_res["url"] = f"whatsapp://send?text={quote(msg_body)}"
                    sc_res["reply"] = f"Отвечаю {prev_who} в WhatsApp: {msg_body}."
                    last_contact = prev_who
                    if is_green_api_configured():
                        sc_res = self._dispatch_autonomous_whatsapp_shortcut(sc_res, contacts)
                        if sc_res.get("sent_to"):
                            last_contact = sc_res["sent_to"][0]["name"]
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, last_contact=last_contact, req_t0=req_t0)
                    return

                if orig_action == "play_youtube":
                    q = str(sc_res.get("message") or "").strip()
                    yt = resolve_youtube_video(q)
                    sc_res["action"] = "open_url"
                    sc_res["url"] = yt["url"]
                    sc_res["video_id"] = yt.get("video_id", "")
                    self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                    return

                if orig_action == "save_contact":
                    upsert_contact(
                        name=sc_res.get("target", ""),
                        phone=sc_res.get("phone", ""),
                        telegram=sc_res.get("message", "") if sc_res.get("app") == "Telegram" else "",
                        contacts_path=self.contacts_path,
                    )
                    sc_res["action"] = "speak"
                elif orig_action == "send_whatsapp":
                    last_contact = str(sc_res.get("target") or "")
                    if is_green_api_configured():
                        sc_res = self._dispatch_autonomous_whatsapp_shortcut(sc_res, contacts)
                        if sc_res.get("sent_to"):
                            last_contact = sc_res["sent_to"][0]["name"]
                elif orig_action in ("send_telegram", "send_sms", "call"):
                    last_contact = str(sc_res.get("target") or "")

                # Self-learning: track frequency and auto-promote repeated commands after 3 repeats!
                if orig_action not in ("stop", "save_contact", "habits_report", "repeat_last"):
                    sc_payload = dict(sc_res)
                    sc_payload["orig_action"] = orig_action
                    h_info = record_habit(
                        text,
                        [{"type": orig_action or "speak", "label": text}],
                        habits_path=self.habits_path,
                        macros_path=self.macros_path,
                    )
                    sc_res["habit_count"] = h_info["count"]
                    sc_res["auto_promoted"] = h_info["auto_promoted"]
                    if h_info["auto_promoted"]:
                        macros = load_macros(self.macros_path)
                        for m in macros:
                            if m.get("trigger") == norm_in:
                                m["shortcut_payload"] = sc_payload
                        save_macros(macros, self.macros_path)
                        sc_res["reply"] = str(sc_res.get("reply") or "") + " Запомнил эту команду на автомат."

                self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, last_contact=last_contact, req_t0=req_t0)
                return

            # Layer 1.5: Semantic Q&A Cache (< 2ms for repeated stable questions!)
            cached_reply = self.brain.get_cached_answer(text)
            if cached_reply:
                sc_res = _base_shortcut_payload(engine="cache", action="speak", reply=cached_reply)
                self._finalize_shortcut(sc_res, session_id=session_id, user_text=text, req_t0=req_t0)
                return

        # Layer 2: Gemini 3.5 Flash Lite Universal Tool Brain (+ parallel live web + personal memory!)
        facts_list = [f["text"] for f in self.brain.list_facts()]
        ai = ask_gemini(
            text=text or "Опиши коротко, что на экране, и чем помочь.",
            api_key=api_key,
            history=session.get("history"),
            contacts=contacts,
            facts=facts_list,
            last_contact=session.get("last_contact", ""),
            image_b64=screenshot,
            image_mime=screenshot_mime,
            platform="ios_shortcut",
        )
        tool_exec = self._execute_gemini_tools(
            ai.get("tools") or [],
            user_text=text,
            contacts=contacts,
            for_shortcut=True,
        )
        reply = str(ai.get("reply") or "Готово.").strip()
        if tool_exec["extra_replies"]:
            extra = " ".join(tool_exec["extra_replies"])
            if extra.lower() not in reply.lower():
                reply = f"{extra} {reply}".strip() if len(reply) > 12 else extra

        flat_action = "speak"
        open_url = ""
        for act in ai.get("actions") or []:
            if isinstance(act, dict) and act.get("type") == "open_url" and not act.get("optional"):
                flat_action = "open_url"
                open_url = str(act.get("url") or "")
                break

        ai_sc = _base_shortcut_payload(
            engine=ai.get("engine", "gemini"),
            action=flat_action,
            reply=reply,
            url=open_url,
            latency_ms=ai.get("latency_ms", 0),
        )
        if tool_exec["shortcut_override"]:
            ai_sc.update(tool_exec["shortcut_override"])
        if tool_exec["executed_tools"]:
            ai_sc["executed_tools"] = tool_exec["executed_tools"]

        if text and not screenshot and not tool_exec["side_effect_ran"] and ai.get("engine") == "gemini":
            self.brain.cache_answer(text, reply)

        if text:
            h_info = record_habit(
                text,
                ai.get("actions") or [{"type": ai_sc["action"], "label": text}],
                habits_path=self.habits_path,
                macros_path=self.macros_path,
            )
            ai_sc["habit_count"] = h_info["count"]
            ai_sc["auto_promoted"] = h_info["auto_promoted"]
            if h_info["auto_promoted"] and not tool_exec["side_effect_ran"]:
                macros = load_macros(self.macros_path)
                norm_key = " ".join(text.lower().split())
                for m in macros:
                    if m.get("trigger") == norm_key:
                        m["shortcut_payload"] = dict(ai_sc)
                save_macros(macros, self.macros_path)
                ai_sc["reply"] = str(ai_sc["reply"]) + " Запомнил этот запрос на автомат."

        self._finalize_shortcut(
            ai_sc,
            session_id=session_id,
            user_text=text,
            last_contact=tool_exec["last_contact"],
            req_t0=req_t0,
        )

    def _execute_command_pipeline(self, text: str, body: Dict[str, Any]) -> Dict[str, Any]:
        req_t0 = time.perf_counter()
        platform = str(body.get("platform") or "ios")
        session_id = str(body.get("sessionId") or "web-default").strip() or "web-default"
        session = self.brain.get_session(session_id)
        api_key = str(body.get("apiKey") or "").strip() or None
        client_history = body.get("history") if isinstance(body.get("history"), list) else []
        history = client_history if client_history else session.get("history", [])
        client_macros = body.get("macros") if isinstance(body.get("macros"), list) else []
        client_contacts = body.get("contacts") if isinstance(body.get("contacts"), list) else []
        contacts = client_contacts + load_contacts(self.contacts_path)
        all_macros = client_macros + load_macros(self.macros_path)

        # Layer 0: Voice Guard ("Старт SkyJet" -> codeword verification)
        if bool(body.get("guardEnabled")):
            guard_state = str(body.get("guardState") or "locked")
            codeword = str(body.get("codeword") or "комета")
            guard_result = check_voice_guard(
                text,
                guard_state=guard_state,
                codeword=codeword,
                platform=platform,
            )
            if guard_result is not None:
                return guard_result

        # Layer 0.5: Compiled self-learned speech pattern (< 3ms, zero LLM!)
        compiled = self.brain.match_compiled_pattern(text)
        if compiled is not None:
            res, lc = self._execute_compiled_pattern(compiled, contacts, for_shortcut=False, req_t0=req_t0)
            res["platform"] = platform
            self.brain.record_telemetry("pattern", res.get("latency_ms", 0))
            self.brain.update_session(session_id, text, str(res.get("reply") or ""), last_contact=lc)
            return res

        # Layer 1: Ultra-fast local router (< 5ms)
        local_result = route_local_command(
            text,
            platform=platform,
            macros=all_macros,
            contacts=contacts,
            shortcut_send=bool(body.get("shortcutSend")),
        )
        if local_result is not None:
            intent = str(local_result.get("intent") or "")
            last_contact = ""

            if intent == "habits_report":
                local_result["reply"] = self._build_habits_and_speed_reply()
            elif intent in ("remember_fact", "recall_facts", "forget_fact", "save_thought", "recall_thoughts"):
                mem_reply = self._handle_memory_or_thoughts_local(intent, str(local_result.get("message") or ""))
                if mem_reply is not None:
                    local_result["reply"] = mem_reply
            elif intent == "read_whatsapp":
                read_reply, resolved = self._format_whatsapp_read(str(local_result.get("target") or ""), contacts)
                local_result["reply"] = read_reply
                last_contact = resolved
            elif intent == "reply_last_contact":
                prev_who = session.get("last_contact", "")
                msg_body = str(local_result.get("message") or "").strip()
                if not prev_who:
                    local_result["reply"] = "Не знаю кому ответить — назови имя контакта."
                else:
                    local_result["targets"] = [prev_who]
                    local_result["message"] = msg_body
                    local_result["reply"] = f"Отвечаю {prev_who}: «{msg_body}»."
                    local_result["actions"] = [
                        {"type": "open_url", "url": f"whatsapp://send?text={quote(msg_body)}", "label": f"WhatsApp ({prev_who})"}
                    ]
                    last_contact = prev_who
                    if is_green_api_configured():
                        local_result = self._dispatch_autonomous_whatsapp_web(local_result, contacts)
                        if local_result.get("whatsapp_sent"):
                            last_contact = local_result["whatsapp_sent"][0]["name"]
            elif intent == "youtube_search" and local_result.get("youtube_query"):
                yt = resolve_youtube_video(str(local_result["youtube_query"]))
                local_result["video_id"] = yt.get("video_id", "")
                local_result["actions"] = [
                    {"type": "open_url", "url": yt["url"], "label": f"▶ YouTube: {local_result['youtube_query']}"}
                ]
            elif intent == "whatsapp_contact_message":
                targets = local_result.get("targets") or []
                if targets:
                    last_contact = str(targets[0])
                if is_green_api_configured():
                    local_result = self._dispatch_autonomous_whatsapp_web(local_result, contacts)
                    if local_result.get("whatsapp_sent"):
                        last_contact = local_result["whatsapp_sent"][0]["name"]

            habit_info = record_habit(
                text,
                local_result.get("actions", []),
                habits_path=self.habits_path,
                macros_path=self.macros_path,
            )
            local_result["habit_count"] = habit_info["count"]
            local_result["auto_promoted"] = habit_info["auto_promoted"]
            total_ms = round((time.perf_counter() - req_t0) * 1000, 2)
            local_result["latency_ms"] = total_ms
            self.brain.record_telemetry(str(local_result.get("engine") or "local"), total_ms)
            self.brain.update_session(session_id, text, str(local_result.get("reply") or ""), last_contact=last_contact)
            return local_result

        # Layer 1.5: Semantic Q&A Cache (< 2ms for repeated stable questions!)
        cached_reply = self.brain.get_cached_answer(text)
        if cached_reply:
            total_ms = round((time.perf_counter() - req_t0) * 1000, 2)
            self.brain.record_telemetry("cache", total_ms)
            self.brain.update_session(session_id, text, cached_reply)
            return {
                "engine": "cache",
                "intent": "cached_answer",
                "reply": cached_reply,
                "actions": [],
                "needs_confirmation": False,
                "latency_ms": total_ms,
                "platform": platform,
            }

        # Layer 2: Gemini Flash Universal Tool Brain (+ personal memory + parallel live web)
        facts_list = [f["text"] for f in self.brain.list_facts()]
        ai_result = ask_gemini(
            text=text,
            api_key=api_key,
            history=history,
            contacts=contacts,
            facts=facts_list,
            last_contact=session.get("last_contact", ""),
            platform=platform,
        )
        tool_exec = self._execute_gemini_tools(
            ai_result.get("tools") or [],
            user_text=text,
            contacts=contacts,
            for_shortcut=False,
        )
        if tool_exec["extra_replies"]:
            extra = " ".join(tool_exec["extra_replies"])
            cur = str(ai_result.get("reply") or "").strip()
            if extra.lower() not in cur.lower():
                ai_result["reply"] = f"{extra} {cur}".strip() if len(cur) > 12 else extra
        if tool_exec["web_actions"]:
            ai_result["actions"] = list(tool_exec["web_actions"]) + list(ai_result.get("actions") or [])
        if tool_exec["executed_tools"]:
            ai_result["executed_tools"] = tool_exec["executed_tools"]

        if not tool_exec["side_effect_ran"] and ai_result.get("engine") == "gemini":
            self.brain.cache_answer(text, str(ai_result.get("reply") or ""))

        habit_info = record_habit(
            text,
            ai_result.get("actions", []),
            habits_path=self.habits_path,
            macros_path=self.macros_path,
        )
        ai_result["habit_count"] = habit_info["count"]
        ai_result["auto_promoted"] = habit_info["auto_promoted"]
        total_ms = round((time.perf_counter() - req_t0) * 1000, 2)
        ai_result["latency_ms"] = total_ms
        self.brain.record_telemetry(str(ai_result.get("engine") or "gemini"), total_ms)
        self.brain.update_session(
            session_id,
            text,
            str(ai_result.get("reply") or ""),
            last_contact=tool_exec["last_contact"],
        )
        return ai_result

    def _send_to_whatsapp_targets(
        self,
        targets: List[str],
        message: str,
        local_contacts: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        wa_contacts = fetch_whatsapp_contacts()
        sent: List[Dict[str, str]] = []
        missing: List[str] = []
        errors: List[str] = []
        for t in targets:
            found = find_whatsapp_chat_id(t, local_contacts=local_contacts, wa_contacts=wa_contacts)
            if not found:
                missing.append(t)
                continue
            chat_id, display = found
            res = send_whatsapp_message(chat_id, message)
            if res.get("ok"):
                digits = chat_id.split("@", 1)[0]
                sent.append({"name": display, "chatId": chat_id, "digits": digits})
            else:
                errors.append(f"{display} ({res.get('error', 'ошибка')})")
        return {"sent": sent, "missing": missing, "errors": errors}

    def _dispatch_autonomous_whatsapp_shortcut(
        self, sc_res: Dict[str, Any], contacts: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        targets = sc_res.get("targets") or ([sc_res["target"]] if sc_res.get("target") else [])
        message = str(sc_res.get("message") or "").strip()
        if not targets or not message:
            return sc_res
        outcome = self._send_to_whatsapp_targets(targets, message, contacts)
        if outcome["sent"]:
            names = ", ".join(s["name"] for s in outcome["sent"])
            reply = f"Отправил в WhatsApp для {names}: {message}."
            if outcome["missing"]:
                reply += f" Не нашёл в контактах: {', '.join(outcome['missing'])}."
            sc_res["action"] = "speak"  # Stay in autonomous continuous voice loop!
            sc_res["reply"] = reply
            sc_res["sent_to"] = outcome["sent"]
            sc_res["url"] = f"https://wa.me/{outcome['sent'][0]['digits']}"
            return sc_res
        if outcome["errors"]:
            sc_res["action"] = "speak"
            sc_res["reply"] = f"Не удалось отправить через WhatsApp: {outcome['errors'][0]}."
            return sc_res
        if outcome["missing"]:
            sc_res["action"] = "speak"
            sc_res["reply"] = (
                f"Не нашёл в контактах WhatsApp: {', '.join(outcome['missing'])}. "
                f"Скажи: запомни, имя и номер."
            )
            return sc_res
        return sc_res

    def _dispatch_autonomous_whatsapp_web(
        self, local_res: Dict[str, Any], contacts: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        targets = local_res.get("targets") or []
        message = str(local_res.get("message") or "").strip()
        if not targets or not message:
            return local_res
        outcome = self._send_to_whatsapp_targets(targets, message, contacts)
        if outcome["sent"]:
            names = ", ".join(s["name"] for s in outcome["sent"])
            reply = f"✅ Отправил в WhatsApp ({names}): «{message}»."
            if outcome["missing"]:
                reply += f" Не нашёл: {', '.join(outcome['missing'])}."
            local_res["reply"] = reply
            local_res["whatsapp_sent"] = outcome["sent"]
            local_res["actions"] = [
                {
                    "type": "open_url",
                    "url": f"https://wa.me/{s['digits']}",
                    "label": f"Посмотреть чат: {s['name']}",
                    "optional": True,
                }
                for s in outcome["sent"]
            ]
            return local_res
        if outcome["errors"]:
            local_res["reply"] = f"Ошибка отправки WhatsApp: {outcome['errors'][0]}."
            local_res["actions"] = []
            return local_res
        return local_res

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/macros/"):
            macro_id = unquote(parsed.path.split("/api/macros/", 1)[1].strip())
            macros = load_macros(self.macros_path)
            updated = [m for m in macros if m.get("id") != macro_id]
            save_macros(updated, self.macros_path)
            self._send_json(HTTPStatus.OK, {"macros": updated})
            return
        if parsed.path.startswith("/api/memory/"):
            target = unquote(parsed.path.split("/api/memory/", 1)[1].strip())
            removed = self.brain.delete_fact_matching(target)
            self._send_json(HTTPStatus.OK, {"removed": removed, "facts": self.brain.list_facts()})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})


def create_server(
    host: str = "0.0.0.0",
    port: int = 8080,
    macros_path: Path = MACROS_FILE,
    habits_path: Path = HABITS_FILE,
    contacts_path: Path = CONTACTS_FILE,
    brain_path: Path = DEFAULT_STATE_FILE,
) -> ThreadingHTTPServer:
    brain = BrainMemory(state_path=brain_path)
    handler_cls = type(
        "BoundSkyJetHandler",
        (SkyJetHandler,),
        {
            "macros_path": macros_path,
            "habits_path": habits_path,
            "contacts_path": contacts_path,
            "brain": brain,
        },
    )
    return ThreadingHTTPServer((host, port), handler_cls)


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    start_contacts_warmer()
    server = create_server(host=host, port=port)
    print(f"SkyJet v4.0 server running on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
