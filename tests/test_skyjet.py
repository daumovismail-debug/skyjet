"""Unit and live HTTP integration tests for SkyJet."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from gemini_client import ask_gemini, parse_gemini_json
from router import check_voice_guard, route_local_command
from server import create_server
from whatsapp_client import find_whatsapp_chat_id


class TestLocalRouter(unittest.TestCase):
    def test_open_telegram_instant(self) -> None:
        res = route_local_command("Открой Telegram")
        self.assertIsNotNone(res)
        self.assertEqual(res["engine"], "local")
        self.assertEqual(res["actions"][0]["url"], "tg://")
        self.assertLess(res["latency_ms"], 50)

    def test_youtube_search(self) -> None:
        res = route_local_command("Найди на ютубе музыку для фокуса")
        self.assertIsNotNone(res)
        self.assertEqual(res["intent"], "youtube_search")
        self.assertIn("youtube.com/results", res["actions"][0]["url"])

    def test_timer_minutes(self) -> None:
        res = route_local_command("Поставь таймер на 5 минут")
        self.assertIsNotNone(res)
        self.assertEqual(res["actions"][0]["type"], "start_timer")
        self.assertEqual(res["actions"][0]["seconds"], 300)

    def test_quick_note_preserves_text(self) -> None:
        res = route_local_command("Запиши Купить кофе завтра")
        self.assertIsNotNone(res)
        self.assertEqual(res["actions"][0]["type"], "save_note")
        self.assertEqual(res["actions"][0]["text"], "Купить кофе завтра")

    def test_whatsapp_requires_confirmation(self) -> None:
        res = route_local_command("Напиши в ватсап +79991234567 Привет")
        self.assertIsNotNone(res)
        self.assertTrue(res["needs_confirmation"])
        self.assertIn("wa.me/79991234567", res["actions"][0]["url"])

    def test_math_and_shortcut(self) -> None:
        math_res = route_local_command("Сколько будет 12 умножить на 7")
        self.assertIsNotNone(math_res)
        self.assertIn("84", math_res["reply"])

        flash_res = route_local_command("Включи фонарик")
        self.assertIsNotNone(flash_res)
        self.assertIn("shortcuts://run-shortcut", flash_res["actions"][0]["url"])

    def test_custom_macro_priority(self) -> None:
        macros = [
            {
                "name": "Спорт",
                "trigger": "режим спорта",
                "actions": [{"type": "open_url", "url": "spotify://", "label": "Spotify"}],
            }
        ]
        res = route_local_command("Включи режим спорта", macros=macros)
        self.assertIsNotNone(res)
        self.assertEqual(res["intent"], "macro")
        self.assertEqual(res["actions"][0]["url"], "spotify://")

    def test_complex_prompt_falls_through_to_gemini(self) -> None:
        res = route_local_command("Составь план тренировки на неделю")
        self.assertIsNone(res)

    def test_voice_guard_wake_and_codeword_flow(self) -> None:
        # Locked ignores normal commands
        r1 = check_voice_guard("Открой Telegram", guard_state="locked", codeword="комета")
        self.assertEqual(r1["guard_state"], "locked")
        self.assertEqual(r1["intent"], "locked")

        # Wake phrase asks for codeword
        r2 = check_voice_guard("Старт SkyJet", guard_state="locked", codeword="комета")
        self.assertEqual(r2["guard_state"], "awaiting_codeword")
        self.assertIn("кодовое слово", r2["reply"].lower())

        # Wrong codeword denies access and keeps awaiting_codeword for retry
        r3 = check_voice_guard("пароль", guard_state="awaiting_codeword", codeword="комета")
        self.assertEqual(r3["guard_state"], "awaiting_codeword")
        self.assertEqual(r3["intent"], "unlock_denied")

        # Misheard Russian STT wake phrases & codeword variations work
        for wake in ("старт скажет", "старс скайджет", "Старт SkyJet", "скайджет"):
            rw = check_voice_guard(wake, guard_state="locked", codeword="комета")
            self.assertEqual(rw["guard_state"], "awaiting_codeword", f"Failed wake: {wake}")

        for cw in ("Комета", "кометой", "камета", "ко мне это"):
            rc = check_voice_guard(cw, guard_state="awaiting_codeword", codeword="комета")
            self.assertEqual(rc["guard_state"], "unlocked", f"Failed codeword: {cw}")

        # Browser open command
        br = route_local_command("Открой в браузере новости")
        self.assertIsNotNone(br)
        self.assertIn("google.com/search", br["actions"][0]["url"])

        # Correct codeword unlocks
        r4 = check_voice_guard("Комета", guard_state="awaiting_codeword", codeword="комета")
        self.assertEqual(r4["guard_state"], "unlocked")
        self.assertEqual(r4["intent"], "unlock_success")

        # Lock phrase locks again
        r5 = check_voice_guard("Заблокируй", guard_state="unlocked", codeword="комета")
        self.assertEqual(r5["guard_state"], "locked")
        self.assertEqual(r5["intent"], "lock")

    def test_wake_with_queued_command_and_contact_messaging(self) -> None:
        r = check_voice_guard("Старт SkyJet зайди в WhatsApp", guard_state="locked", codeword="комета")
        self.assertEqual(r["guard_state"], "awaiting_codeword")
        self.assertEqual(r.get("pending_command"), "зайди в WhatsApp")

        open_wa = route_local_command("зайди в WhatsApp")
        self.assertIsNotNone(open_wa)
        self.assertEqual(open_wa["actions"][0]["url"], "whatsapp://")

        contacts = [{"name": "Мама", "phone": "+79991112233", "telegram": "mama_tg"}]
        wa_msg = route_local_command("Напиши маме я уже еду и отправь", contacts=contacts)
        self.assertIsNotNone(wa_msg)
        self.assertFalse(wa_msg["needs_confirmation"])
        self.assertIn("wa.me/79991112233", wa_msg["actions"][0]["url"])

        # Compound phrases WITH commas/colons from Gemini STT MUST work!
        for phrase in (
            "Открой WhatsApp напиши маме Привет",
            "Открой WhatsApp, и напиши маме Привет",
            "Открой WhatsApp, напиши маме: Привет",
        ):
            wa_comp = route_local_command(phrase, contacts=contacts)
            self.assertIsNotNone(wa_comp, f"Failed phrase: {phrase}")
            self.assertEqual(wa_comp["intent"], "whatsapp_contact_message")
            self.assertIn("wa.me/79991112233", wa_comp["actions"][0]["url"])

        # Even without saved contact, compound phrase keeps the message text
        wa_no_c = route_local_command("Открой WhatsApp напиши маме Привет", contacts=[])
        self.assertIsNotNone(wa_no_c)
        self.assertIn("whatsapp://send?text=", wa_no_c["actions"][0]["url"])

        tg_msg = route_local_command("Открой Telegram напиши маме скоро буду", contacts=contacts)
        self.assertIsNotNone(tg_msg)
        self.assertIn("t.me/mama_tg", tg_msg["actions"][0]["url"])

        # Knowledge & "загугли..." questions must fall through to Gemini + live web reading!
        for q in ("Загугли что означает квантовая запутанность", "Открой загугли что означает слово комета"):
            self.assertIsNone(route_local_command(q), f"Should go to Gemini: {q}")

        # Multi-recipient parsing ("маме и папе") + WhatsApp contact matching across Russian/translit/KZ aliases
        multi = route_local_command("Напиши маме и папе в WhatsApp что нужно быть в 5 вечера")
        self.assertIsNotNone(multi)
        self.assertEqual(multi["targets"], ["маме", "папе"])
        self.assertIn("5 вечера", multi["message"])

        fake_wa = [
            {"id": "77000000001@c.us", "name": "Ерканат", "contactName": "Ерканат"},
            {"id": "77000000002@c.us", "name": "Асель", "contactName": "Улкен Мама"},
            {"id": "77011112233@c.us", "name": "Aida", "contactName": "Мама ❤️"},
            {"id": "77000000003@c.us", "name": "Папа 2 Номер", "contactName": "Папа 2 Номер"},
            {"id": "77024445566@c.us", "name": "Аслан", "contactName": "Папа"},
        ]
        found_m = find_whatsapp_chat_id("маме", wa_contacts=fake_wa)
        found_p = find_whatsapp_chat_id("папе", wa_contacts=fake_wa)
        self.assertEqual(found_m, ("77011112233@c.us", "Мама ❤️"))
        self.assertEqual(found_p, ("77024445566@c.us", "Папа"))
        wa_sc = route_local_command("Открой WhatsApp напиши маме Привет", contacts=contacts, shortcut_send=True)
        self.assertIsNotNone(wa_sc)
        self.assertEqual(wa_sc["actions"][0]["type"], "run_shortcut")
        self.assertIn("SkyJet%20Send", wa_sc["actions"][0]["url"])


class TestGeminiClient(unittest.TestCase):
    def test_parse_gemini_json_fenced(self) -> None:
        parsed = parse_gemini_json('```json\n{"reply": "Ок", "actions": [], "needs_confirmation": false}\n```')
        self.assertEqual(parsed["reply"], "Ок")
        self.assertEqual(parsed["actions"], [])
        self.assertFalse(parsed["needs_confirmation"])

    def test_fallback_without_key(self) -> None:
        old = os.environ.pop("GEMINI_API_KEY", None)
        try:
            res = ask_gemini("Объясни квантовую физику", api_key="")
            self.assertEqual(res["engine"], "fallback")
            self.assertEqual(res["intent"], "needs_api_key")
        finally:
            if old is not None:
                os.environ["GEMINI_API_KEY"] = old


class TestLiveHTTPServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ["SKYJET_QUIET"] = "1"
        cls.tmp = tempfile.TemporaryDirectory()
        cls.macros_path = Path(cls.tmp.name) / "macros.json"
        cls.habits_path = Path(cls.tmp.name) / "habits.json"
        cls.contacts_path = Path(cls.tmp.name) / "contacts.json"
        cls.server = create_server(
            host="127.0.0.1",
            port=0,
            macros_path=cls.macros_path,
            habits_path=cls.habits_path,
            contacts_path=cls.contacts_path,
        )
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _get(self, path: str) -> tuple[int, bytes, str]:
        with urllib.request.urlopen(self.base + path, timeout=5) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_health_and_pwa_assets(self) -> None:
        status, body, _ = self._get("/api/health")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["app"], "SkyJet")

        for asset in ("/", "/styles.css", "/app.js", "/manifest.json", "/sw.js", "/icon.svg"):
            st, content, _ = self._get(asset)
            self.assertEqual(st, 200, f"Failed asset {asset}")
            self.assertGreater(len(content), 20)

    def test_command_local_and_macro_crud(self) -> None:
        status, data = self._post_json("/api/command", {"text": "Открой Telegram", "platform": "ios"})
        self.assertEqual(status, 200)
        self.assertEqual(data["engine"], "local")
        self.assertEqual(data["actions"][0]["url"], "tg://")

        # Create a custom macro and verify it triggers immediately
        st, created = self._post_json(
            "/api/macros",
            {
                "name": "Фокус",
                "trigger": "мой фокус",
                "actions": [{"type": "start_timer", "seconds": 900, "label": "15 мин"}],
            },
        )
        self.assertEqual(st, 201)
        macro_id = created["macro"]["id"]

        st2, trig = self._post_json("/api/command", {"text": "мой фокус", "platform": "ios"})
        self.assertEqual(st2, 200)
        self.assertEqual(trig["intent"], "macro")
        self.assertEqual(trig["actions"][0]["seconds"], 900)

        # Delete custom macro
        del_req = urllib.request.Request(f"{self.base}/api/macros/{macro_id}", method="DELETE")
        with urllib.request.urlopen(del_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)

    def test_live_voice_guard_over_http(self) -> None:
        # 1. Blocked while locked
        st, d1 = self._post_json(
            "/api/command",
            {"text": "Открой Telegram", "guardEnabled": True, "guardState": "locked", "codeword": "кварц"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(d1["guard_state"], "locked")
        self.assertEqual(d1["actions"], [])

        # 2. Wake phrase triggers codeword prompt
        st, d2 = self._post_json(
            "/api/command",
            {"text": "Старт Скайджет", "guardEnabled": True, "guardState": "locked", "codeword": "кварц"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(d2["guard_state"], "awaiting_codeword")

        # 3. Codeword unlocks
        st, d3 = self._post_json(
            "/api/command",
            {"text": "Кварц", "guardEnabled": True, "guardState": "awaiting_codeword", "codeword": "кварц"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(d3["guard_state"], "unlocked")

        # 4. Now normal command executes
        st, d4 = self._post_json(
            "/api/command",
            {"text": "Открой Telegram", "guardEnabled": True, "guardState": "unlocked", "codeword": "кварц"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(d4["actions"][0]["url"], "tg://")

    def test_habits_auto_promote_after_3_repeats(self) -> None:
        for i in range(1, 4):
            st, d = self._post_json("/api/command", {"text": "Открой WhatsApp", "platform": "ios"})
            self.assertEqual(st, 200)
            self.assertEqual(d["habit_count"], i)
            if i < 3:
                self.assertFalse(d["auto_promoted"])
            else:
                self.assertTrue(d["auto_promoted"])

        st_h, body_h, _ = self._get("/api/habits")
        self.assertEqual(st_h, 200)
        habits = json.loads(body_h.decode("utf-8"))["habits"]
        entry = next(h for h in habits if h["norm"] == "открой whatsapp")
        self.assertEqual(entry["count"], 3)
        self.assertTrue(entry["promoted"])

    def test_voice_endpoint_handles_missing_key_cleanly(self) -> None:
        old = os.environ.pop("GEMINI_API_KEY", None)
        try:
            st, d = self._post_json("/api/voice", {"audio": "AAAA", "mimeType": "audio/mp4"})
            self.assertEqual(st, 200)
            self.assertEqual(d["intent"], "stt_error")
        finally:
            if old is not None:
                os.environ["GEMINI_API_KEY"] = old

    def test_ios_shortcut_endpoint_and_guide_page(self) -> None:
        st_page, html, _ = self._get("/ios")
        self.assertEqual(st_page, 200)
        self.assertIn("СкайДжет".encode("utf-8"), html)

        st_sc, sc_bytes, sc_ctype = self._get("/SkyJet.shortcut")
        self.assertEqual(st_sc, 200)
        self.assertGreater(len(sc_bytes), 5000)
        self.assertIn("application/x-apple-shortcuts", sc_ctype)

        head_req = urllib.request.Request(self.base + "/SkyJet.shortcut", method="HEAD")
        with urllib.request.urlopen(head_req, timeout=5) as hresp:
            self.assertEqual(hresp.status, 200)
            self.assertEqual(hresp.headers.get("Content-Type"), "application/x-apple-shortcuts")
            self.assertEqual(hresp.headers.get("X-Content-Type-Options"), "nosniff")

        st1, d1 = self._post_json(
            "/api/shortcut",
            {"text": "Отправь маме в WhatsApp Привет"},
        )
        self.assertEqual(st1, 200)
        self.assertEqual(d1["action"], "send_whatsapp")
        self.assertEqual(d1["target_query"], "Мам")
        self.assertEqual(d1["message"], "Привет")
        self.assertTrue(d1["continue_loop"])

        st2, d2 = self._post_json("/api/shortcut", {"text": "Сделай громкость на 40"})
        self.assertEqual(st2, 200)
        self.assertEqual(d2["action"], "set_volume")
        self.assertEqual(d2["value"], 40)

        st3, d3 = self._post_json("/api/shortcut", {"text": "Включи фонарик"})
        self.assertEqual(st3, 200)
        self.assertEqual(d3["action"], "flashlight")
        self.assertEqual(d3["value"], 1)

        st4, d4 = self._post_json("/api/shortcut", {"text": "Стоп"})
        self.assertEqual(st4, 200)
        self.assertEqual(d4["action"], "stop")
        self.assertFalse(d4["continue_loop"])

        # Telegram lookup without saved contact -> send_telegram (uses iPhone Contacts)
        st5, d5 = self._post_json("/api/shortcut", {"text": "Напиши папе в Telegram Привет"})
        self.assertEqual(st5, 200)
        self.assertEqual(d5["action"], "send_telegram")
        self.assertEqual(d5["target_query"], "Пап")
        self.assertEqual(d5["message_encoded"], "%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82")

        # Voice contact learning -> saves contact on server and reuses automatically!
        st6, d6 = self._post_json("/api/shortcut", {"text": "Запомни папа +79991112233"})
        self.assertEqual(st6, 200)
        self.assertIn("Запомнил контакт Папа", d6["reply"])

        st7, d7 = self._post_json("/api/shortcut", {"text": "Напиши папе в Telegram Привет"})
        self.assertEqual(st7, 200)
        self.assertEqual(d7["action"], "open_url")
        self.assertIn("tg://msg?to=%2B79991112233", d7["url"])

        # Self-learning autopilot in /api/shortcut: 3 repeats promote -> 4th runs on autopilot!
        for n in range(1, 4):
            st_l, dl = self._post_json("/api/shortcut", {"text": "Сделай яркость на 70"})
            self.assertEqual(st_l, 200)
            self.assertEqual(dl["habit_count"], n)
            self.assertEqual(dl["auto_promoted"], n == 3)

        st_ap, dap = self._post_json("/api/shortcut", {"text": "Сделай яркость на 70"})
        self.assertEqual(st_ap, 200)
        self.assertEqual(dap["engine"], "autopilot")
        self.assertTrue(dap["autopilot"])

        st_rep, drep = self._post_json("/api/shortcut", {"text": "Что на автомате"})
        self.assertEqual(st_rep, 200)
        self.assertEqual(drep["action"], "speak")
        self.assertIn("На автомате", drep["reply"])


if __name__ == "__main__":
    unittest.main()
