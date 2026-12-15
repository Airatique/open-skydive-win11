# OpenSkydive

Voice control for your Mac, no $200 subscription required.

An open-source alternative to OpenAI Skydive. Bring your own model.

Tap the right Option key to make OpenSkydive start listening:
1. Parakeet turns your speech into text on your Mac. 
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

The first command runs once. It puts a local code signing certificate in your login keychain and asks for your password to trust it. OpenSkydive needs Screen Recording, Accessibility, Input Monitoring and Microphone. macOS ties these grants to the app's signature. With the same certificate on every build, the grants stay after a rebuild, so you allow them only on the first launch.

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
- The planner can select a visible window by number, an area in screenshot pixels, or both for each pointer action. A covered window blocks input. Results include press positions in screen points and scroll distance in ticks.
- `DEXTER_POINTER_RETRIES` allows four retries after a timeout with no press or scroll.
- `DEXTER_IDLE_REPLAYS` allows three retries when Dexter reports completion without a press or scroll. The queue pauses if retries run out. A press or scroll prevents any automatic retry.
- `COMPACT_TOKENS` sets the input token threshold for summarizing older history. The example uses 150000. Choose a value below your model's context limit with room for a screenshot and a reply. The provider must report input usage for automatic compression.
- `KEEP_TURNS` keeps the newest complete exchanges intact. The example keeps four. Each summary adds a request to the same endpoint.
- `MODEL_RETRIES` is how many times a failed model request is sent again. The example uses 2. Only rate limits, server errors and dropped connections are retried, and never a reply that already started to play.
- `SPEECH_MODEL` is the Hugging Face id of the Parakeet speech model. The default, `mlx-community/parakeet-tdt-0.6b-v2`, hears English. The first start downloads it, about 2.4 GB.
- `LISTEN_SHORTCUT` is the key that turns listening on and off. The default is `alt_r`, the right Option key.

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
