"""SkyJet autonomous WhatsApp client powered by Green-API (pure Python stdlib)."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


_CONTACTS_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
CACHE_TTL_SECONDS = 120.0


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


# Russian + translit aliases so "маме" finds "Мама", "Mama", "Апа", "Mom", etc.
CONTACT_SYNONYMS: Dict[str, List[str]] = {
    "мам": ["мам", "mama", "mom", "апа", "ана", "мамул", "мамоч"],
    "пап": ["пап", "papa", "dad", "аке", "әке", "отец", "папул"],
    "брат": ["брат", "bro", "ага", "аға"],
    "сестр": ["сестр", "sis", "апай", "тате"],
    "жен": ["жен", "wife", "любим"],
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


def _candidate_stems(query: str) -> List[str]:
    q = _norm_name(query)
    if not q:
        return []
    stems = [q]
    if len(q) >= 4 and q[-1] in ("е", "у", "ю", "и", "а", "я"):
        stems.append(q[:-1])
    for key, syns in CONTACT_SYNONYMS.items():
        if q.startswith(key) or any(q.startswith(s) for s in syns):
            stems.extend(syns)
    return list(dict.fromkeys(s for s in stems if len(s) >= 2))


def find_whatsapp_chat_id(
    target_name: str,
    local_contacts: Optional[List[Dict[str, Any]]] = None,
    wa_contacts: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[str, str]]:
    """Resolve a spoken recipient ('маме', 'папе', '+7701...') to (chatId, display_name)."""
    # 1. Direct phone number spoken
    digits = _normalize_digits(target_name)
    if len(digits) >= 10:
        return f"{digits}@c.us", f"+{digits}"

    stems = _candidate_stems(target_name)
    if not stems:
        return None

    # 2. Check saved SkyJet contacts first (highest priority, user explicitly saved them)
    for c in local_contacts or []:
        cname = _norm_name(str(c.get("name") or ""))
        phone = _normalize_digits(str(c.get("phone") or ""))
        if phone and cname and any(s in cname or cname.startswith(s) for s in stems):
            return f"{phone}@c.us", str(c.get("name") or target_name)

    # 3. Search real WhatsApp contacts fetched from linked Green-API instance
    contacts = wa_contacts if wa_contacts is not None else fetch_whatsapp_contacts()
    for c in contacts:
        cid = str(c.get("id") or "")
        if not cid.endswith("@c.us"):
            continue
        display = str(c.get("name") or c.get("contactName") or "").strip()
        norm_disp = _norm_name(display)
        if norm_disp and any(s in norm_disp for s in stems):
            return cid, display or target_name
    return None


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
