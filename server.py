"""SkyJet HTTP server — hybrid fast local router + Gemini Flash backend + iPhone PWA."""

from __future__ import annotations

import gzip
import json
import mimetypes
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from gemini_client import DEFAULT_MODEL, ask_gemini, transcribe_audio_gemini
from router import check_voice_guard, route_ios_shortcut_action, route_local_command
from whatsapp_client import (
    fetch_whatsapp_contacts,
    find_whatsapp_chat_id,
    get_whatsapp_status,
    is_green_api_configured,
    send_whatsapp_message,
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

# Start clean: no pre-baked macros to memorize; SkyJet learns from user's own speech
DEFAULT_MACROS: List[Dict[str, Any]] = []
AUTO_PROMOTE_THRESHOLD = 3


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


class SkyJetHandler(BaseHTTPRequestHandler):
    server_version = "SkyJet/1.0"
    macros_path: Path = MACROS_FILE
    habits_path: Path = HABITS_FILE
    contacts_path: Path = CONTACTS_FILE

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
                    "version": "1.0.0",
                    "gemini_configured": bool(os.environ.get("GEMINI_API_KEY")),
                    "gemini_model": DEFAULT_MODEL,
                    "whatsapp_configured": is_green_api_configured(),
                },
            )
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
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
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
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{candidate.name}"')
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

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
            return

        if path == "/api/shortcut":
            text = str(body.get("text") or "").strip()
            screenshot = str(body.get("screenshot") or "").strip() or None
            screenshot_mime = str(body.get("screenshotMime") or "image/jpeg")
            if not text and not screenshot:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty shortcut request"})
                return

            client_contacts = body.get("contacts") if isinstance(body.get("contacts"), list) else []
            contacts = client_contacts + load_contacts(self.contacts_path)
            api_key = str(body.get("apiKey") or "").strip() or None

            # Optional codeword guard inside Shortcut
            if bool(body.get("guardEnabled")):
                guard_state = str(body.get("guardState") or "locked")
                codeword = str(body.get("codeword") or "комета")
                g = check_voice_guard(text, guard_state=guard_state, codeword=codeword, platform="ios_shortcut")
                if g is not None:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "engine": "local",
                            "action": "speak",
                            "reply": g["reply"],
                            "guard_state": g["guard_state"],
                            "target": "",
                            "phone": "",
                            "message": "",
                            "app": "",
                            "url": "",
                            "value": 0,
                            "continue_loop": True,
                            "latency_ms": g["latency_ms"],
                        },
                    )
                    return

            # Layer 1: Native iOS system action (< 2ms)
            if not screenshot:
                # Handle "Повтори" by replaying last spoken command
                norm_in = " ".join(text.lower().split())
                if norm_in in ("повтори", "еще раз", "ещё раз", "repeat") and _RECENT_SHORTCUTS:
                    text = _RECENT_SHORTCUTS[-1]["text"]

                # Check already-promoted autopilot automations first!
                promoted_macros = load_macros(self.macros_path)
                matched_auto = next(
                    (m for m in promoted_macros if m.get("trigger") and m["trigger"] == " ".join(text.lower().split()) and m.get("shortcut_payload")),
                    None,
                )
                if matched_auto is not None:
                    sc_res = dict(matched_auto["shortcut_payload"])
                    sc_res["engine"] = "autopilot"
                    sc_res["autopilot"] = True
                    # If it's a WhatsApp autopilot command and Green-API is active, dispatch live again!
                    if sc_res.get("orig_action") == "send_whatsapp" and is_green_api_configured():
                        sc_res = self._dispatch_autonomous_whatsapp_shortcut(sc_res, contacts)
                    h_info = record_habit(text, sc_res.get("actions", []), habits_path=self.habits_path, macros_path=self.macros_path)
                    sc_res["habit_count"] = h_info["count"]
                    _RECENT_SHORTCUTS.append({"text": text, "action": sc_res.get("action"), "target_query": sc_res.get("target_query", "")})
                    del _RECENT_SHORTCUTS[:-20]
                    self._send_json(HTTPStatus.OK, sc_res)
                    return

                sc_res = route_ios_shortcut_action(text, contacts=contacts)
                if sc_res is not None:
                    if sc_res.get("action") == "habits_report":
                        habits = load_habits(self.habits_path)
                        autos = [h for h in habits if h.get("promoted")]
                        if not habits:
                            reply = "Я пока только учусь — просто говори команды, и самые частые я переведу на автомат."
                        else:
                            top_str = ", ".join(f"«{h['phrase']}» ({h['count']} раза)" for h in habits[:3])
                            reply = f"На автомате уже {len(autos)} команд. Чаще всего ты говоришь: {top_str}."
                        sc_res["action"] = "speak"
                        sc_res["reply"] = reply
                        self._send_json(HTTPStatus.OK, sc_res)
                        return

                    if sc_res.get("action") == "repeat_last":
                        sc_res["action"] = "speak"
                        sc_res["reply"] = "Пока нечего повторять — скажи команду."
                        self._send_json(HTTPStatus.OK, sc_res)
                        return

                    orig_action = sc_res.get("action")
                    if orig_action == "save_contact":
                        upsert_contact(
                            name=sc_res.get("target", ""),
                            phone=sc_res.get("phone", ""),
                            telegram=sc_res.get("message", "") if sc_res.get("app") == "Telegram" else "",
                            contacts_path=self.contacts_path,
                        )
                        sc_res["action"] = "speak"
                    elif orig_action == "send_whatsapp" and is_green_api_configured():
                        sc_res = self._dispatch_autonomous_whatsapp_shortcut(sc_res, contacts)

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
                            norm_key = " ".join(text.lower().split())
                            for m in macros:
                                if m.get("trigger") == norm_key:
                                    m["shortcut_payload"] = sc_payload
                            save_macros(macros, self.macros_path)
                            sc_res["reply"] = str(sc_res.get("reply") or "") + " Запомнил эту команду на автомат."

                    _RECENT_SHORTCUTS.append({"text": text, "action": sc_res.get("action"), "target_query": sc_res.get("target_query", "")})
                    del _RECENT_SHORTCUTS[:-20]
                    self._send_json(HTTPStatus.OK, sc_res)
                    return

            # Layer 2: Gemini 3.5 Flash Lite (+ live web reading + optional screenshot Vision!)
            ai = ask_gemini(
                text=text or "Опиши коротко, что на экране, и чем помочь.",
                api_key=api_key,
                contacts=contacts,
                image_b64=screenshot,
                image_mime=screenshot_mime,
                platform="ios_shortcut",
            )
            flat_action = "speak"
            open_url = ""
            for act in ai.get("actions") or []:
                if isinstance(act, dict) and act.get("type") == "open_url" and not act.get("optional"):
                    flat_action = "open_url"
                    open_url = str(act.get("url") or "")
                    break
            ai_sc = {
                "engine": ai.get("engine", "gemini"),
                "action": flat_action,
                "reply": ai.get("reply", "Готово."),
                "target": "",
                "phone": "",
                "message": "",
                "app": "",
                "url": open_url,
                "value": 0,
                "continue_loop": True,
                "latency_ms": ai.get("latency_ms", 0),
            }
            if text:
                h_info = record_habit(
                    text,
                    ai.get("actions") or [{"type": flat_action, "label": text}],
                    habits_path=self.habits_path,
                    macros_path=self.macros_path,
                )
                ai_sc["habit_count"] = h_info["count"]
                ai_sc["auto_promoted"] = h_info["auto_promoted"]
                if h_info["auto_promoted"]:
                    macros = load_macros(self.macros_path)
                    norm_key = " ".join(text.lower().split())
                    for m in macros:
                        if m.get("trigger") == norm_key:
                            m["shortcut_payload"] = dict(ai_sc)
                    save_macros(macros, self.macros_path)
                    ai_sc["reply"] = str(ai_sc["reply"]) + " Запомнил этот запрос на автомат."
                _RECENT_SHORTCUTS.append({"text": text, "action": ai_sc["action"], "target_query": ""})
                del _RECENT_SHORTCUTS[:-20]
            self._send_json(HTTPStatus.OK, ai_sc)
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

            # Route the accurately transcribed speech through the exact same Guard -> Local -> Gemini pipeline!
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

    def _execute_command_pipeline(self, text: str, body: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(body.get("platform") or "ios")
        api_key = str(body.get("apiKey") or "").strip() or None
        history = body.get("history") if isinstance(body.get("history"), list) else []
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

        # Layer 1: Ultra-fast local router (< 5ms)
        local_result = route_local_command(
            text,
            platform=platform,
            macros=all_macros,
            contacts=contacts,
            shortcut_send=bool(body.get("shortcutSend")),
        )
        if local_result is not None:
            if local_result.get("intent") == "whatsapp_contact_message" and is_green_api_configured():
                local_result = self._dispatch_autonomous_whatsapp_web(local_result, contacts)
            habit_info = record_habit(
                text,
                local_result.get("actions", []),
                habits_path=self.habits_path,
                macros_path=self.macros_path,
            )
            local_result["habit_count"] = habit_info["count"]
            local_result["auto_promoted"] = habit_info["auto_promoted"]
            return local_result

        # Layer 2: Gemini Flash for complex / conversational tasks
        ai_result = ask_gemini(
            text=text,
            api_key=api_key,
            history=history,
            contacts=contacts,
            platform=platform,
        )
        habit_info = record_habit(
            text,
            ai_result.get("actions", []),
            habits_path=self.habits_path,
            macros_path=self.macros_path,
        )
        ai_result["habit_count"] = habit_info["count"]
        ai_result["auto_promoted"] = habit_info["auto_promoted"]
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
            macro_id = parsed.path.split("/api/macros/", 1)[1].strip()
            macros = load_macros(self.macros_path)
            updated = [m for m in macros if m.get("id") != macro_id]
            save_macros(updated, self.macros_path)
            self._send_json(HTTPStatus.OK, {"macros": updated})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})


def create_server(
    host: str = "0.0.0.0",
    port: int = 8080,
    macros_path: Path = MACROS_FILE,
    habits_path: Path = HABITS_FILE,
    contacts_path: Path = CONTACTS_FILE,
) -> ThreadingHTTPServer:
    handler_cls = type(
        "BoundSkyJetHandler",
        (SkyJetHandler,),
        {"macros_path": macros_path, "habits_path": habits_path, "contacts_path": contacts_path},
    )
    return ThreadingHTTPServer((host, port), handler_cls)


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = create_server(host=host, port=port)
    print(f"SkyJet server running on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
