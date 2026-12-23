# Robin Personal Assistant

Robin is a personal voice assistant project with two separate interfaces:

- `robin.py` is a macOS desktop voice assistant. It listens for the offline wake phrase “Hey Robin,” uses the built-in Samantha voice on macOS, handles date and time requests locally, and connects to Ollama for other questions by default. It can optionally use a local OpenAI-compatible API router for conversational replies. Its file tools are restricted to the user's `Documents` folder.
- `voice_assistant.py` serves a local browser chat interface at `http://127.0.0.1:8080`. It uses a local Ollama server for chat and can open Calculator, Notes, or Calendar after confirmation.

## Requirements

- macOS and Python 3.10 or later
- [Ollama](https://ollama.com/) installed and running locally
- A microphone, with microphone access granted to the terminal or app

The desktop assistant uses macOS's `say` command with the Samantha voice. Its wake-word recognition runs locally through PocketSphinx. Spoken requests after the wake phrase are transcribed with SpeechRecognition's Google recognizer, which sends that audio to Google's speech service. While Robin is speaking, likely stop/quit/cancel/interrupt clips identified by the local keyword detector may also be sent to Google for confirmation, with a three-second request timeout. If the optional API router is configured, Robin sends recognized text to that router; the router may forward it to its selected model provider. API keys are read from the local `ROBIN_API_KEY` environment variable and are never stored in this repository. The browser interface's voice input may use the browser's speech-recognition service; typed chat requests are sent to the local Ollama server.

## Setup

From the project directory:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-robin.txt
```

Install and start Ollama, then download the model used by the desktop assistant:

```sh
ollama pull llama3.2
```

The browser interface defaults to the `muse-glimmer` model. Download it before using that interface, or set `OLLAMA_MODEL` to another model available in Ollama:

```sh
ollama pull muse-glimmer
```

## Run

Start the macOS desktop assistant:

```sh
python robin.py
```

### Optional API replies for Robin

Robin can use FreeLLMAPI's OpenAI-compatible `/v1` endpoint for open-ended conversation while keeping its existing local commands and allowlisted tools. If `ROBIN_API_KEY` is not set, Robin continues using Ollama. If the API is unavailable before any tool is called, Robin announces the issue and falls back to Ollama; after a tool call, it stops rather than risk repeating an action.

The FreeLLMAPI base URL defaults to `http://127.0.0.1:31415/v1`. Set the key locally in your terminal; do not put it in source code or commit it:

```sh
export ROBIN_API_BASE_URL="http://127.0.0.1:31415/v1"
export ROBIN_API_KEY="$(python3 -c 'import getpass; print(getpass.getpass("FreeLLMAPI API key: "))')"
```

Robin queries FreeLLMAPI's authenticated `/v1/models` endpoint and uses an exact model ID from that catalog. If the key exposes one model, Robin selects it automatically. If there are multiple models, set `ROBIN_API_MODEL` to one of the returned IDs. Robin rejects unknown IDs and prints the IDs available to that key instead of guessing or redirecting. HTTPS certificate verification uses the `certifi` CA bundle (or `SSL_CERT_FILE` if set); verification is not disabled.

```sh
python3 -c 'from robin import api_request; print(", ".join(m["id"] for m in api_request("models").get("data", []) if "id" in m))'
export ROBIN_API_MODEL="model-id-from-FreeLLMAPI"
python robin.py
```

Only use plain HTTP for the loopback FreeLLMAPI service; Robin requires HTTPS for non-local API hosts. The browser interface continues using Ollama.

After each completed response, Robin listens for another request for up to 45 seconds without requiring “Hey Robin” again. If no request is heard, it returns to wake-word sleep. It continues listening until you say “goodbye” or “shut down”; while Robin is speaking, say “Robin, goodbye” to avoid mistaking its own voice for yours. “Stop”, “cancel”, or “interrupt” cancels the current response. Successful task actions are silent; Robin still speaks clarification prompts and errors.

Robin can open Calculator, Notes, Calendar, Safari, Finder, TextEdit, Spotify, Claude, Microsoft Outlook, Gemini, My LMS, WhatsApp, GitHub Desktop, WPS Office, and Terminal by app name. It can open multiple allowlisted apps from one request, such as “open Claude and Finder”. It asks for spoken confirmation before quitting an app and never force-quits; Finder and Terminal are open-only. Office documents open in WPS Office by default.

Spotify playback supports “play”, “pause”, “skip/next track”, and “previous track” through Spotify's native macOS scripting commands. Robin requests Spotify in the background so playback controls and song starts do not intentionally bring it to the foreground.

To search for a song by title, create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and add this exact Redirect URI in its settings:

```text
http://127.0.0.1:8765/callback
```

Put the app's client ID in the ignored `.env` file next to `robin.py`:

```text
ROBIN_SPOTIFY_CLIENT_ID=your-client-id
```

Robin reads this value locally; `.env` is ignored by Git. An environment variable with the same name takes precedence.

The first song search opens Spotify sign-in in your browser. Robin uses PKCE (no client secret) and saves only the refresh token in macOS Keychain. It searches Spotify's catalog, starts a unique match in the Spotify app, and asks you to choose by number when results are ambiguous. A local callback server listens only on `127.0.0.1`; its port must be available during sign-in. Spotify account and developer-app access limits may apply.

Robin can search supported files and folders inside `Documents` using a name, keyword, or short description, then open a uniquely matched folder in Finder. With the API enabled, it sends the hint and matching local paths to the configured model provider so the model can interpret the request; file contents are not sent unless you explicitly ask Robin to read a text or Markdown file. Say “show [file] in Finder” to reveal a file; if there are multiple similarly relevant matches, Robin asks you to choose instead of opening one at random.

Safari tab controls can open up to ten HTTP(S) addresses in new tabs, list open tab titles and sites, focus a uniquely matched tab without closing others, and close only a uniquely matched tab you name. macOS may ask you to allow Robin to control Safari in Privacy & Security settings. Tab titles and site hosts are shared with the configured model when needed to identify a tab.

Current-time questions go through the configured API with a live timestamp and time-zone offset from the Mac's local clock; Robin does not maintain a city-to-time-zone table. Without the API, Robin can answer only using the Mac's local clock.

Start the local browser interface in a separate terminal:

```sh
python voice_assistant.py
```

Then open `http://127.0.0.1:8080`. The server binds to localhost by default.

## Tests

```sh
python -m unittest -v test_robin test_voice_assistant
```

`testing/test1.py` is an older experimental script; it uses Google speech recognition and imports `museglimmer`, which is not part of the pinned runtime requirements.
