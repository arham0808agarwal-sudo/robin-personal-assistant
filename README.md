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

After each completed response, Robin listens for another request for up to 25 seconds without requiring “Hey Robin” again. If no request is heard, it returns to wake-word sleep. It continues listening until you say “goodbye” or “shut down”; “stop”, “cancel”, or “interrupt” cancels the current response.

Robin can open Calculator, Notes, Calendar, Safari, Finder, TextEdit, Spotify, Claude, Microsoft Outlook, Gemini, My LMS, and WhatsApp by app name. It asks for spoken confirmation before quitting an app and never force-quits; Finder is open-only. These are treated as installed Mac apps—website and browser-tab actions are separate capabilities.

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
