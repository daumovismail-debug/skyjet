"""SkyJet autonomous WhatsApp client powered by Green-API (pure Python stdlib)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


_CONTACTS_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
CACHE_TTL_SECONDS = 180.0
_WARMER_STARTED = False


def start_contacts_warmer() -> None:
    """Keep the WhatsApp contacts cache warm in background so sends have 0ms lookup overhead."""
    global _WARMER_STARTED
    if _WARMER_STARTED or not is_green_api_configured():
        return
    _WARMER_STARTED = True

    def _loop() -> None:
        while True:
            try:
                fetch_whatsapp_contacts(force=True, timeout=10)
            except Exception:
                pass
            time.sleep(160)

    threading.Thread(target=_loop, daemon=True).start()


def get_cached_contacts_count() -> int:
    return len(_CONTACTS_CACHE["items"])


def _cfg() -> Tuple[str, str, str]:
    api_url = (os.environ.get("GREEN_API_URL") or "https://api.green-api.com").rstrip("/")
    id_instance = (os.environ.get("GREEN_API_ID_INSTANCE") or "").strip()
    token = (os.environ.get("GREEN_API_TOKEN") or "").strip()
    return api_url, id_instance, token


def is_green_api_configured() -> bool:
    _, id_instance, token = _cfg()
    return bool(id_instance and token)


def _normalize_digits(raw: str) -> str:
    digits = re.sub(r"[^\d]", "", raw or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


def _norm_name(text: str) -> str:
    return re.sub(r"[^\w\s]", " ", (text or "").lower(), flags=re.UNICODE).strip()


# Safe word-level aliases (NEVER short substrings that collide with names like "Ерканат")
CONTACT_SYNONYMS: Dict[str, List[str]] = {
    "мам": ["мама", "мамочка", "мамуля", "mama", "mom", "mommy"],
    "пап": ["папа", "папочка", "папуля", "papa", "dad", "daddy", "отец"],
    "брат": ["брат", "братишка", "bro"],
    "сестр": ["сестра", "сестрёнка", "сестренка", "sis"],
    "жен": ["жена", "wife"],
    "муж": ["муж", "husband"],
}


def fetch_whatsapp_contacts(force: bool = False, timeout: int = 8) -> List[Dict[str, Any]]:
    """Fetch user's real WhatsApp contacts from their linked Green-API instance."""
    if not is_green_api_configured():
        return []
    now = time.time()
    if not force and _CONTACTS_CACHE["items"] and (now - _CONTACTS_CACHE["ts"]) < CACHE_TTL_SECONDS:
        return list(_CONTACTS_CACHE["items"])

    api_url, id_instance, token = _cfg()
    url = f"{api_url}/waInstance{id_instance}/getContacts/{token}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list):
            _CONTACTS_CACHE["ts"] = now
            _CONTACTS_CACHE["items"] = data
            return data
    except Exception:
        pass
    return list(_CONTACTS_CACHE["items"])


def _candidate_tokens(query: str) -> Tuple[List[str], List[str]]:
    """Return (exact_words, prefix_stems) for safe word-level contact matching."""
    q = _norm_name(query)
    if not q:
        return [], []
    exact: List[str] = [q]
    stems: List[str] = [q]
    if len(q) >= 4 and q[-1] in ("е", "у", "ю", "и", "а", "я"):
        stems.append(q[:-1])
        # Common Russian dative -> nominative ("маме" -> "мама", "папе" -> "папа")
        if q.endswith("е"):
            exact.append(q[:-1] + "а")
        elif q.endswith("у"):
            exact.append(q[:-1])
    for key, syns in CONTACT_SYNONYMS.items():
        if q.startswith(key) or q in syns:
            exact.extend(syns)
            stems.append(key)
    return list(dict.fromkeys(exact)), list(dict.fromkeys(s for s in stems if len(s) >= 3))


def _score_label(label: str, exact_words: List[str], stems: List[str], field_bonus: int) -> int:
    words = [w for w in _norm_name(label).split() if w]
    if not words:
        return 0
    # Best: single-word contactName equals target exactly (e.g. "Мама ❤️" -> ["мама"], "Папа" -> ["папа"])
    if len(words) == 1 and words[0] in exact_words:
        return 100 + field_bonus
    # Single-word starts with stem (e.g. "Мамочка")
    if len(words) == 1 and any(words[0].startswith(s) for s in stems):
        return 85 + field_bonus
    # Multi-word starts with exact word (e.g. "Папа 2 Номер")
    if words[0] in exact_words:
        return 70 + field_bonus
    # Multi-word contains exact word (e.g. "Улкен Мама")
    if any(w in exact_words for w in words):
        return 55 + field_bonus
    # Multi-word contains word starting with stem (len >= 4 to avoid false positives)
    if any(len(s) >= 4 and w.startswith(s) for w in words for s in stems):
        return 40 + field_bonus
    return 0


def find_whatsapp_chat_id(
    target_name: str,
    local_contacts: Optional[List[Dict[str, Any]]] = None,
    wa_contacts: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[str, str]]:
    """Resolve a spoken recipient ('маме', 'папе', '+7701...') to best (chatId, display_name)."""
    # 1. Direct phone number spoken
    digits = _normalize_digits(target_name)
    if len(digits) >= 10:
        return f"{digits}@c.us", f"+{digits}"

    exact_words, stems = _candidate_tokens(target_name)
    if not exact_words and not stems:
        return None

    best_score = 0
    best_match: Optional[Tuple[str, str]] = None

    # 2. Check saved SkyJet contacts first (+20 priority bonus)
    for c in local_contacts or []:
        cname = str(c.get("name") or "").strip()
        phone = _normalize_digits(str(c.get("phone") or ""))
        if not phone or not cname:
            continue
        sc = _score_label(cname, exact_words, stems, field_bonus=20)
        if sc > best_score:
            best_score = sc
            best_match = (f"{phone}@c.us", cname)

    # 3. Search real WhatsApp contacts (prioritize phonebook `contactName` over profile `name`!)
    contacts = wa_contacts if wa_contacts is not None else fetch_whatsapp_contacts()
    for c in contacts:
        cid = str(c.get("id") or "")
        if not cid.endswith("@c.us"):
            continue
        contact_name = str(c.get("contactName") or "").strip()
        profile_name = str(c.get("name") or "").strip()
        sc1 = _score_label(contact_name, exact_words, stems, field_bonus=15) if contact_name else 0
        sc2 = _score_label(profile_name, exact_words, stems, field_bonus=0) if profile_name else 0
        sc = max(sc1, sc2)
        if sc > best_score:
            best_score = sc
            best_match = (cid, contact_name or profile_name or target_name)

    return best_match


def send_whatsapp_message(chat_id: str, message: str, timeout: int = 10) -> Dict[str, Any]:
    """Autonomously send a real WhatsApp message via Green-API."""
    start = time.perf_counter()
    if not is_green_api_configured():
        return {"ok": False, "error": "GREEN_API_NOT_CONFIGURED", "latency_ms": 0}

    api_url, id_instance, token = _cfg()
    url = f"{api_url}/waInstance{id_instance}/sendMessage/{token}"
    payload = json.dumps({"chatId": chat_id, "message": message}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return {
            "ok": True,
            "idMessage": body.get("idMessage", ""),
            "chatId": chat_id,
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:200]
        return {
            "ok": False,
            "error": f"HTTP {exc.code}: {detail}",
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        }


def _contact_lookup_map(contacts: Optional[List[Dict[str, Any]]] = None) -> Dict[str, str]:
    items = contacts if contacts is not None else fetch_whatsapp_contacts()
    mapping: Dict[str, str] = {}
    for c in items:
        cid = str(c.get("id") or "")
        label = str(c.get("contactName") or c.get("name") or "").strip()
        if cid and label:
            mapping[cid] = label
    return mapping


def get_chat_history(chat_id: str, count: int = 6, timeout: int = 8) -> List[Dict[str, Any]]:
    """Fetch recent messages from a specific WhatsApp chat via Green-API."""
    if not is_green_api_configured() or not chat_id:
        return []
    api_url, id_instance, token = _cfg()
    url = f"{api_url}/waInstance{id_instance}/getChatHistory/{token}"
    payload = json.dumps({"chatId": chat_id, "count": max(1, min(15, count))}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if not isinstance(items, list):
            return []
        cleaned: List[Dict[str, Any]] = []
        for m in items:
            txt = str(m.get("textMessage") or m.get("extendedTextMessage", {}).get("text") or m.get("caption") or "").strip()
            if not txt:
                continue
            cleaned.append(
                {
                    "type": m.get("type", ""),
                    "text": txt[:240],
                    "timestamp": int(m.get("timestamp") or 0),
                    "sender": str(m.get("senderName") or ""),
                }
            )
        return cleaned
    except Exception:
        return []


def get_recent_incoming(minutes: int = 1440, limit: int = 6, timeout: int = 8) -> List[Dict[str, Any]]:
    """Fetch recent incoming WhatsApp messages across all chats via Green-API."""
    if not is_green_api_configured():
        return []
    api_url, id_instance, token = _cfg()
    url = f"{api_url}/waInstance{id_instance}/lastIncomingMessages/{token}?minutes={minutes}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if not isinstance(items, list):
            return []
        names = _contact_lookup_map()
        out: List[Dict[str, Any]] = []
        for m in items:
            cid = str(m.get("chatId") or "")
            if not cid.endswith("@c.us"):
                continue
            txt = str(m.get("textMessage") or m.get("extendedTextMessage", {}).get("text") or m.get("caption") or "").strip()
            if not txt:
                continue
            sender = names.get(cid) or str(m.get("senderName") or cid.split("@", 1)[0])
            out.append({"sender": sender, "chatId": cid, "text": txt[:220], "timestamp": int(m.get("timestamp") or 0)})
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


def get_whatsapp_status(timeout: int = 6) -> Dict[str, Any]:
    """Check whether linked WhatsApp account is authorized on Green-API."""
    if not is_green_api_configured():
        return {"configured": False, "authorized": False, "state": "not_configured"}
    api_url, id_instance, token = _cfg()
    url = f"{api_url}/waInstance{id_instance}/getStateInstance/{token}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        state = str(body.get("stateInstance") or "unknown")
        return {"configured": True, "authorized": state == "authorized", "state": state}
    except Exception as exc:
        return {"configured": True, "authorized": False, "state": f"error: {exc}"}
