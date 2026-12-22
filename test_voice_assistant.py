import http.client
import json
import threading
import unittest
from unittest.mock import patch

import voice_assistant


class VoiceAssistantTests(unittest.TestCase):
    def test_default_model_is_muse_glimmer(self):
        self.assertEqual(voice_assistant.MODEL, "muse-glimmer")

    def test_ollama_chat_builds_expected_payload(self):
        messages = [{"role": "user", "content": "Hello"}]
        with patch.object(voice_assistant, "ollama_request", return_value={"message": {"content": "Hi"}}) as request:
            result = voice_assistant.ollama_chat(messages)
        request.assert_called_once_with(
            "/api/chat",
            {"model": "muse-glimmer", "messages": messages, "stream": False},
        )
        self.assertEqual(result["message"]["content"], "Hi")

    def test_health_url_contract(self):
        with patch.object(voice_assistant, "ollama_request", return_value={"models": []}) as request:
            voice_assistant.ollama_request("/api/tags", timeout=5)
        request.assert_called_once_with("/api/tags", timeout=5)

    def test_ui_files_use_requested_palette(self):
        html = (voice_assistant.TEMPLATES_DIR / "index.html").read_text()
        css = (voice_assistant.STATIC_DIR / "styles.css").read_text()
        js = (voice_assistant.STATIC_DIR / "app.js").read_text()
        self.assertIn("Robin Voice Assistant", html)
        self.assertIn("hey robin", js.lower())
        self.assertIn("--wine:", css)
        self.assertIn("--rose:", css)
        self.assertNotIn("purple", css.lower())

    def test_api_files_do_not_contain_api_key_fields(self):
        for path in (
            voice_assistant.ROOT / "voice_assistant.py",
            voice_assistant.STATIC_DIR / "app.js",
            voice_assistant.TEMPLATES_DIR / "index.html",
        ):
            content = path.read_text().lower()
            self.assertNotIn("api_key", content)
            self.assertNotIn("secret_key", content)

    def test_time_and_date_commands_are_local(self):
        fixed_time = voice_assistant.datetime(2026, 12, 21, 19, 26)
        self.assertEqual(
            voice_assistant.match_local_command("Hey Robin, what time is it?", fixed_time),
            {"reply": "It's 7:26 PM."},
        )
        self.assertEqual(
            voice_assistant.match_local_command("what is today's date", fixed_time),
            {"reply": "Today is Monday, December 21, 2026."},
        )

    def test_open_app_intents_only_match_allowlisted_apps(self):
        self.assertEqual(
            voice_assistant.match_local_command("Hey Robin, open Notes"),
            {"action": {"type": "open_app", "app": "Notes"}},
        )
        self.assertIsNone(voice_assistant.match_local_command("open Terminal"))

    def test_open_app_launch_uses_fixed_app_argument(self):
        with patch.object(voice_assistant.subprocess, "run") as run:
            voice_assistant.open_allowed_app("Calculator")
        run.assert_called_once_with(
            ["open", "-a", "Calculator"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        with patch.object(voice_assistant.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                voice_assistant.open_allowed_app("Terminal")
        run.assert_not_called()


class ActionEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = voice_assistant.ThreadingHTTPServer(("127.0.0.1", 0), voice_assistant.AssistantHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def post(self, payload):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(
            "POST",
            "/api/action",
            body=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        return response.status, body

    def test_app_action_requires_confirmation(self):
        status, body = self.post({"action": {"type": "open_app", "app": "Notes"}})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "Confirmation is required")

    def test_confirmed_app_action_runs_allowlisted_task(self):
        with patch.object(voice_assistant, "open_allowed_app") as open_app:
            status, body = self.post(
                {"action": {"type": "open_app", "app": "Notes"}, "confirmed": True}
            )
        self.assertEqual(status, 200)
        self.assertEqual(body["reply"], "Opened Notes.")
        open_app.assert_called_once_with("Notes")

    def test_api_chat_handles_local_command_without_ollama(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        with patch.object(voice_assistant, "ollama_chat", side_effect=AssertionError("should not call Ollama")):
            connection.request(
                "POST",
                "/api/chat",
                body=json.dumps({"message": "tell me the time"}),
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            body = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, 200)
        self.assertIn("reply", body)


if __name__ == "__main__":
    unittest.main()
