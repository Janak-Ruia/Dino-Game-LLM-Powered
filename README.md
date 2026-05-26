# Dino Game — LLM Powered

A Dino-style side-scroller where the player is controlled entirely by an LLM.
A 10 Hz physics engine runs in FastAPI; one or more planner threads observe
the world, ask Claude (or any OpenAI-compatible model) for a plan, and
append timed PRESS/RELEASE actions to the engine's queue. The browser shows
the live game state and the queued plan.

The fun problem isn't the game — it's making a *slow* LLM (~0.5–6 s per
call) reliably control a *fast* environment (obstacles arriving in
milliseconds). The solution is in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Quick start

```bash
# 1. Clone
git clone https://github.com/Janak-Ruia/Dino-Game-LLM-Powered.git
cd Dino-Game-LLM-Powered

# 2. Install
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# Edit .env — set ANTHROPIC_API_KEY (default provider) or GROQ_API_KEY
```

Then run the server and the agent in two terminals:

```bash
# Terminal 1 — game server + UI on http://localhost:8000
uvicorn main:app --reload

# Terminal 2 — LLM agent (drives the player)
python agent.py
```

Open <http://localhost:8000> to watch.

---

## How it works (in one diagram)

```mermaid
flowchart LR
    subgraph Server
        Engine["GameEngine<br/>10 Hz physics"]
        API["FastAPI<br/>/api/observe<br/>/api/append_actions"]
        Engine --> API
        Engine -- "live state" --> WS["WebSocket /ws"]
    end

    subgraph Agent["agent.py (N workers)"]
        W["observe → LLM → append"]
    end

    UI["Browser dashboard"]

    W -- "GET observe" --> API
    W -- "POST append_actions" --> API
    WS --> UI
```

The LLM never makes a moment-to-moment decision. It produces a plan — a list
of `{at_time, action}` pairs — and the engine plays them back on its own
clock. While the LLM thinks, the queue keeps the player alive. Full
write-up: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Configuration

All settings live in `.env`. The most important ones:

| Variable | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` | `anthropic` or `groq` |
| `ANTHROPIC_API_KEY` | — | Required when provider is `anthropic` |
| `ANTHROPIC_MODEL` | `claude-haiku-4-5` | Haiku is fast and sufficient |
| `GROQ_API_KEY` | — | Required when provider is `groq` |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Any model on the Groq catalog |
| `GROQ_BASE_URL` | `https://api.groq.com/openai/v1` | Any OpenAI-compatible endpoint works |

See [`.env.example`](.env.example) for the full list.

---

## Project layout

```
.
├── main.py              # FastAPI server + 10 Hz physics loop
├── engine.py            # Pure game physics — collisions, queue, spawning
├── agent.py             # Multi-worker LLM planner loop
├── static/              # Browser dashboard (vanilla JS canvas)
│   ├── index.html
│   ├── app.js
│   └── styles.css
├── docs/
│   └── ARCHITECTURE.md  # Full design write-up with diagrams
├── requirements.txt
└── .env.example
```

---

## License

MIT.
