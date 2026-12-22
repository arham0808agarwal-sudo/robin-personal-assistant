# Robin Personal Assistant

Robin is a personal voice assistant project with two separate interfaces:

- `robin.py` is a macOS desktop voice assistant. It listens for the offline wake phrase “Hey Robin,” uses the built-in Samantha voice on macOS, handles date and time requests locally, and connects to Ollama for other questions. Its file tools are restricted to the user's `Documents` folder.
- `voice_assistant.py` serves a local browser chat interface at `http://127.0.0.1:8080`. It uses a local Ollama server for chat and can open Calculator, Notes, or Calendar after confirmation.

## Requirements

- macOS and Python 3.10 or later
- [Ollama](https://ollama.com/) installed and running locally
- A microphone, with microphone access granted to the terminal or app

The desktop assistant uses macOS's `say` command with the Samantha voice. Its wake-word recognition runs locally through PocketSphinx. Spoken requests after the wake phrase are transcribed with SpeechRecognition's Google recognizer, which sends that audio to Google's speech service. While Robin is speaking, likely stop/quit clips identified by the local keyword detector may also be sent to Google for confirmation, with a three-second request timeout. The browser interface's voice input may use the browser's speech-recognition service; typed chat requests are sent to the local Ollama server.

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

After each completed response, Robin listens for another request for up to 25 seconds without requiring “Hey Robin” again. If no request is heard, it returns to wake-word sleep. It continues listening until you say “goodbye” or “shut down”; “stop” cancels the current response.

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
