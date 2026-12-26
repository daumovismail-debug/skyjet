"""SkyJet v5.0 Mac Agent (Skydive-style desktop operator controlled by voice from iPhone).

Pure Python stdlib + native macOS tools (screencapture, sips, osascript, open, CoreGraphics ctypes).
Connects outbound over HTTPS to https://skyjet-voice.onrender.com (no open ports or tunnels needed).
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SERVER_URL = (os.environ.get("SKYJET_SERVER_URL") or "https://skyjet-voice.onrender.com").rstrip("/")
MAC_TOKEN = (os.environ.get("SKYJET_MAC_TOKEN") or "").strip()
MAX_AGENT_STEPS = 5


def _headers() -> Dict[str, str]:
    h = {"Content-Type": "application/json", "User-Agent": "SkyJetMacAgent/5.0"}
    if MAC_TOKEN:
        h["X-SkyJet-Mac-Token"] = MAC_TOKEN
    return h


def _post_json(path: str, payload: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    req = urllib.request.Request(
        SERVER_URL + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(path: str, timeout: int = 20) -> Dict[str, Any]:
    req = urllib.request.Request(SERVER_URL + path, headers=_headers(), method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _run_osascript(script: str, timeout: int = 5) -> str:
    try:
        cp = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return (cp.stdout or "").strip()
    except Exception:
        return ""


def get_active_window_info() -> Dict[str, str]:
    app = _run_osascript(
        'tell application "System Events" to get name of first application process whose frontmost is true'
    )
    win = _run_osascript(
        'tell application "System Events" to tell (first application process whose frontmost is true) '
        'to get name of front window'
    )
    chrome_url = _run_osascript(
        'if application "Google Chrome" is running then tell application "Google Chrome" '
        'to get URL of active tab of front window'
    )
    return {
        "host": socket.gethostname(),
        "active_app": app,
        "window_title": win,
        "chrome_url": chrome_url,
    }


def read_chrome_page_text(max_chars: int = 1600) -> str:
    """Read visible text + URL + title from the active Google Chrome tab (if Chrome is running)."""
    script = (
        'if application "Google Chrome" is running then\n'
        '  tell application "Google Chrome"\n'
        '    set u to URL of active tab of front window\n'
        '    set t to title of active tab of front window\n'
        '    set bodyTxt to execute active tab of front window javascript "document.body ? document.body.innerText.slice(0, 1400) : \'\'"\n'
        '    return t & " | " & u & "\n" & bodyTxt\n'
        '  end tell\n'
        'end if'
    )
    return _run_osascript(script, timeout=6)[:max_chars]


def capture_screen_jpeg_b64(max_width: int = 1280) -> Tuple[str, Tuple[int, int]]:
    """Capture the main macOS screen, resize with sips to JPEG, and return (base64, (w, h))."""
    with tempfile.TemporaryDirectory() as td:
        png_path = Path(td) / "screen.png"
        jpg_path = Path(td) / "screen.jpg"
        cp = subprocess.run(["screencapture", "-x", str(png_path)], capture_output=True, timeout=6)
        if cp.returncode != 0 or not png_path.is_file():
            return "", (1440, 900)

        # Read logical screen dimensions for accurate % -> coordinate mapping
        dim_out = _run_osascript('tell application "Finder" to get bounds of window of desktop')
        sw, sh = 1440, 900
        parts = [p.strip() for p in dim_out.split(",")]
        if len(parts) == 4:
            try:
                sw, sh = max(320, int(parts[2])), max(240, int(parts[3]))
            except Exception:
                pass

        subprocess.run(
            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "65", "-Z", str(max_width), str(png_path), "--out", str(jpg_path)],
            capture_output=True,
            timeout=6,
            check=False,
        )
        src = jpg_path if jpg_path.is_file() else png_path
        b64 = base64.b64encode(src.read_bytes()).decode("ascii")
        return b64, (sw, sh)


def _cg_click(x: float, y: float, double: bool = False) -> bool:
    """Click at logical screen point (x, y) via macOS CoreGraphics (no external packages)."""
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")

        class CGPoint(ctypes.Structure):
            _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

        cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CFRelease.argtypes = [ctypes.c_void_p]

        pt = CGPoint(float(x), float(y))
        # kCGEventLeftMouseDown = 1, kCGEventLeftMouseUp = 2, kCGHIDEventTap = 0
        clicks = 2 if double else 1
        for _ in range(clicks):
            ev_down = cg.CGEventCreateMouseEvent(None, 1, pt, 0)
            ev_up = cg.CGEventCreateMouseEvent(None, 2, pt, 0)
            cg.CGEventPost(0, ev_down)
            cg.CGEventPost(0, ev_up)
            cg.CFRelease(ev_down)
            cg.CFRelease(ev_up)
            time.sleep(0.05)
        return True
    except Exception:
        return False


def _type_text_via_clipboard(text: str) -> None:
    """Reliably type Russian/English text on macOS using pbcopy + Cmd+V."""
    subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=4, check=False)
    _run_osascript('tell application "System Events" to keystroke "v" using {command down}')


def _press_hotkey(keys: List[str]) -> None:
    if not keys:
        return
    mods = []
    main_key = keys[-1].lower()
    for k in keys[:-1]:
        kl = k.lower()
        if kl in ("cmd", "command"):
            mods.append("command down")
        elif kl in ("shift",):
            mods.append("shift down")
        elif kl in ("alt", "option"):
            mods.append("option down")
        elif kl in ("ctrl", "control"):
            mods.append("control down")
    mod_clause = f" using {{{', '.join(mods)}}}" if mods else ""
    if main_key in ("enter", "return"):
        _run_osascript(f'tell application "System Events" to key code 36{mod_clause}')
    elif main_key in ("esc", "escape"):
        _run_osascript(f'tell application "System Events" to key code 53{mod_clause}')
    elif len(main_key) == 1:
        _run_osascript(f'tell application "System Events" to keystroke "{main_key}"{mod_clause}')


def execute_mac_task(task: str) -> Dict[str, Any]:
    """Run a Skydive-style visual agent loop (up to MAX_AGENT_STEPS) on this Mac."""
    history: List[str] = []
    chrome_ctx = read_chrome_page_text()

    for idx in range(MAX_AGENT_STEPS):
        win_info = get_active_window_info()
        screen_b64, (sw, sh) = capture_screen_jpeg_b64()
        win_str = f"{win_info['active_app']} — {win_info['window_title']} ({win_info['chrome_url']})"

        plan = _post_json(
            "/api/mac/plan_step",
            {
                "task": task,
                "screenshot": screen_b64,
                "window_info": win_str,
                "chrome_context": chrome_ctx,
                "step_history": history,
            },
            timeout=20,
        )
        step = str(plan.get("step") or "done").lower()
        reply = str(plan.get("reply") or "Готово.").strip()

        if plan.get("needs_confirmation") or step == "done":
            return {"ok": True, "reply": reply}

        if step == "open_url":
            url = str(plan.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                subprocess.run(["open", "-a", "Google Chrome", url], check=False)
                history.append(f"open_url({url})")
                time.sleep(2.0)
                chrome_ctx = read_chrome_page_text()
            else:
                history.append("open_url(skipped)")

        elif step == "open_app":
            app = str(plan.get("app") or "").strip()
            if app:
                subprocess.run(["open", "-a", app], check=False)
                history.append(f"open_app({app})")
                time.sleep(1.2)

        elif step == "chrome_read":
            chrome_ctx = read_chrome_page_text()
            history.append(f"chrome_read({len(chrome_ctx)} chars)")

        elif step in ("click", "double_click"):
            px = max(0.0, min(100.0, float(plan.get("x") or 50.0)))
            py = max(0.0, min(100.0, float(plan.get("y") or 50.0)))
            abs_x = sw * (px / 100.0)
            abs_y = sh * (py / 100.0)
            _cg_click(abs_x, abs_y, double=(step == "double_click"))
            history.append(f"{step}({px:.0f}%,{py:.0f}%)")
            time.sleep(0.8)

        elif step == "type":
            txt = str(plan.get("text") or "")
            if txt:
                _type_text_via_clipboard(txt)
                history.append(f"type({txt[:24]})")
                time.sleep(0.5)

        elif step == "hotkey":
            keys = plan.get("keys") if isinstance(plan.get("keys"), list) else []
            _press_hotkey([str(k) for k in keys])
            history.append(f"hotkey({keys})")
            time.sleep(0.6)

        else:
            return {"ok": True, "reply": reply}

    return {"ok": True, "reply": "Выполнил шаги на Mac. Проверь экран или уточни следующую команду."}


def run_forever() -> None:
    print(f"SkyJet v5.0 Mac Agent connecting to {SERVER_URL} ...", flush=True)
    last_hb = 0.0
    while True:
        try:
            now = time.time()
            if (now - last_hb) >= 15.0:
                info = get_active_window_info()
                _post_json("/api/mac/heartbeat", info, timeout=10)
                last_hb = now

            polled = _get_json("/api/mac/poll?wait=12", timeout=18)
            task_obj = polled.get("task")
            if isinstance(task_obj, dict) and task_obj.get("task_id"):
                tid = str(task_obj["task_id"])
                task_text = str(task_obj.get("task") or "")
                print(f"[MacAgent] Task {tid}: {task_text}", flush=True)
                try:
                    res = execute_mac_task(task_text)
                except Exception as exc:
                    res = {"ok": False, "reply": f"Ошибка на Mac: {exc}"}
                _post_json(
                    "/api/mac/result",
                    {"task_id": tid, "ok": res.get("ok", True), "reply": res.get("reply", "Готово.")},
                    timeout=10,
                )
                print(f"[MacAgent] Done {tid}: {res.get('reply')}", flush=True)
        except KeyboardInterrupt:
            print("SkyJet Mac Agent stopped.", flush=True)
            break
        except Exception as exc:
            print(f"[MacAgent] Reconnecting after error: {exc}", flush=True)
            time.sleep(3.0)


if __name__ == "__main__":
    run_forever()
