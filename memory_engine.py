"""SkyJet v4.0 Self-Learning Memory, Pattern Compiler, Semantic Cache, Thoughts & Telemetry."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_STATE_FILE = Path(__file__).resolve().parent / "data" / "brain_state.json"

_VOLATILE_QUERY_RE = re.compile(
    r"\b(?:погода|курс|доллар|евро|тенге|рубл|новост|сегодня|сейчас|время|который час|"
    r"сообщени|написал|написала|whatsapp|ватсап|телеграм|telegram|таймер|напомни|включи|открой)\b",
    flags=re.IGNORECASE,
)


_PATTERN_STOPWORDS = {
    "открой", "напиши", "отправь", "запомни", "мысль", "можешь", "можно",
    "пожалуйста", "скажи", "спроси", "посмотри", "проверь", "сделай", "давай",
    "хочу", "нужно", "надо", "помоги", "подскажи", "зайди", "узнай", "найди",
    "поищи", "включи", "запусти", "покажи", "расскажи", "объясни", "переведи",
    "как", "что", "кто", "где", "когда", "почему", "сколько", "какой", "какая",
    "какие", "есть", "будет", "привет", "слушай", "короче", "типа",
}

_OTHER_APP_RE = re.compile(
    r"\b(?:instagram|инстаграм\w*|whatsapp|ватсап\w*|telegram|телеграм\w*|gemini|джемини|safari|сафари|tiktok|тикток)\b",
    flags=re.IGNORECASE,
)


def _norm(text: str) -> str:
    cleaned = re.sub(r"[^\w\s:+.,/?@#%-]", " ", (text or "").lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BrainMemory:
    """Thread-safe adaptive memory that makes SkyJet faster and smarter with every request."""

    def __init__(self, state_path: Path = DEFAULT_STATE_FILE) -> None:
        self.state_path = Path(state_path)
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = self._default_state()
        self._load()

    @staticmethod
    def _default_state() -> Dict[str, Any]:
        return {
            "facts": [],          # [{"id": ..., "text": ..., "created_at": ...}]
            "thoughts": [],       # [{"id": ..., "text": ..., "tags": [...], "created_at": ...}]
            "patterns": [],       # [{"prefix": "передай", "tool": "send_whatsapp", "count": 2, "compiled": True}]
            "qa_cache": {},       # norm_query -> {"reply": ..., "ts": float, "hits": int}
            "sessions": {},       # session_id -> {"history": [...], "last_contact": str, "last_app": str, "pending_action": dict|None}
            "settings": {
                "safety_gate": True,  # Ask confirmation before multi-recipient sends / deletions
            },
            "stats": {
                "total_requests": 0,
                "fast_requests": 0,      # local / cache / compiled pattern (< 50ms)
                "ai_requests": 0,
                "cache_hits": 0,
                "pattern_hits": 0,
                "total_latency_ms": 0.0,
                "recent_latencies": [],  # last 40 latencies
            },
        }

    def _load(self) -> None:
        with self._lock:
            loaded = False
            if self.state_path.exists():
                try:
                    raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for k, v in self._default_state().items():
                            raw.setdefault(k, v)
                        self._state = raw
                        loaded = True
                except Exception:
                    pass
            if loaded:
                self._state["patterns"] = [
                    p for p in self._state.get("patterns", [])
                    if p.get("prefix") not in _PATTERN_STOPWORDS
                ]
            if not loaded:
                self._try_pull_gist_locked()

    def _save_locked(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        # Optional async backup to private GitHub Gist if configured via env vars
        gist_id = (os.environ.get("SKYJET_GIST_ID") or "").strip()
        gist_token = (os.environ.get("SKYJET_GIST_TOKEN") or "").strip()
        if gist_id and gist_token:
            snapshot = json.dumps(self._state, ensure_ascii=False)
            threading.Thread(
                target=self._push_gist_bg,
                args=(gist_id, gist_token, snapshot),
                daemon=True,
            ).start()

    def _try_pull_gist_locked(self) -> None:
        gist_id = (os.environ.get("SKYJET_GIST_ID") or "").strip()
        gist_token = (os.environ.get("SKYJET_GIST_TOKEN") or "").strip()
        if not gist_id or not gist_token:
            return
        try:
            req = urllib.request.Request(
                f"https://api.github.com/gists/{gist_id}",
                headers={"Authorization": f"Bearer {gist_token}", "User-Agent": "SkyJet/4.0"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            file_obj = (body.get("files") or {}).get("skyjet_brain.json")
            if file_obj and file_obj.get("content"):
                raw = json.loads(file_obj["content"])
                if isinstance(raw, dict):
                    for k, v in self._default_state().items():
                        raw.setdefault(k, v)
                    self._state = raw
        except Exception:
            pass

    @staticmethod
    def _push_gist_bg(gist_id: str, gist_token: str, snapshot: str) -> None:
        try:
            payload = json.dumps({"files": {"skyjet_brain.json": {"content": snapshot}}}).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.github.com/gists/{gist_id}",
                data=payload,
                headers={
                    "Authorization": f"Bearer {gist_token}",
                    "Content-Type": "application/json",
                    "User-Agent": "SkyJet/4.0",
                },
                method="PATCH",
            )
            with urllib.request.urlopen(req, timeout=8):
                pass
        except Exception:
            pass

    # --- Personal Facts ---
    def add_fact(self, text: str) -> Dict[str, Any]:
        cleaned = " ".join((text or "").strip().split())
        if not cleaned:
            return {}
        with self._lock:
            norm_new = _norm(cleaned)
            for f in self._state["facts"]:
                if _norm(f.get("text", "")) == norm_new:
                    return f
            fact = {
                "id": f"fact-{int(time.time() * 1000) % 1000000}",
                "text": cleaned,
                "created_at": _now_iso(),
            }
            self._state["facts"].insert(0, fact)
            self._state["facts"] = self._state["facts"][:60]
            self._save_locked()
            return fact

    def list_facts(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._state["facts"])

    def delete_fact_matching(self, query: str) -> int:
        q = _norm(query)
        if not q:
            return 0
        with self._lock:
            before = len(self._state["facts"])
            self._state["facts"] = [
                f for f in self._state["facts"]
                if q not in _norm(f.get("text", "")) and f.get("id") != query
            ]
            removed = before - len(self._state["facts"])
            if removed:
                self._save_locked()
            return removed

    # --- Future «Мысли» (Thoughts & Insights) stream ---
    @staticmethod
    def _auto_tags(text: str) -> List[str]:
        low = text.lower()
        tags = []
        rules = [
            ("бизнес", ("бизнес", "деньг", "продаж", "клиент", "проект", "стартап", "доход")),
            ("идея", ("идея", "придумал", "фишка", "сделать", "приложени", "программ")),
            ("книги", ("книг", "прочита", "автор", "подкаст", "учёб", "учеб")),
            ("личное", ("семья", "мама", "папа", "спорт", "здоров", "трениров")),
        ]
        for tag, keys in rules:
            if any(k in low for k in keys):
                tags.append(tag)
        return tags or ["мысль"]

    def add_thought(self, text: str, tags: Optional[List[str]] = None) -> Dict[str, Any]:
        cleaned = " ".join((text or "").strip().split())
        if not cleaned:
            return {}
        with self._lock:
            item = {
                "id": f"thought-{int(time.time() * 1000) % 1000000}",
                "text": cleaned,
                "tags": tags if tags else self._auto_tags(cleaned),
                "created_at": _now_iso(),
            }
            self._state["thoughts"].insert(0, item)
            self._state["thoughts"] = self._state["thoughts"][:200]
            self._save_locked()
            return item

    def list_thoughts(self, query: str = "") -> List[Dict[str, Any]]:
        q = _norm(query)
        with self._lock:
            items = list(self._state["thoughts"])
        if not q:
            return items
        return [
            t for t in items
            if q in _norm(t.get("text", "")) or any(q in _norm(tag) for tag in t.get("tags", []))
        ]

    # --- Dialog Session Context (enables "Ответь ей: ...", "А сколько это в тенге?") ---
    def get_session(self, session_id: str = "default") -> Dict[str, Any]:
        sid = (session_id or "default").strip()
        with self._lock:
            sess = self._state["sessions"].get(sid)
            if not sess:
                return {"history": [], "last_contact": "", "last_app": "", "pending_action": None}
            return {
                "history": list(sess.get("history") or []),
                "last_contact": str(sess.get("last_contact") or ""),
                "last_app": str(sess.get("last_app") or ""),
                "pending_action": dict(sess["pending_action"]) if isinstance(sess.get("pending_action"), dict) else None,
            }

    def set_pending_action(self, session_id: str, pending: Optional[Dict[str, Any]]) -> None:
        sid = (session_id or "default").strip()
        with self._lock:
            sess = self._state["sessions"].setdefault(
                sid, {"history": [], "last_contact": "", "last_app": "", "pending_action": None}
            )
            sess["pending_action"] = pending
            self._save_locked()

    def pop_pending_action(self, session_id: str) -> Optional[Dict[str, Any]]:
        sid = (session_id or "default").strip()
        with self._lock:
            sess = self._state["sessions"].get(sid)
            if not sess or not isinstance(sess.get("pending_action"), dict):
                return None
            pending = dict(sess["pending_action"])
            sess["pending_action"] = None
            self._save_locked()
            return pending

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._state.setdefault("settings", {"safety_gate": True}).get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._state.setdefault("settings", {"safety_gate": True})[key] = value
            self._save_locked()

    def update_session(
        self,
        session_id: str,
        user_text: str,
        assistant_reply: str,
        last_contact: str = "",
        last_app: str = "",
    ) -> None:
        sid = (session_id or "default").strip()
        with self._lock:
            sess = self._state["sessions"].setdefault(sid, {"history": [], "last_contact": "", "last_app": ""})
            hist = sess["history"]
            if user_text:
                hist.append({"role": "user", "text": user_text[:280]})
            if assistant_reply:
                hist.append({"role": "assistant", "text": assistant_reply[:280]})
            sess["history"] = hist[-10:]
            if last_contact:
                sess["last_contact"] = last_contact
            if last_app:
                sess["last_app"] = last_app
            # Keep at most 10 active sessions
            if len(self._state["sessions"]) > 10:
                oldest = next(iter(self._state["sessions"]))
                if oldest != sid:
                    self._state["sessions"].pop(oldest, None)
            self._save_locked()

    # --- Self-Speeding Pattern Compiler (learns user's own phrasing -> < 3ms local routing!) ---
    def learn_pattern(self, user_text: str, tool_name: str) -> Dict[str, Any]:
        """Learn user's natural leading trigger word (e.g. 'передай', 'скинь', 'черкани') -> tool."""
        words = _norm(user_text).split()
        if not words or tool_name not in ("send_whatsapp", "read_whatsapp", "play_youtube", "save_thought"):
            return {"compiled": False, "count": 0}
        prefix = words[0]
        if len(prefix) < 4 or prefix in _PATTERN_STOPWORDS:
            return {"compiled": False, "count": 0}

        with self._lock:
            patterns = self._state["patterns"]
            entry = next((p for p in patterns if p.get("prefix") == prefix and p.get("tool") == tool_name), None)
            if entry is None:
                entry = {"prefix": prefix, "tool": tool_name, "count": 1, "compiled": False}
                patterns.append(entry)
            else:
                entry["count"] = int(entry.get("count", 0)) + 1
            newly_compiled = False
            if entry["count"] >= 2 and not entry.get("compiled"):
                entry["compiled"] = True
                newly_compiled = True
            self._state["patterns"] = sorted(patterns, key=lambda p: p.get("count", 0), reverse=True)[:40]
            self._save_locked()
            return {"compiled": entry["compiled"], "newly_compiled": newly_compiled, "prefix": prefix, "count": entry["count"]}

    def match_compiled_pattern(self, user_text: str) -> Optional[Dict[str, Any]]:
        """Check if the user's phrase matches a self-learned compiled fast pattern (< 1ms)."""
        raw = (user_text or "").strip()
        words = _norm(raw).split()
        if len(words) < 2:
            return None
        prefix = words[0]
        if prefix in _PATTERN_STOPWORDS:
            return None
        with self._lock:
            entry = next((p for p in self._state["patterns"] if p.get("compiled") and p.get("prefix") == prefix), None)
        if not entry:
            return None

        tool = entry["tool"]
        rest = raw[len(raw.split()[0]):].strip(" ,.:;—-")
        if tool == "send_whatsapp" and rest:
            # Parse "<target> <message>" stripping optional trailing "в whatsapp"
            cleaned = re.sub(r"[,\s]+(?:в\s+)?(?:ватсап\w*|whatsapp)\s*$", "", rest, flags=re.IGNORECASE).strip()
            m = re.match(r"^(?:(?:в\s+)?(?:ватсап\w*|whatsapp)[,\s]+)?([а-яёa-z0-9_@-]{2,24})[,:\s]+(.+)$", cleaned, flags=re.IGNORECASE)
            if m:
                body = re.sub(r"^(?:чтобы\s+|что\s+)", "", m.group(2).strip(), flags=re.IGNORECASE).strip() or m.group(2).strip()
                return {"tool": "send_whatsapp", "targets": [m.group(1)], "message": body, "pattern": prefix}
        elif tool == "play_youtube" and rest and not _OTHER_APP_RE.search(rest):
            return {"tool": "play_youtube", "query": rest, "pattern": prefix}
        elif tool == "save_thought" and rest:
            return {"tool": "save_thought", "text": rest, "pattern": prefix}
        return None

    # --- Semantic Q&A Cache (< 2ms for repeated stable questions) ---
    def get_cached_answer(self, query: str, max_age_sec: float = 86400.0) -> Optional[str]:
        key = _norm(query)
        if not key or _VOLATILE_QUERY_RE.search(key):
            return None
        with self._lock:
            entry = self._state["qa_cache"].get(key)
            if not entry:
                return None
            if (time.time() - float(entry.get("ts", 0))) > max_age_sec:
                return None
            entry["hits"] = int(entry.get("hits", 0)) + 1
            self._state["stats"]["cache_hits"] = int(self._state["stats"].get("cache_hits", 0)) + 1
            return str(entry.get("reply") or "")

    def cache_answer(self, query: str, reply: str) -> None:
        key = _norm(query)
        if not key or not reply or _VOLATILE_QUERY_RE.search(key):
            return
        with self._lock:
            cache = self._state["qa_cache"]
            cache[key] = {"reply": reply, "ts": time.time(), "hits": 0}
            if len(cache) > 120:
                oldest_key = min(cache, key=lambda k: cache[k].get("ts", 0))
                cache.pop(oldest_key, None)
            self._save_locked()

    # --- Speed & Autopilot Telemetry ---
    def record_telemetry(self, engine: str, latency_ms: float) -> None:
        with self._lock:
            st = self._state["stats"]
            st["total_requests"] = int(st.get("total_requests", 0)) + 1
            if engine in ("local", "autopilot", "cache", "pattern"):
                st["fast_requests"] = int(st.get("fast_requests", 0)) + 1
                if engine == "pattern":
                    st["pattern_hits"] = int(st.get("pattern_hits", 0)) + 1
            else:
                st["ai_requests"] = int(st.get("ai_requests", 0)) + 1
            st["total_latency_ms"] = round(float(st.get("total_latency_ms", 0.0)) + float(latency_ms), 2)
            recent = list(st.get("recent_latencies") or [])
            recent.append(round(float(latency_ms), 2))
            st["recent_latencies"] = recent[-40:]
            self._save_locked()

    def get_stats_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            st = dict(self._state["stats"])
            total = max(1, int(st.get("total_requests", 0)))
            fast = int(st.get("fast_requests", 0))
            recent = list(st.get("recent_latencies") or [])
            avg_recent = round(sum(recent) / len(recent), 1) if recent else 0.0
            compiled_patterns = [p for p in self._state["patterns"] if p.get("compiled")]
            return {
                "total_requests": int(st.get("total_requests", 0)),
                "fast_requests": fast,
                "ai_requests": int(st.get("ai_requests", 0)),
                "fast_percent": round((fast / total) * 100, 1) if st.get("total_requests") else 0.0,
                "avg_latency_ms": avg_recent,
                "cache_hits": int(st.get("cache_hits", 0)),
                "pattern_hits": int(st.get("pattern_hits", 0)),
                "compiled_patterns": compiled_patterns,
                "facts_count": len(self._state["facts"]),
                "thoughts_count": len(self._state["thoughts"]),
                "safety_gate": bool(self._state.get("settings", {}).get("safety_gate", True)),
                "gist_backup_enabled": bool(os.environ.get("SKYJET_GIST_ID") and os.environ.get("SKYJET_GIST_TOKEN")),
            }

    def export_state(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state, ensure_ascii=False))
