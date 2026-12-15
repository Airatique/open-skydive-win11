# OpenSkydive

Voice control for your Mac, no $200 subscription required.

An open-source alternative to OpenAI Skydive. Bring your own model.

Tap the right Option key to make OpenSkydive start listening:
1. A local speech model turns your speech into text on your Mac.
2. An LLM-powered agent turns your words into a plan. You can use any OpenAI-compatible Responses API endpoint.
3. [Dexter-1 0.8B](https://github.com/Steelman-Labs/dexter) VLA executes the mouse actions.

Supported:
- Interrupting execution by hitting Escape twice.
- Agent questions for you.
- Approvals on irreversible actions.
- Concurrent execution – agent can start working before you are done speaking.

## Quick start

Tell your agent:
```
Please install Steelman-Labs/open-skydive, I want to try it
```

Or install it yourself:
```bash
git clone --recurse-submodules https://github.com/Steelman-Labs/open-skydive.git
cd open-skydive
uv sync
cp .env.example .env
```

Fill in `.env`, then start the app:
```bash
uv run open-skydive
```

## Mac app

To open OpenSkydive from Spotlight or the Dock, build it into `~/Applications`:
```bash
uv run python -m open_skydive.signing
uv run python -m open_skydive.bundle
```

## Requirements

- A Mac with Apple silicon. Parakeet runs on the Mac with MLX.
- [uv](https://docs.astral.sh/uv/). It installs Python 3.13 for you.
- A Dexter-1 server.
- An OpenAI-compatible Responses API endpoint with a model that accepts screenshots.

## Running the Dexter server

open-skydive talks to a Dexter-1 server over a WebSocket. See [dexter README](https://github.com/Steelman-Labs/dexter#running-the-server) for how to run one.

The quickest way is a local server on the Mac:
```bash
cd dexter/src/server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx
```

The default `DEXTER_SERVER_URL` in `.env.example` points to this server. The MLX server has 700 ms or more of round-trip latency. The model was not trained for that delay, so some gestures fail. For better results, run the server on a 4090-class GPU and set `DEXTER_SERVER_URL` to its address.

## Settings

`.env` holds all settings. `.env.example` lists them with defaults.

- `OPENAI_BASE_URL` is the base address of an OpenAI-compatible Responses API endpoint, with any path prefix such as `/v1`.
- `OPENAI_API_KEY` is the key for that endpoint.
- `OPENAI_MODEL` is the model name or gateway alias. The model must accept screenshots.
- `OPENAI_MODEL_PARAMS` is a JSON object of extra request fields. It cannot hold `model`, `input`, `store`, `include` or `text`.
- `DEXTER_SERVER_URL` is the Dexter-1 server. `DEXTER_API_KEY` is its key. An `https://` address needs a key.
- `DEXTER_POINTER_TIMEOUT_S` limits each pointer attempt to two seconds by default. `DEXTER_IDLE_TIMEOUT_S` stops it after half a second without a first press or scroll.
- `DEXTER_POINTER_RETRIES` allows four retries after a timeout with no press or scroll.
- `DEXTER_IDLE_REPLAYS` allows three retries when Dexter reports completion without a press or scroll. 
- `MODEL_RETRIES` is how many times a failed model request is sent again.
- `MAX_MODEL_CALLS` is how many model requests can run at once. The default is 2.
- `SPEECH_MODEL` selects a Parakeet Hugging Face ID or the GigaAM streaming backend. The default, `mlx-community/parakeet-tdt-0.6b-v2`, hears English.
- `LISTEN_SHORTCUT` is the key that turns listening on and off. The default is `alt_r`, the right Option key.

### Russian and English voice commands with Sber GigaAM v4

Set `SPEECH_MODEL=gigaam:v4_rnnt` in `.env` and launch from the checkout:

```bash
uv run --extra gigaam open-skydive
```

The optional extra uses the [official GigaAM SDK](https://github.com/salute-developers/GigaAM)
and PyTorch. The first launch downloads the v4 RNN-T checkpoint (about 486 MB)
and both tokenizers into `~/.cache/gigaam`. Allow time for this before speaking.
After loading, speech recognition runs locally on CPU. The agent still uses your
configured Responses endpoint.

Try “Покажи встречи на завтра” or “Open Calendar”. One bilingual model handles
both languages. The recognizer uses 640 ms of future context and publishes completed
words from the punctuated E2E output. Microphone snapshot timing and inference
also contribute to latency. Each utterance gets its own stream, and the final
update flushes any remaining words.

## Development

```bash
uv sync
uv run pytest
uv run lint-imports
uv run pre-commit run --all-files
```

Dexter is a pinned git submodule at `dexter/`. `uv sync` installs its client packages from there. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the code style and [CLAUDE.md](CLAUDE.md) for how to move the pin.

## License

Apache 2.0.
