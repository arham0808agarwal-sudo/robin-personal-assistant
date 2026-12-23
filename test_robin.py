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

    def test_api_uses_file_hints_to_search_then_open_an_exact_result(self):
        messages = [{"role": "user", "content": "Open my biology lab notes"}]
        responses = iter((
            {
                "content": "",
                "tool_calls": [{
                    "id": "call-1",
                    "function": {
                        "name": "find_files",
                        "arguments": json.dumps({"keyword": "biology lab notes"}),
                    },
                }],
            },
            {
                "content": "",
                "tool_calls": [{
                    "id": "call-2",
                    "function": {
                        "name": "open_file",
                        "arguments": json.dumps({"name": "School/Biology/Lab Notes.pdf"}),
                    },
                }],
            },
            {"content": "I opened Lab Notes.pdf.", "tool_calls": []},
        ))
        find_files = Mock(return_value="I found these matching files:\nSchool/Biology/Lab Notes.pdf")
        open_file = Mock(return_value="I opened Lab Notes.pdf.")
        with (
            patch.object(robin, "api_model", return_value="gemini-flash"),
            patch.object(robin, "api_chat_completion", side_effect=lambda *_: next(responses)),
            patch.dict(robin.TOOLS, {"find_files": find_files, "open_file": open_file}),
        ):
            reply = robin.run_api_turn(messages)

        self.assertEqual(reply, "I opened Lab Notes.pdf.")
        find_files.assert_called_once_with(keyword="biology lab notes")
        open_file.assert_called_once_with(name="School/Biology/Lab Notes.pdf")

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
            "It's 7:26 PM on your Mac.",
        )

    def test_open_app_uses_only_the_allowlist(self):
        with patch.object(robin.subprocess, "run") as run:
            self.assertEqual(robin.handle_local_command("open Safari"), "I opened Safari.")
        run.assert_called_once_with(
            ["open", "-a", "Safari"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_open_multiple_apps_in_one_command(self):
        request = "open Claude and Finder at the same time"
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin.subprocess, "run") as run,
        ):
            result = robin.handle_local_command(request)

        self.assertEqual(result, "I opened Claude. I opened Finder.")
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [["open", "-a", "Claude"], ["open", "-a", "Finder"]],
        )
        self.assertFalse(robin.should_use_api_for_file_request(request))

    def test_multiple_app_requests_require_only_allowlisted_names(self):
        self.assertEqual(
            robin.resolve_app_targets("open Claude and Finder at the same time"),
            ("claude", "finder"),
        )
        self.assertIsNone(robin.resolve_app_targets("open Claude and Browser"))

        with patch.object(robin.subprocess, "run") as run:
            self.assertEqual(robin.open_app("GitHub"), "I opened GitHub Desktop.")
        run.assert_called_once_with(
            ["open", "-a", "GitHub Desktop"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )

        with patch.object(robin.subprocess, "run") as run:
            self.assertEqual(robin.open_app("Terminal"), "I opened Terminal.")
        run.assert_called_once_with(
            ["open", "-a", "Terminal"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_close_app_requires_confirmation_before_quitting(self):
        with (
            patch.object(robin, "speak", return_value=False) as speak,
            patch.object(robin, "listen_for_command", return_value="Yes, please!"),
            patch.object(robin.subprocess, "run") as run,
        ):
            result = robin.handle_local_command("close Notes")

        self.assertIn("Save your work if macOS prompts you", result)
        speak.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["osascript", "-e"])
        self.assertIn('application id "com.apple.Notes" is running', command[2])
        self.assertIn('tell application id "com.apple.Notes" to quit', command[2])
        run.assert_called_once_with(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_close_app_reports_when_the_app_is_not_running(self):
        result = robin.subprocess.CompletedProcess(
            args=["osascript"],
            returncode=0,
            stdout="not-running\n",
            stderr="",
        )
        with (
            patch.object(robin, "speak", return_value=False),
            patch.object(robin, "listen_for_command", return_value="Sure."),
            patch.object(robin.subprocess, "run", return_value=result),
        ):
            self.assertEqual(robin.close_app("Safari"), "Safari isn't running.")

    def test_close_app_explains_macos_automation_errors(self):
        error = robin.subprocess.CalledProcessError(
            1,
            ["osascript"],
            stderr="Not authorized to send Apple events.",
        )
        with (
            patch.object(robin, "speak", return_value=False),
            patch.object(robin, "listen_for_command", return_value="yes"),
            patch.object(robin.subprocess, "run", side_effect=error),
        ):
            with self.assertRaisesRegex(ValueError, "Not authorized"):
                robin.close_app("Safari")

    def test_close_app_cancellation_does_not_quit(self):
        with (
            patch.object(robin, "speak", return_value=False),
            patch.object(robin, "listen_for_command", return_value="no"),
            patch.object(robin.subprocess, "run") as run,
        ):
            self.assertEqual(robin.close_app("Spotify"), "I cancelled the quit request.")
        run.assert_not_called()

    def test_finder_cannot_be_quit(self):
        with patch.object(robin, "speak") as speak, patch.object(robin.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "cannot be quit"):
                robin.close_app("Finder")
        speak.assert_not_called()
        run.assert_not_called()

    def test_time_requests_use_the_api_and_local_clock_without_city_mapping(self):
        self.assertTrue(robin.should_use_api_for_time_request("what time is it"))
        self.assertTrue(robin.should_use_api_for_time_request("what time is it in London"))
        self.assertEqual(
            robin.handle_local_command("what time is it in London"),
            "I can provide the time from your Mac's local clock only.",
        )
        self.assertIn("get_local_time", {tool["function"]["name"] for tool in robin.API_TOOLS})

    def test_local_time_tool_uses_the_macs_configured_clock(self):
        fixed_time = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        local_time = fixed_time.astimezone()
        expected = (
            f"Mac local date and time: {local_time.strftime('%A, %B %-d, %Y at %-I:%M:%S %p')} "
            f"{local_time.tzname()} (UTC{local_time.strftime('%z')})."
        )
        with patch.object(robin, "datetime", Mock(now=Mock(return_value=fixed_time))):
            self.assertEqual(robin.get_local_time(), expected)

    def test_terminal_is_open_only(self):
        with (
            patch.object(robin, "speak") as speak,
            patch.object(robin.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "cannot be quit"):
                robin.close_app("Terminal")
        speak.assert_not_called()
        run.assert_not_called()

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
                self.assertEqual(
                    robin.handle_local_command("open file budget"),
                    "I opened Budget.txt.",
                )
            run.assert_called_once_with(
                ["open", str(path.resolve())],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )

    def test_open_file_uses_multiple_context_keywords(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "School" / "Biology" / "Lab Notes.pdf"
            path.parent.mkdir(parents=True)
            path.touch()
            with patch.object(robin, "ROOT", root), patch.object(robin.subprocess, "run") as run:
                self.assertEqual(
                    robin.open_file("biology lab notes"),
                    "I opened Lab Notes.pdf.",
                )
            self.assertEqual(run.call_args.args[0], ["open", str(path)])

    def test_office_files_open_in_wps_office(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "School" / "Biology Notes.docx"
            path.parent.mkdir(parents=True)
            path.touch()
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.subprocess, "run") as run,
            ):
                self.assertEqual(
                    robin.open_file("biology notes"),
                    "I opened Biology Notes.docx in WPS Office.",
                )
            self.assertEqual(
                run.call_args.args[0],
                ["open", "-a", "WPS Office", str(path)],
            )

    def test_open_folder_searches_documents_and_asks_on_ambiguous_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            first = root / "School" / "Biology"
            second = root / "Personal" / "Biology"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.subprocess, "run") as run,
            ):
                result = robin.open_folder("biology")
            self.assertIn("Which one should I open?", result)
            self.assertIn("School/Biology", result)
            self.assertIn("Personal/Biology", result)
            run.assert_not_called()

            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.subprocess, "run") as run,
            ):
                self.assertEqual(
                    robin.open_folder("School/Biology"),
                    "I opened the Biology folder.",
                )
            run.assert_called_once_with(
                ["open", str(first)],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.subprocess, "run") as run,
            ):
                self.assertEqual(
                    robin.handle_local_command("open the School folder"),
                    "I opened the School folder.",
                )
            run.assert_called_once_with(
                ["open", str(root / "School")],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )

    def test_safari_can_open_multiple_safe_urls_in_new_tabs(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_run_safari_script", return_value="") as run_script,
        ):
            result = robin.open_browser_tabs([
                "https://example.com",
                "http://example.org/docs",
            ])

        self.assertEqual(result, "I opened 2 tabs in Safari.")
        script = run_script.call_args.args[0]
        self.assertIn("make new tab", script)
        self.assertIn('URL:"https://example.com"', script)
        self.assertIn('URL:"http://example.org/docs"', script)
        self.assertNotIn("close tab", script)

    def test_safari_rejects_non_http_urls_before_automation(self):
        with patch.object(robin, "_run_safari_script") as run_script:
            with self.assertRaisesRegex(ValueError, "HTTP or HTTPS"):
                robin.open_browser_tabs(["file:///etc/passwd"])
        run_script.assert_not_called()

    def test_safari_focus_keeps_other_tabs_open_and_resolves_unique_title(self):
        tabs = chr(31).join((
            chr(30).join(("1", " ", "Mail", "https://mail.example.com")),
            chr(30).join(("2", "*", "Project dashboard", "https://work.example.com")),
        ))
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_run_safari_script", side_effect=(tabs, "")) as run_script,
        ):
            self.assertEqual(
                robin.focus_browser_tab("Mail"),
                "Focused the Safari tab “Mail”.",
            )
        self.assertIn("set current tab of front window to tab 1", run_script.call_args.args[0])
        self.assertNotIn("close tab", run_script.call_args.args[0])

    def test_safari_can_focus_a_numbered_tab(self):
        tabs = chr(31).join((
            chr(30).join(("1", "*", "Mail", "https://mail.example.com")),
            chr(30).join(("2", " ", "Calendar", "https://calendar.example.com")),
        ))
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_run_safari_script", side_effect=(tabs, "")) as run_script,
        ):
            self.assertEqual(
                robin.focus_browser_tab("tab 2"),
                "Focused the Safari tab “Calendar”.",
            )
        self.assertIn("set current tab of front window to tab 2", run_script.call_args.args[0])

    def test_safari_close_requires_a_unique_named_tab(self):
        tabs = chr(31).join((
            chr(30).join(("1", "*", "Daily News", "https://news-one.example.com")),
            chr(30).join(("2", " ", "Daily News", "https://news-two.example.com")),
        ))
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_run_safari_script", return_value=tabs) as run_script,
        ):
            result = robin.close_browser_tab("Daily News")
        self.assertIn("multiple possible Safari tabs", result)
        self.assertIn("Which one should I close?", result)
        run_script.assert_called_once()

    def test_safari_close_only_closes_the_uniquely_matched_tab(self):
        tabs = chr(31).join((
            chr(30).join(("1", "*", "Mail", "https://mail.example.com")),
            chr(30).join(("2", " ", "Calendar", "https://calendar.example.com")),
        ))
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_run_safari_script", side_effect=(tabs, "")) as run_script,
        ):
            self.assertEqual(
                robin.close_browser_tab("Calendar"),
                "Closed the Safari tab “Calendar”.",
            )
        self.assertIn("close tab 2 of front window", run_script.call_args.args[0])
        self.assertNotIn("close window", run_script.call_args.args[0])

    def test_safari_requests_are_routed_to_api_without_confusing_app_opening(self):
        self.assertTrue(robin.should_use_api_for_request("open github.com in Safari"))
        self.assertTrue(robin.should_use_api_for_request("focus the Gmail tab"))
        self.assertFalse(robin.should_use_api_for_request("open Safari"))
        self.assertFalse(robin.should_use_api_for_request("open GitHub Desktop"))

    def test_successful_task_tool_responses_are_silent_but_errors_are_spoken(self):
        successful = [{
            "role": "tool",
            "name": "open_app",
            "content": "I opened GitHub Desktop.",
        }]
        failed = [{
            "role": "tool",
            "name": "open_app",
            "content": "Error: app is not installed.",
        }]
        self.assertTrue(robin.should_silence_task_response(successful, "Done."))
        self.assertFalse(robin.should_silence_task_response(failed, "I couldn't open it."))
        self.assertFalse(robin.should_silence_task_response(successful, "Which one?"))
        self.assertFalse(robin.should_silence_task_response([], "Done."))
        self.assertTrue(robin.is_successful_local_task_reply("I opened Safari."))
        self.assertFalse(robin.is_successful_local_task_reply("I couldn't find that file."))

    def test_open_file_asks_when_keyword_match_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for folder in ("Biology", "Chemistry"):
                path = root / folder / "Review.docx"
                path.parent.mkdir()
                path.touch()
            with patch.object(robin, "ROOT", root), patch.object(robin.subprocess, "run") as run:
                result = robin.open_file("review")
            self.assertIn("Which one should I open?", result)
            self.assertIn("Biology/Review.docx", result)
            self.assertIn("Chemistry/Review.docx", result)
            run.assert_not_called()

    def test_show_file_in_finder_reveals_the_unique_matching_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "Projects" / "Biology Lab Notes.pdf"
            path.parent.mkdir()
            path.touch()
            with (
                patch.object(robin, "ROOT", root),
                patch.object(robin.sys, "platform", "darwin"),
                patch.object(robin.subprocess, "run") as run,
            ):
                self.assertEqual(
                    robin.handle_local_command("show the file biology lab notes in Finder"),
                    "I showed Biology Lab Notes.pdf in Finder.",
                )
            self.assertEqual(run.call_args.args[0], ["open", "-R", str(path)])

    def test_contextual_file_requests_use_api_but_app_requests_stay_local(self):
        self.assertTrue(robin.should_use_api_for_file_request("open my biology lab notes"))
        self.assertTrue(robin.should_use_api_for_file_request("find the file about waves"))
        self.assertTrue(robin.should_use_api_for_file_request("show lab notes in Finder"))
        self.assertFalse(robin.should_use_api_for_file_request("open Safari"))
        self.assertFalse(robin.should_use_api_for_file_request("close Safari"))
        self.assertIsNone(robin.handle_local_command("quit all apps"))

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
                patch.object(robin, "listen_for_command", return_value="Yes, please!") as listen,
            ):
                result = robin.move_file("draft.txt", "final.txt")

            self.assertEqual(result, "I moved draft.txt to final.txt.")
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

            self.assertEqual(result, "I cancelled the move.")
            self.assertTrue(source.exists())
            self.assertFalse(destination.exists())
            speak.assert_has_calls([
                unittest.mock.call("Would you like me to move draft.txt to final.txt? Say yes or no."),
                unittest.mock.call("Sir.", interruptible=False),
            ])

    def test_file_search_and_fuzzy_open_ignore_symlinks_outside_documents(self):
        with tempfile.TemporaryDirectory() as documents, tempfile.TemporaryDirectory() as private:
            secret = Path(private) / "private-record.txt"
            secret.touch()
            (Path(documents) / "private-record.txt").symlink_to(secret)
            with patch.object(robin, "ROOT", Path(documents).resolve()):
                self.assertIn("couldn't find", robin.find_files("private-record"))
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
                    "I found these matching files:\nMeeting Notes.txt",
                )

    def test_find_files_falls_back_to_words_from_a_phrase(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "TRAIL.C").touch()
            with patch.object(robin, "ROOT", Path(directory).resolve()):
                self.assertEqual(
                    robin.find_files("famous trail"),
                    "I found these matching files:\nTRAIL.C",
                )

    def test_generic_file_search_asks_for_a_name(self):
        self.assertEqual(
            robin.handle_local_command("find a file in my device"),
            "Which file name or keyword should I search for in Documents?",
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

    def test_run_routes_contextual_file_requests_through_the_api(self):
        requests = iter(("open my biology lab notes", ""))
        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=iter(("Robin", "goodbye"))),
            patch.object(robin, "listen_for_command", side_effect=lambda **_: next(requests)),
            patch.object(robin, "api_is_configured", return_value=True),
            patch.object(robin, "handle_local_command", wraps=robin.handle_local_command) as local,
            patch.object(robin, "run_api_turn", return_value="I opened Lab Notes.pdf.") as api_turn,
            patch.object(robin, "sync_api_turn_to_ollama"),
            patch.object(robin, "speak", return_value=False),
        ):
            robin.run()

        local.assert_not_called()
        messages = api_turn.call_args.args[0]
        self.assertIn("find_files using the user's keywords", messages[0]["content"])
        self.assertEqual(messages[-1], {"role": "user", "content": "open my biology lab notes"})

    def test_run_routes_time_requests_through_the_api_with_live_mac_clock(self):
        requests = iter(("what time is it", ""))
        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=iter(("Robin", "goodbye"))),
            patch.object(robin, "listen_for_command", side_effect=lambda **_: next(requests)),
            patch.object(robin, "api_is_configured", return_value=True),
            patch.object(robin, "get_local_time", return_value="Mac local date and time: test."),
            patch.object(robin, "handle_local_command", wraps=robin.handle_local_command) as local,
            patch.object(robin, "run_api_turn", return_value="It is noon.") as api_turn,
            patch.object(robin, "sync_api_turn_to_ollama"),
            patch.object(robin, "speak", return_value=False),
        ):
            robin.run()

        local.assert_not_called()
        messages = api_turn.call_args.args[0]
        self.assertIn("Mac local date and time: test.", messages[0]["content"])
        self.assertEqual(messages[-1], {"role": "user", "content": "what time is it"})

    def test_run_does_not_speak_successful_local_task_confirmations(self):
        requests = iter(("open Safari", ""))
        with (
            patch.object(robin.importlib.util, "find_spec", return_value=object()),
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "listen_for_wake", side_effect=iter(("Robin", "goodbye"))),
            patch.object(robin, "listen_for_command", side_effect=lambda **_: next(requests)),
            patch.object(robin, "api_is_configured", return_value=False),
            patch.object(robin, "open_app", return_value="I opened Safari."),
            patch.object(robin, "speak", return_value=False) as speak,
        ):
            robin.run()

        self.assertNotIn(
            unittest.mock.call("I opened Safari."),
            speak.call_args_list,
        )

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
        self.assertEqual(robin.FOLLOW_UP_WINDOW_SECONDS, 45)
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
        recognizer.recognize_sphinx.return_value = "Robin, goodbye"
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

    def test_spoken_goodbye_echo_does_not_shutdown_without_wake_phrase(self):
        decoder = unittest.mock.Mock()
        decoder.seg.return_value = []
        recognizer = unittest.mock.Mock()
        recognizer.recognize_sphinx.side_effect = ["goodbye", decoder]

        self.assertIsNone(robin.detect_local_voice_control(recognizer, object()))
        self.assertEqual(recognizer.recognize_sphinx.call_count, 2)

    def test_request_prompt_randomly_uses_the_two_requested_phrases(self):
        with patch.object(
            robin.random,
            "choice",
            side_effect=["What could I do for you?", "What are we working on today?"],
        ) as choice:
            prompts = [robin.request_prompt(), robin.request_prompt()]

        self.assertEqual(prompts, ["What could I do for you?", "What are we working on today?"])
        self.assertEqual(choice.call_count, 2)

    def test_spotify_next_song_uses_the_native_playback_command(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_ensure_spotify_background"),
            patch.object(robin.subprocess, "run") as run,
        ):
            reply = robin.handle_local_command("Spotify, skip to next song")

        self.assertEqual(reply, "Skipped to the next Spotify track.")
        run.assert_called_once_with(
            [
                "osascript",
                "-e",
                'tell application id "com.spotify.client" to next track',
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_next_track_without_spotify_name_still_controls_spotify(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_ensure_spotify_background"),
            patch.object(robin.subprocess, "run") as run,
        ):
            reply = robin.handle_local_command("play the next track")

        self.assertEqual(reply, "Skipped to the next Spotify track.")
        self.assertIn("to next track", run.call_args.args[0][2])

    def test_spotify_play_pause_and_previous_commands_are_distinct(self):
        requests = {
            "pause Spotify": ("pause", "Spotify is paused."),
            "resume Spotify": ("play", "Spotify is playing."),
            "play Spotify": ("play", "Spotify is playing."),
            "Spotify, play": ("play", "Spotify is playing."),
            "previous track": ("previous track", "Went back to the previous Spotify track."),
        }
        for request, (script_action, expected) in requests.items():
            with self.subTest(request=request):
                with (
                    patch.object(robin.sys, "platform", "darwin"),
                    patch.object(robin, "_ensure_spotify_background"),
                    patch.object(robin.subprocess, "run") as run,
                ):
                    self.assertEqual(robin.handle_local_command(request), expected)
                    self.assertIn(
                        f"to {script_action}",
                        run.call_args.args[0][2],
                    )

    def test_song_name_requests_use_search_and_play(self):
        self.assertEqual(robin.spotify_song_query("play Desi Kalakaar"), "desi kalakaar")
        self.assertEqual(
            robin.spotify_song_query("open Spotify and play song Desi Kalakaar"),
            "desi kalakaar",
        )
        self.assertIsNone(robin.spotify_song_query("play Spotify"))
        with patch.object(robin, "play_song", return_value="Started playing Desi Kalakaar by Yo Yo Honey Singh in Spotify.") as play_song:
            response = robin.handle_local_command("play Desi Kalakaar")
        self.assertEqual(response, "Started playing Desi Kalakaar by Yo Yo Honey Singh in Spotify.")
        play_song.assert_called_once_with("desi kalakaar")

    def test_named_spotify_song_does_not_get_treated_as_a_file(self):
        with (
            patch.object(robin, "play_song", return_value="Started playing Desi Kalakaar by Yo Yo Honey Singh in Spotify.") as play_song,
            patch.object(robin, "open_file") as open_file,
        ):
            reply = robin.handle_local_command("open Spotify and play Desi Kalakaar")

        self.assertTrue(reply.startswith("Started playing "))
        play_song.assert_called_once_with("desi kalakaar")
        open_file.assert_not_called()

    def test_api_tool_schemas_match_available_tool_functions(self):
        names = {tool["function"]["name"] for tool in robin.API_TOOLS}
        self.assertEqual(names, set(robin.TOOLS))
        play_song_schema = next(
            tool["function"] for tool in robin.API_TOOLS
            if tool["function"]["name"] == "play_song"
        )
        self.assertEqual(
            play_song_schema["parameters"]["required"],
            ["query"],
        )

    def test_unique_spotify_match_starts_playback_without_speaking(self):
        track = {
            "name": "Desi Kalakaar",
            "artists": "Yo Yo Honey Singh",
            "album": "Desi Kalakaar",
            "uri": "spotify:track:abc123",
        }
        with (
            patch.object(robin, "spotify_search_tracks", return_value=[track]),
            patch.object(robin, "_play_spotify_track") as play,
        ):
            result = robin.play_song("desi kalakaar")

        self.assertEqual(
            result,
            "Started playing Desi Kalakaar by Yo Yo Honey Singh in Spotify.",
        )
        play.assert_called_once_with("spotify:track:abc123")

    def test_ambiguous_spotify_match_prompts_then_plays_selected_result(self):
        tracks = [
            {"name": "Halo", "artists": "Beyonce", "album": "I Am... Sasha Fierce", "uri": "spotify:track:one"},
            {"name": "Halo", "artists": "Foo Fighters", "album": "Wasting Light", "uri": "spotify:track:two"},
        ]
        with (
            patch.object(robin, "spotify_search_tracks", return_value=tracks),
            patch.object(robin, "speak", return_value=False) as speak,
            patch.object(robin, "listen_for_command", return_value="second"),
            patch.object(robin, "_play_spotify_track") as play,
        ):
            result = robin.play_song("halo")

        self.assertEqual(result, "Started playing Halo by Foo Fighters in Spotify.")
        self.assertIn("Which one should I play?", speak.call_args.args[0])
        play.assert_called_once_with("spotify:track:two")

    def test_ambiguous_spotify_match_can_be_cancelled(self):
        tracks = [
            {"name": "Halo", "artists": "Beyonce", "album": "", "uri": "spotify:track:one"},
            {"name": "Halo", "artists": "Foo Fighters", "album": "", "uri": "spotify:track:two"},
        ]
        with (
            patch.object(robin, "spotify_search_tracks", return_value=tracks),
            patch.object(robin, "speak", return_value=False),
            patch.object(robin, "listen_for_command", return_value="cancel"),
            patch.object(robin, "_play_spotify_track") as play,
        ):
            result = robin.play_song("halo")

        self.assertEqual(result, "I cancelled the song request.")
        play.assert_not_called()

    def test_spotify_authorization_requires_a_client_id(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(robin, "_spotify_token_cache", None),
                patch.object(robin, "LOCAL_ENV_FILE", Path(directory) / "missing.env"),
                patch.dict(os.environ, {robin.SPOTIFY_CLIENT_ID_ENV: ""}),
            ):
                with self.assertRaisesRegex(
                    robin.RobinApiError,
                    robin.SPOTIFY_CLIENT_ID_ENV,
                ):
                    robin.spotify_access_token()

    def test_spotify_client_id_reads_the_local_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "# local Spotify config\n"
                "ROBIN_SPOTIFY_CLIENT_ID='local-client-id'\n",
                encoding="utf-8",
            )
            with (
                patch.object(robin, "LOCAL_ENV_FILE", env_file),
                patch.dict(os.environ, {robin.SPOTIFY_CLIENT_ID_ENV: ""}),
            ):
                self.assertEqual(robin._spotify_client_id(), "local-client-id")

    def test_spotify_client_id_environment_variable_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(robin, "LOCAL_ENV_FILE", Path(directory) / "missing.env"),
                patch.dict(os.environ, {robin.SPOTIFY_CLIENT_ID_ENV: "environment-id"}),
            ):
                self.assertEqual(robin._spotify_client_id(), "environment-id")

    def test_spotify_access_token_uses_keychain_refresh_token(self):
        keyring = Mock()
        keyring.get_password.return_value = "refresh-token"
        keyring.errors = type(
            "KeyringErrors",
            (),
            {"KeyringError": RuntimeError, "PasswordDeleteError": RuntimeError},
        )
        with (
            patch.object(robin, "_spotify_token_cache", None),
            patch.object(robin, "_spotify_keyring", return_value=keyring),
            patch.object(
                robin,
                "_spotify_token_request",
                return_value={"access_token": "access-token", "expires_in": 3600},
            ) as request,
            patch.dict(os.environ, {robin.SPOTIFY_CLIENT_ID_ENV: "client-id"}),
        ):
            token = robin.spotify_access_token()

        self.assertEqual(token, "access-token")
        keyring.get_password.assert_called_once_with(
            robin.SPOTIFY_KEYRING_SERVICE,
            "client-id",
        )
        request.assert_called_once_with({
            "grant_type": "refresh_token",
            "client_id": "client-id",
            "refresh_token": "refresh-token",
        })

    def test_spotify_search_filters_unplayable_tracks_and_encodes_query(self):
        response = {
            "tracks": {
                "items": [
                    {
                        "name": "Wanted",
                        "uri": "spotify:track:abc",
                        "artists": [{"name": "Artist"}],
                        "album": {"name": "Album"},
                    },
                    {"is_playable": False, "name": "Unavailable"},
                ]
            }
        }
        with (
            patch.object(robin, "spotify_access_token", return_value="access-token"),
            patch.object(robin, "_spotify_api_request", return_value=response) as request,
        ):
            tracks = robin.spotify_search_tracks("Song & title")

        self.assertEqual(
            tracks,
            [{
                "name": "Wanted",
                "artists": "Artist",
                "album": "Album",
                "uri": "spotify:track:abc",
            }],
        )
        self.assertEqual(request.call_args.args[1], "access-token")
        self.assertEqual(
            robin.urllib.parse.parse_qs(request.call_args.args[0].split("?", 1)[1])["q"],
            ["Song & title"],
        )

    def test_spotify_authorization_http_failure_is_reported(self):
        error = robin.urllib.error.HTTPError(
            "https://accounts.spotify.com/api/token",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":"invalid_grant"}'),
        )
        with patch.object(robin.urllib.request, "urlopen", side_effect=error):
            with self.assertRaisesRegex(robin.RobinApiError, "Spotify authorization failed"):
                robin._spotify_token_request({"grant_type": "refresh_token"})

    def test_named_track_uses_spotify_uri_without_foregrounding_the_app(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin, "_ensure_spotify_background") as background,
            patch.object(robin.subprocess, "run") as run,
        ):
            robin._play_spotify_track("spotify:track:abc123")

        background.assert_called_once_with()
        run.assert_called_once_with(
            [
                "osascript",
                "-e",
                'tell application id "com.spotify.client" to play track "spotify:track:abc123"',
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_playback_starts_spotify_without_activating_it(self):
        with (
            patch.object(robin.sys, "platform", "darwin"),
            patch.object(robin.subprocess, "run") as run,
        ):
            robin._ensure_spotify_background()

        run.assert_called_once_with(
            ["open", "-g", "-j", "-a", "Spotify"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )


if __name__ == "__main__":
    unittest.main()
