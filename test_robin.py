import io
import json
import os
import ssl
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import robin


class RobinApiTests(unittest.TestCase):
    def test_api_model_uses_only_model_advertised_by_catalog(self):
        with (
            patch.dict(os.environ, {robin.API_MODEL: ""}),
            patch.object(
                robin,
                "api_request",
                return_value={"data": [{"id": "gemini-2.5-flash"}]},
            ) as request,
        ):
            self.assertEqual(robin.api_model(), "gemini-2.5-flash")
        request.assert_called_once_with("models")

    def test_api_model_accepts_an_exact_catalog_id(self):
        with (
            patch.dict(os.environ, {robin.API_MODEL: "gemini-2.5-pro"}),
            patch.object(
                robin,
                "api_request",
                return_value={"data": [{"id": "gemini-2.5-pro"}]},
            ),
        ):
            self.assertEqual(robin.api_model(), "gemini-2.5-pro")

    def test_api_model_rejects_unknown_id_and_lists_available_models(self):
        with (
            patch.dict(os.environ, {robin.API_MODEL: "gemini-flash-3.5"}),
            patch.object(
                robin,
                "api_request",
                return_value={"data": [{"id": "gemini-2.5-flash"}]},
            ),
        ):
            with self.assertRaisesRegex(
                robin.RobinApiError,
                r"gemini-flash-3\.5.*gemini-2\.5-flash",
            ):
                robin.api_model()

    def test_api_model_requires_selection_when_catalog_has_multiple_models(self):
        with (
            patch.dict(os.environ, {robin.API_MODEL: ""}),
            patch.object(
                robin,
                "api_request",
                return_value={"data": [{"id": "gemini-flash"}, {"id": "gemini-pro"}]},
            ),
        ):
            with self.assertRaisesRegex(robin.RobinApiError, "Set ROBIN_API_MODEL"):
                robin.api_model()

    def test_api_request_preserves_model_not_found_error_code(self):
        body = io.BytesIO(b'{"error":{"code":"model_not_found"}}')
        error = robin.urllib.error.HTTPError(
            "http://127.0.0.1:31415/v1/chat/completions",
            404,
            "Not Found",
            {},
            body,
        )
        with (
            patch.dict(os.environ, {robin.API_KEY: "test-key"}),
            patch.object(robin.urllib.request, "urlopen", side_effect=error),
        ):
            with self.assertRaises(robin.RobinApiError) as raised:
                robin.api_request("chat/completions", {})

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(raised.exception.error_code, "model_not_found")
        error.close()

    def test_api_chat_turn_runs_an_allowlisted_tool_and_continues(self):
        messages = [{"role": "user", "content": "find budget"}]
        responses = iter((
            {
                "content": "",
                "tool_calls": [{
                    "id": "call-1",
                    "function": {
                        "name": "find_files",
                        "arguments": json.dumps({"keyword": "budget"}),
                    },
                }],
            },
            {"content": "I found Budget.txt.", "tool_calls": []},
        ))
        find_files = Mock(return_value="Budget.txt")
        with (
            patch.object(robin, "api_model", return_value="gemini-flash"),
            patch.object(robin, "api_chat_completion", side_effect=lambda *_: next(responses)),
            patch.dict(robin.TOOLS, {"find_files": find_files}),
        ):
            reply = robin.run_api_turn(messages)

        self.assertEqual(reply, "I found Budget.txt.")
        find_files.assert_called_once_with(keyword="budget")
        self.assertEqual(messages[-1]["role"], "assistant")
        self.assertEqual(messages[-1]["content"], "I found Budget.txt.")

    def test_api_rejects_non_local_http_before_sending_the_key(self):
        with (
            patch.dict(os.environ, {
                robin.API_KEY: "test-key",
                robin.API_BASE_URL: "http://api.example.test/v1",
            }),
            patch.object(robin.urllib.request, "urlopen") as urlopen,
        ):
            with self.assertRaisesRegex(robin.RobinApiError, "Use HTTPS"):
                robin.api_request("models")
        urlopen.assert_not_called()

    def test_api_request_sends_bearer_auth_to_configured_endpoint(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ok": true}'
        payload = {"model": "gemini-flash"}
        with (
            patch.dict(os.environ, {
                robin.API_KEY: "test-key",
                robin.API_BASE_URL: "http://127.0.0.1:31415/v1",
            }),
            patch.object(robin.urllib.request, "urlopen", return_value=response) as urlopen,
        ):
            result = robin.api_request("chat/completions", payload)

        request = urlopen.call_args.args[0]
        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.full_url, "http://127.0.0.1:31415/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(json.loads(request.data), payload)

    def test_api_https_uses_verified_certifi_ca_bundle(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"ok": true}'
        with (
            patch.dict(os.environ, {
                robin.API_KEY: "test-key",
                robin.API_BASE_URL: "https://integrate.api.nvidia.com/v1",
            }),
            patch.object(robin.urllib.request, "urlopen", return_value=response) as urlopen,
            patch.object(
                robin.ssl,
                "create_default_context",
                wraps=robin.ssl.create_default_context,
            ) as create_context,
        ):
            robin.api_request("models")

        create_context.assert_called_once_with(cafile=robin.certifi.where())
        context = urlopen.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_run_falls_back_to_ollama_when_api_fails_before_tools(self):
        wake_phrases = iter(("Robin", "goodbye"))
        requests = iter(("tell me a joke", ""))
        with (
            patch.dict(os.environ, {robin.API_KEY: "test-key"}),
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "make_recognizer", return_value=Mock()),
            patch.object(robin, "listen_for_wake", side_effect=lambda: next(wake_phrases)),
            patch.object(robin, "listen_for_command", side_effect=lambda **_: next(requests)),
            patch.object(robin, "handle_local_command", return_value=None),
            patch.object(robin, "run_api_turn", side_effect=robin.RobinApiError("offline")),
            patch.object(robin, "run_ollama_turn", return_value="A local answer.") as ollama_turn,
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        ollama_turn.assert_called_once()
        speak.assert_any_call("I can't reach the API right now. I'll answer using Ollama.")
        speak.assert_any_call("A local answer.")


class RobinCommandTests(unittest.TestCase):
    def test_time_command_uses_local_clock(self):
        fixed_time = datetime(2026, 12, 21, 19, 26, tzinfo=timezone.utc)
        self.assertEqual(
            robin.handle_local_command("what time is it?", fixed_time),
            "It's 7:26 PM.",
        )

    def test_open_app_uses_only_the_allowlist(self):
        with patch.object(robin.subprocess, "run") as run:
            self.assertEqual(robin.handle_local_command("open Safari"), "Opened Safari.")
        run.assert_called_once_with(
            ["open", "-a", "Safari"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )

        with patch.object(robin.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "allowlist"):
                robin.open_app("Terminal")
        run.assert_not_called()

    def test_close_app_requires_confirmation_before_quitting(self):
        with (
            patch.object(robin, "speak", return_value=False) as speak,
            patch.object(robin, "listen_for_command", return_value="yes"),
            patch.object(robin.subprocess, "run") as run,
        ):
            result = robin.handle_local_command("close Notes")

        self.assertIn("Handle any macOS prompt", result)
        speak.assert_called_once()
        run.assert_called_once_with(
            ["osascript", "-e", 'tell application "Notes" to quit'],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_close_app_cancellation_does_not_quit(self):
        with (
            patch.object(robin, "speak", return_value=False),
            patch.object(robin, "listen_for_command", return_value="no"),
            patch.object(robin.subprocess, "run") as run,
        ):
            self.assertEqual(robin.close_app("Spotify"), "Close cancelled.")
        run.assert_not_called()

    def test_finder_cannot_be_quit(self):
        with patch.object(robin, "speak") as speak, patch.object(robin.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "cannot be quit"):
                robin.close_app("Finder")
        speak.assert_not_called()
        run.assert_not_called()

    def test_world_clock_resolves_city_with_local_timezone_data(self):
        fixed_time = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(
            robin.handle_local_command("what time is it in London?", fixed_time),
            "It's 12:00 PM in London.",
        )

    def test_ambiguous_us_world_clock_request_asks_for_a_location(self):
        self.assertEqual(
            robin.handle_local_command("what will be time in US right now"),
            robin.WORLD_CLOCK_REGION_PROMPT,
        )

    def test_calendar_commands_use_the_local_device_date(self):
        fixed_date = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        expected_date = "Today is Tuesday, December 22, 2026."
        self.assertEqual(robin.handle_local_command("what date is today", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("what is todays date", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("today's date", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("what is date today", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("whats todays date", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("today date please", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("tell me current date", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("what day is it today", fixed_date), expected_date)
        self.assertEqual(robin.handle_local_command("what day of the week is it", fixed_date), "Today is Tuesday.")
        self.assertEqual(robin.handle_local_command("what year is it", fixed_date), "The year is 2026.")
        self.assertEqual(robin.handle_local_command("what month is it", fixed_date), "It's December.")

    def test_weekday_calculation_handles_spoken_and_numeric_dates(self):
        fixed_date = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        cases = {
            "what would be the day on 30th march": "March 30, 2027 is a Tuesday.",
            "what would be the day on the 30th of March": "March 30, 2027 is a Tuesday.",
            "what day will March 30 be": "March 30, 2027 is a Tuesday.",
            "what weekday is March 30, 2026": "March 30, 2026 is a Monday.",
            "which weekday would March 30th be": "March 30, 2027 is a Tuesday.",
            "what day is 30/03/2027": "March 30, 2027 is a Tuesday.",
            "what weekday is 03/30/2027": "March 30, 2027 is a Tuesday.",
            "what weekday is 2024-02-29": "February 29, 2024 is a Thursday.",
            "what day was March 30": "March 30, 2026 is a Monday.",
            "what day on 22 September": "September 22, 2026 is a Tuesday.",
            "what day will February 29 be": "February 29, 2028 is a Tuesday.",
            "what day was February 29": "February 29, 2024 is a Thursday.",
        }
        for request, expected in cases.items():
            with self.subTest(request=request):
                self.assertEqual(robin.handle_local_command(request, fixed_date), expected)

    def test_weekday_calculation_rejects_invalid_dates(self):
        self.assertEqual(
            robin.handle_local_command("what day is 30 February 2027"),
            "That isn't a valid calendar date. Check the month, day, and year.",
        )
        self.assertEqual(
            robin.handle_local_command("what day is 2027-02-29"),
            "That isn't a valid calendar date. Check the month, day, and year.",
        )

    def test_open_file_searches_documents_by_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Budget.txt"
            path.touch()
            with patch.object(robin, "ROOT", Path(directory).resolve()), patch.object(robin.subprocess, "run") as run:
                self.assertEqual(robin.handle_local_command("open file budget"), "Opened")
            run.assert_called_once_with(["open", str(path.resolve())], check=True)

    def test_open_file_rejects_paths_outside_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(robin, "ROOT", Path(directory).resolve()):
                with self.assertRaises(ValueError):
                    robin.open_file("../outside.txt")

    def test_move_file_uses_command_listener_and_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "draft.txt"
            destination = root / "final.txt"
            source.write_text("draft")
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin, "speak", return_value=False),
                patch.object(robin, "listen_for_command", return_value="yes") as listen,
            ):
                result = robin.move_file("draft.txt", "final.txt")

            self.assertEqual(result, "Moved")
            self.assertFalse(source.exists())
            self.assertTrue(destination.exists())
            listen.assert_called_once_with()

    def test_move_file_cancels_when_stop_interrupts_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "draft.txt"
            destination = root / "final.txt"
            source.write_text("draft")
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin, "speak", return_value=False) as speak,
                patch.object(robin, "listen_for_command", return_value="stop"),
            ):
                result = robin.move_file("draft.txt", "final.txt")

            self.assertEqual(result, "Move cancelled.")
            self.assertTrue(source.exists())
            self.assertFalse(destination.exists())
            speak.assert_has_calls([
                unittest.mock.call("Move draft.txt to final.txt? Say yes or no."),
                unittest.mock.call("Sir.", interruptible=False),
            ])

    def test_file_search_and_fuzzy_open_ignore_symlinks_outside_documents(self):
        with tempfile.TemporaryDirectory() as documents, tempfile.TemporaryDirectory() as private:
            secret = Path(private) / "private-record.txt"
            secret.touch()
            (Path(documents) / "private-record.txt").symlink_to(secret)
            with patch.object(robin, "ROOT", Path(documents).resolve()):
                self.assertEqual(robin.find_files("private-record"), "No files found")
                with patch.object(robin.subprocess, "run") as open_path:
                    result = robin.open_file("private-record")
                open_path.assert_not_called()
                self.assertIn("couldn't find", result)

    def test_find_files_searches_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "Meeting Notes.txt").touch()
            with patch.object(robin, "ROOT", Path(directory).resolve()):
                self.assertEqual(
                    robin.handle_local_command("find files named meeting"),
                    "Meeting Notes.txt",
                )

    def test_find_files_falls_back_to_words_from_a_phrase(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "TRAIL.C").touch()
            with patch.object(robin, "ROOT", Path(directory).resolve()):
                self.assertEqual(robin.find_files("famous trail"), "TRAIL.C")

    def test_generic_file_search_asks_for_a_name(self):
        self.assertEqual(
            robin.handle_local_command("find a file in my device"),
            "What is the file name or part of it? I can search in Documents.",
        )

    def test_follow_up_can_omit_wake_word(self):
        self.assertEqual(robin.without_wake_word("famous trail"), "famous trail")
        self.assertEqual(robin.without_wake_word("Robin, famous trail"), "famous trail")

    def test_wake_word_is_matched_as_a_whole_word(self):
        self.assertIsNone(robin.wake_request("robinson"))
        self.assertEqual(robin.wake_request("Hey Robin, what's the time?"), "what's the time?")
        self.assertEqual(robin.wake_request("Robin"), "")

    def test_wake_listener_uses_local_recognition_only(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone
        audio = object()
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="hey robin ", prob=0.9)]

        def recognize_locally(recorded_audio, keyword_entries=None, show_all=False):
            self.assertIs(recorded_audio, audio)
            microphone.__exit__.assert_called_once()
            if keyword_entries is None:
                return "unrelated speech"
            self.assertEqual(keyword_entries, robin.WAKE_KEYWORDS)
            self.assertTrue(show_all)
            return decoder

        with (
            patch.object(robin, "last_speech_finished_at", 0),
            patch.object(robin.sr, "Microphone", return_value=microphone),
            patch.object(robin.ear, "adjust_for_ambient_noise") as calibrate,
            patch.object(robin.ear, "listen", return_value=audio) as listen,
            patch.object(robin, "audio_rms", return_value=2166),
            patch.object(robin.ear, "recognize_sphinx", side_effect=recognize_locally) as local,
            patch.object(robin.ear, "recognize_google") as cloud,
        ):
            self.assertEqual(robin.listen_for_wake(), "Robin")

        local.assert_has_calls([
            unittest.mock.call(audio),
            unittest.mock.call(audio, keyword_entries=robin.WAKE_KEYWORDS, show_all=True),
        ])
        listen.assert_called_once_with(
            microphone,
            timeout=robin.WAKE_LISTEN_TIMEOUT_SECONDS,
            phrase_time_limit=5,
        )
        calibrate.assert_called_once_with(
            microphone,
            duration=robin.MIC_CALIBRATION_SECONDS,
        )
        cloud.assert_not_called()

    def test_recognizer_uses_moderately_sensitive_audio_thresholds(self):
        recognizer = robin.make_recognizer()
        self.assertEqual(recognizer.energy_threshold, 250)
        self.assertEqual(recognizer.dynamic_energy_ratio, 1.4)
        self.assertTrue(recognizer.dynamic_energy_threshold)

    def test_wake_listener_accepts_confident_keyword(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="hey robin ", prob=0.79)]

        with (
            patch.object(robin, "last_speech_finished_at", 0),
            patch.object(robin.sr, "Microphone", return_value=microphone),
            patch.object(robin.ear, "adjust_for_ambient_noise"),
            patch.object(robin.ear, "listen", return_value=object()),
            patch.object(robin, "audio_rms", return_value=2166),
            patch.object(robin.ear, "recognize_sphinx", side_effect=["unrelated speech", decoder]),
        ):
            self.assertEqual(robin.listen_for_wake(), "Robin")

    def test_wake_listener_rejects_low_confidence_keyword(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="hey robin ", prob=0.77)]

        with (
            patch.object(robin, "last_speech_finished_at", 0),
            patch.object(robin.sr, "Microphone", return_value=microphone),
            patch.object(robin.ear, "adjust_for_ambient_noise"),
            patch.object(robin.ear, "listen", return_value=object()),
            patch.object(robin, "audio_rms", return_value=2166),
            patch.object(robin.ear, "recognize_sphinx", side_effect=["unrelated speech", decoder]),
        ):
            self.assertEqual(robin.listen_for_wake(), "")

    def test_wake_listener_rejects_low_energy_keyword_candidate(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone

        with (
            patch.object(robin, "last_speech_finished_at", 0),
            patch.object(robin.sr, "Microphone", return_value=microphone),
            patch.object(robin.ear, "adjust_for_ambient_noise"),
            patch.object(robin.ear, "listen", return_value=object()),
            patch.object(robin, "audio_rms", return_value=robin.WAKE_MIN_AUDIO_RMS - 1),
            patch.object(robin.ear, "recognize_sphinx") as recognize,
        ):
            self.assertEqual(robin.listen_for_wake(), "")

        recognize.assert_not_called()

    def test_wake_listener_waits_after_robin_finishes_speaking(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = []
        events = []

        with (
            patch.object(robin, "last_speech_finished_at", 99),
            patch.object(robin.time, "monotonic", return_value=100),
            patch.object(robin.time, "sleep", side_effect=lambda delay: events.append(("sleep", delay))),
            patch.object(
                robin.sr,
                "Microphone",
                side_effect=lambda: events.append(("microphone", None)) or microphone,
            ),
            patch.object(robin.ear, "adjust_for_ambient_noise"),
            patch.object(robin.ear, "listen", return_value=object()),
            patch.object(robin, "audio_rms", return_value=2166),
            patch.object(robin.ear, "recognize_sphinx", side_effect=["unrelated speech", decoder]),
        ):
            robin.listen_for_wake()

        self.assertEqual(events, [("sleep", 1.0), ("microphone", None)])

    def test_command_transcription_starts_after_microphone_closes(self):
        microphone = unittest.mock.MagicMock()
        microphone.__enter__.return_value = microphone
        audio = object()

        def recognize_in_cloud(recorded_audio):
            self.assertIs(recorded_audio, audio)
            microphone.__exit__.assert_called_once()
            return "what time is it"

        with (
            patch.object(robin.sr, "Microphone", return_value=microphone),
            patch.object(robin.ear, "adjust_for_ambient_noise") as calibrate,
            patch.object(robin.ear, "listen", return_value=audio) as listen,
            patch.object(robin.ear, "recognize_google", side_effect=recognize_in_cloud) as cloud,
        ):
            self.assertEqual(
                robin.listen_for_command(timeout=robin.FOLLOW_UP_WINDOW_SECONDS),
                "what time is it",
            )

        cloud.assert_called_once_with(audio)
        calibrate.assert_called_once_with(microphone, duration=robin.MIC_CALIBRATION_SECONDS)
        listen.assert_called_once_with(
            microphone,
            timeout=robin.FOLLOW_UP_WINDOW_SECONDS,
            phrase_time_limit=15,
        )

    def test_run_only_requests_cloud_transcription_after_local_wake(self):
        wake_phrases = iter(("private conversation", "Robin", "goodbye"))
        events = []

        def listen_locally():
            events.append("local")
            return next(wake_phrases)

        requests = iter(("what time is it", ""))

        def listen_for_request(*, timeout=8):
            events.append("cloud")
            return next(requests)

        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=listen_locally),
            patch.object(robin, "listen_for_command", side_effect=listen_for_request),
            patch.object(robin, "handle_local_command", return_value="The time is noon."),
            patch.object(robin, "speak", return_value=False),
        ):
            robin.run()

        self.assertEqual(events, ["local", "local", "cloud", "cloud", "local"])

    def test_run_answers_date_request_locally(self):
        wake_phrases = iter(("Robin", "goodbye"))
        request = "what is date today"
        requests = iter((request, ""))
        expected = f"Today is {datetime.now().astimezone().strftime('%A, %B %-d, %Y')}."

        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=lambda: next(wake_phrases)),
            patch.object(robin, "listen_for_command", side_effect=lambda **kwargs: next(requests)),
            patch.object(robin, "handle_local_command", wraps=robin.handle_local_command) as local,
            patch.object(robin.ollama, "chat") as chat,
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        local.assert_called_once_with(request)
        speak.assert_any_call(expected)
        chat.assert_not_called()

    def test_run_accepts_a_follow_up_task_without_another_wake_phrase(self):
        wake_phrases = iter(("Robin", "goodbye"))
        requests = iter(("what time is it", "what is todays date", ""))
        command_timeouts = []

        def listen_for_request(*, timeout=8):
            command_timeouts.append(timeout)
            return next(requests)

        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=lambda: next(wake_phrases)) as wake,
            patch.object(robin, "listen_for_command", side_effect=listen_for_request),
            patch.object(
                robin,
                "handle_local_command",
                side_effect=("It's noon.", "Today is Tuesday."),
            ) as local,
            patch.object(robin.ollama, "chat") as chat,
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        self.assertEqual(wake.call_count, 2)
        self.assertEqual(
            command_timeouts,
            [8, robin.FOLLOW_UP_WINDOW_SECONDS, robin.FOLLOW_UP_WINDOW_SECONDS],
        )
        self.assertEqual(
            [call.args[0] for call in local.call_args_list],
            ["what time is it", "what is todays date"],
        )
        speak.assert_any_call("It's noon.")
        speak.assert_any_call("Today is Tuesday.")
        chat.assert_not_called()

    def test_stop_and_quit_cancel_requests_without_shutting_down(self):
        wake_phrases = iter(("Robin", "Robin", "goodbye"))
        requests = iter(("stop", "quit"))
        events = []

        def listen_locally():
            events.append("local")
            return next(wake_phrases)

        def listen_for_request():
            events.append("cloud")
            return next(requests)

        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=listen_locally),
            patch.object(robin, "listen_for_command", side_effect=listen_for_request),
            patch.object(robin, "handle_local_command") as handle,
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        self.assertEqual(events, ["local", "cloud", "local", "cloud", "local"])
        handle.assert_not_called()
        self.assertEqual(
            speak.call_args_list.count(unittest.mock.call("Sir.", interruptible=False)),
            2,
        )
        speak.assert_called_with("Goodbye.", interruptible=False)

    def test_quit_during_file_follow_up_aborts_search_and_keeps_listening(self):
        wake_phrases = iter(("Robin", "goodbye"))
        requests = iter(("find a file in my device", "quit"))

        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=lambda: next(wake_phrases)),
            patch.object(robin, "listen_for_command", side_effect=lambda: next(requests)),
            patch.object(robin, "handle_local_command", return_value=robin.FILE_SEARCH_PROMPT),
            patch.object(robin, "find_files") as find_files,
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        find_files.assert_not_called()
        speak.assert_called_with("Goodbye.", interruptible=False)

    def test_run_fails_closed_without_local_wake_recognition(self):
        with (
            patch.object(robin.importlib.util, "find_spec", return_value=None),
            self.assertRaisesRegex(RuntimeError, "PocketSphinx"),
        ):
            robin.run()

    def test_speech_interrupt_matches_supported_commands(self):
        for command in (
            "stop", "quit", "abort", "exit", "cancel", "interrupt",
            "please stop talking", "Robin, abort", "Robin, interrupt",
        ):
            with self.subTest(command=command):
                self.assertTrue(robin.is_speech_interrupt(command))
        self.assertFalse(robin.is_speech_interrupt("don't stop"))
        self.assertFalse(robin.is_speech_interrupt("stopwatch"))
        self.assertFalse(robin.is_speech_interrupt("interrupting"))

    def test_shutdown_command_recognizes_goodbye_and_shut_down(self):
        for command in ("goodbye", "good bye", "shut down", "shutdown now", "Robin, goodbye"):
            with self.subTest(command=command):
                self.assertTrue(robin.is_shutdown_command(command))
        self.assertFalse(robin.is_shutdown_command("don't shut down"))
        self.assertFalse(robin.is_shutdown_command("stop"))
        self.assertFalse(robin.is_shutdown_command("quit"))
        self.assertFalse(robin.is_shutdown_command("exit"))

    def test_local_interrupt_keyword_handles_sphinx_mistranscription(self):
        audio = object()
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="stop ", prob=0.95)]
        recognizer = unittest.mock.Mock()
        recognizer.recognize_sphinx.side_effect = ["god", decoder]

        self.assertEqual(robin.detect_local_voice_control(recognizer, audio), "cancel")
        self.assertEqual(
            recognizer.recognize_sphinx.call_args_list,
            [
                unittest.mock.call(audio),
                unittest.mock.call(
                    audio,
                    keyword_entries=robin.INTERRUPTION_KEYWORDS,
                    show_all=True,
                ),
            ],
        )

    def test_local_interrupt_ignores_unscored_transcript_and_low_confidence_keyword(self):
        audio = object()
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="quit ", prob=0.77)]
        recognizer = unittest.mock.Mock()
        recognizer.recognize_sphinx.side_effect = ["quit", decoder]

        self.assertIsNone(robin.detect_local_voice_control(recognizer, audio))
        recognizer.recognize_google.assert_not_called()

    def test_local_interrupt_accepts_transcribed_stop_and_quit_at_moderate_confidence(self):
        for command in ("stop", "quit"):
            with self.subTest(command=command):
                audio = object()
                decoder = unittest.mock.Mock()
                decoder.seg.return_value = [
                    unittest.mock.Mock(word=f"{command} ", prob=0.81)
                ]
                recognizer = unittest.mock.Mock()
                recognizer.recognize_sphinx.side_effect = [command, decoder]

                self.assertEqual(
                    robin.detect_local_voice_control(recognizer, audio),
                    "cancel",
                )
                recognizer.recognize_google.assert_not_called()

    def test_local_interrupt_uses_google_to_confirm_moderate_keyword_candidates(self):
        for command in ("stop", "quit", "cancel", "interrupt"):
            with self.subTest(command=command):
                audio = object()
                decoder = unittest.mock.Mock()
                decoder.seg.return_value = [
                    unittest.mock.Mock(word=f"{command} ", prob=0.81)
                ]
                recognizer = unittest.mock.Mock()
                recognizer.operation_timeout = 20
                recognizer.recognize_sphinx.side_effect = ["unrelated speech", decoder]

                def recognize_google(recorded_audio):
                    self.assertIs(recorded_audio, audio)
                    self.assertEqual(
                        recognizer.operation_timeout,
                        robin.INTERRUPTION_CLOUD_TIMEOUT_SECONDS,
                    )
                    return command

                recognizer.recognize_google.side_effect = recognize_google

                self.assertEqual(
                    robin.detect_local_voice_control(recognizer, audio),
                    "cancel",
                )
                recognizer.recognize_google.assert_called_once_with(audio)
                self.assertEqual(recognizer.operation_timeout, 20)

    def test_local_interrupt_does_not_send_other_control_words_to_google(self):
        audio = object()
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="abort ", prob=0.84)]
        recognizer = unittest.mock.Mock()
        recognizer.recognize_sphinx.side_effect = ["unrelated speech", decoder]

        self.assertIsNone(robin.detect_local_voice_control(recognizer, audio))
        recognizer.recognize_google.assert_not_called()

    def test_local_interrupt_ignores_noncontrol_google_fallback(self):
        audio = object()
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = [unittest.mock.Mock(word="stop ", prob=0.84)]
        recognizer = unittest.mock.Mock()
        recognizer.operation_timeout = None
        recognizer.recognize_sphinx.side_effect = ["unrelated speech", decoder]
        recognizer.recognize_google.return_value = "keep talking"

        self.assertIsNone(robin.detect_local_voice_control(recognizer, audio))
        recognizer.recognize_google.assert_called_once_with(audio)
        self.assertIsNone(recognizer.operation_timeout)

    def test_interrupt_stops_speech_and_says_sir(self):
        class FakeSpeech:
            args = ["say", "-v", "Samantha", "Long answer"]

            def __init__(self):
                self.terminated = False

            def poll(self):
                return -15 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def wait(self):
                return -15

        for command in ("stop", "quit", "abort"):
            with self.subTest(command=command):
                decoder = unittest.mock.Mock()
                decoder.seg.return_value = [unittest.mock.Mock(word=f"{command} ", prob=0.95)]
                recognizer = unittest.mock.Mock()
                recognizer.recognize_sphinx.side_effect = ["unrelated speech", decoder]
                speech = FakeSpeech()
                stop_listening = unittest.mock.Mock()

                def listen_in_background(source, callback, phrase_time_limit):
                    callback(recognizer, object())
                    return stop_listening

                with (
                    patch.object(robin.sys, "platform", "darwin"),
                    patch.object(robin.ear, "listen_in_background", side_effect=listen_in_background),
                    patch.object(robin.subprocess, "Popen", return_value=speech),
                    patch.object(robin.subprocess, "run") as say,
                ):
                    cancelled = robin.speak("Long answer")

                self.assertTrue(cancelled)
                self.assertTrue(speech.terminated)
                self.assertEqual(recognizer.recognize_sphinx.call_count, 2)
                recognizer.recognize_google.assert_not_called()
                stop_listening.assert_called_once_with(wait_for_stop=True)
                say.assert_called_once_with(["say", "-v", "Samantha", "Sir."], check=True)

    def test_goodbye_during_speech_stops_audio_and_exits(self):
        class FakeSpeech:
            args = ["say", "-v", "Samantha", "Long answer"]

            def __init__(self):
                self.terminated = False

            def poll(self):
                return -15 if self.terminated else None

            def terminate(self):
                self.terminated = True

            def wait(self):
                return -15

        recognizer = unittest.mock.Mock()
        recognizer.recognize_sphinx.return_value = "goodbye"
        speech = FakeSpeech()
        stop_listening = unittest.mock.Mock()

        def listen_in_background(source, callback, phrase_time_limit):
            callback(recognizer, object())
            return stop_listening

        robin.shutdown_requested.clear()
        try:
            with (
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.ear, "listen_in_background", side_effect=listen_in_background),
                patch.object(robin.subprocess, "Popen", return_value=speech),
                patch.object(robin.subprocess, "run") as say,
                self.assertRaises(SystemExit),
            ):
                robin.speak("Long answer")
        finally:
            robin.shutdown_requested.clear()

        self.assertTrue(speech.terminated)
        recognizer.recognize_sphinx.assert_called_once_with(unittest.mock.ANY)
        recognizer.recognize_google.assert_not_called()
        stop_listening.assert_called_once_with(wait_for_stop=True)
        say.assert_called_once_with(["say", "-v", "Samantha", "Goodbye."], check=True)

    def test_request_prompt_randomly_uses_the_two_requested_phrases(self):
        with patch.object(
            robin.random,
            "choice",
            side_effect=["What could I do for you?", "What are we working on today?"],
        ) as choice:
            prompts = [robin.request_prompt(), robin.request_prompt()]

        self.assertEqual(prompts, ["What could I do for you?", "What are we working on today?"])
        self.assertEqual(choice.call_count, 2)

    def test_spotify_next_song_uses_next_track_media_key(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin.subprocess, "run") as launch,
            patch.object(robin.pyautogui, "press") as press,
        ):
            reply = robin.handle_local_command("Spotify, skip to next song")

        self.assertEqual(reply, "Skipped to the next Spotify track.")
        launch.assert_called_once_with(
            ["open", "-a", "Spotify"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        press.assert_called_once_with("nexttrack")

    def test_next_track_without_spotify_name_still_controls_spotify(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin.subprocess, "run"),
            patch.object(robin.pyautogui, "press") as press,
        ):
            reply = robin.handle_local_command("play the next track")

        self.assertEqual(reply, "Skipped to the next Spotify track.")
        press.assert_called_once_with("nexttrack")

    def test_named_spotify_song_does_not_get_treated_as_a_file(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin.subprocess, "run") as launch,
            patch.object(robin, "open_file") as open_file,
        ):
            reply = robin.handle_local_command("open Spotify and play Desi Kalakaar")

        self.assertIn("can't select a song by title", reply)
        launch.assert_called_once()
        open_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
