# Dino-Agentic Game — Architecture

A side-scroller controlled entirely by an LLM. The interesting bit isn't the
game — it's how a *slow* LLM (0.5–6 s per call) reliably controls a *fast*
environment (10 Hz, obstacles passing in milliseconds).

The trick has two parts:

1. **The LLM produces plans, not actions.** It emits a list of
   `{at_time, action}` entries with absolute engine timestamps. The engine
   plays them back on its own 10 Hz clock, completely decoupled from
   inference latency.
2. **Multiple workers plan in parallel.** Two (or more) independent worker
   threads run the same observe → plan → append loop, staggered in time.
   While one waits on a slow inference call, the other has already issued a
   newer plan. The effective planning rate is N × per-worker rate.

---

## Three actors

```mermaid
flowchart LR
    subgraph S["Server (main.py)"]
        Engine["GameEngine<br/>(physics @ 10 Hz)"]
        API["FastAPI<br/>/api/observe<br/>/api/append_actions<br/>/api/restart"]
        WS["WebSocket /ws"]
        Engine --> API
        Engine --> WS
    end

    subgraph A["Agent (agent.py)"]
        W0["Worker 0<br/>observe → plan → append"]
        W1["Worker 1<br/>(staggered +1.5s)"]
    end

    UI["Browser UI<br/>(static/app.js)"]

    W0 -- "GET /api/observe" --> API
    W1 -- "GET /api/observe" --> API
    W0 -- "POST /api/append_actions" --> API
    W1 -- "POST /api/append_actions" --> API
    WS -- "live state pushes" --> UI
```

- **Engine** owns the world. Single source of truth. Ticks at 10 Hz
  regardless of who is connected. Thread-safe via a single internal lock.
- **Agent** runs N daemon threads. Each thread does the same loop
  independently. No coordination beyond a `_restart_lock` that prevents two
  workers from both reacting to `GAME_OVER`.
- **UI** is read-only. Subscribes to the WebSocket and renders the same
  state the agent sees, including the upcoming queued plan.

---

## The two-clocks problem

The engine ticks at a fixed cadence: 100 ms per tick. The LLM responds when
it responds — typically 0.5–2 s, sometimes 5 s+. If the agent waited for an
inference call before issuing each action, the player would freeze and die.

The fix: every action carries an absolute **`at_time`**. The engine's
`action_queue` holds many of these at once. As long as the queue covers the
next few seconds, the LLM can take its time on the next decision.

```mermaid
sequenceDiagram
    participant Engine
    participant W0 as Worker 0
    participant W1 as Worker 1
    participant LLM

    Note over Engine: t=5.0 — queue=[P@9.8, R@12.2]
    W0->>Engine: GET observe
    Engine-->>W0: state @ t=5.0
    W0->>LLM: plan(state)
    Note over W1: meanwhile, 1.5s offset
    W1->>Engine: GET observe
    Engine-->>W1: state @ t=6.5
    W1->>LLM: plan(state)
    Note over Engine: t=5.0 → 9.8 ticks continue<br/>queued actions fire on time
    LLM-->>W0: {actions:[P@15.1,R@17.3]} (2.1s later)
    W0->>Engine: POST append_actions
    LLM-->>W1: {actions:[P@18.7,R@20.1]} (1.8s later)
    W1->>Engine: POST append_actions
```

The player is never uncontrolled. Each worker is just adding coverage further
into the future.

---

## One worker loop

This is the heart of the system: what each worker thread does on repeat
inside `_worker_loop`.

```mermaid
flowchart TD
    Start([GET /api/observe]) --> GameOver{game_status<br/>== GAME_OVER?}
    GameOver -- yes --> Lock{acquire<br/>_restart_lock?}
    Lock -- got it --> Restart[POST /api/restart] --> Start
    Lock -- locked --> Wait[sleep 1s] --> Start
    GameOver -- no --> Plan[build prompt<br/>with full state +<br/>action_queue]
    Plan --> Call[LLM call<br/>JSON-mode]
    Call --> Validate[drop actions with<br/>at_time ≤ now<br/>or invalid kind]
    Validate --> Empty{any new<br/>actions?}
    Empty -- no --> Start
    Empty -- yes --> Append[POST<br/>/api/append_actions]
    Append --> Start
```

### Step-by-step

1. **Observe.** `GET /api/observe`. Returns timestamp, player state, all
   visible obstacles, current `action_queue`, and metrics.
2. **Game over?** If yes, one worker grabs `_restart_lock` and resets;
   others wait. This prevents double-restart races.
3. **Plan.** Build the prompt (see [`PROMPT_TEMPLATE` in agent.py](../agent.py))
   embedding the full state, including the queue. The prompt tells the model
   to **append** to the existing queue — never re-emit actions already in
   the queue, never anchor new presses to queued releases.
4. **LLM call.** Anthropic SDK or OpenAI-compatible (Groq) chat completion in
   JSON mode, `temperature=0`. Latency varies; the loop never sleeps.
5. **Validate.** Drop entries with `at_time ≤ now`, unknown action kinds, or
   malformed structure.
6. **Append.** `POST /api/append_actions`. The engine appends future actions
   to its queue. Past-due entries are silently dropped server-side too.
7. **Loop immediately.** No sleep between iterations — inference latency *is*
   the natural cadence. The next observe call sees a fresher world.

---

## How the engine plays the plan

The engine is deliberately dumb. Every 100 ms it ticks; every tick it runs
whatever actions have come due.

```mermaid
flowchart TD
    Tick([tick @ 10 Hz]) --> Advance[ticks += 1<br/>timestamp = ticks × 0.1]
    Advance --> Pop[pop queue entries<br/>with at_time ≤ now]
    Pop --> Apply[PRESS → AIR<br/>RELEASE → GROUND]
    Apply --> Move[move all obstacles<br/>left by 0.1 units]
    Move --> Cull[drop obstacles<br/>past x = -2]
    Cull --> Collide{player GROUND<br/>AND obstacle box<br/>overlaps [0, 1]?}
    Collide -- yes --> Over[game_status = GAME_OVER]
    Collide -- no --> Spawn{ticks ≥<br/>next_spawn_tick?}
    Spawn -- yes --> NewObs[spawn obstacle at x = 14<br/>next spawn in 25–55 ticks]
    Spawn -- no --> Done([broadcast state over /ws])
    NewObs --> Done
    Over --> Done
```

The engine has no knowledge of *who* installed the plan or *why*. It just
executes timestamps. Obstacles spawn at `x = 14` and move at `-1.0` units/s,
giving the LLM ~13 s of warning before any new obstacle reaches collision
range — enough headroom for even slow models.

---

## Why "append" instead of "install"

An earlier version of this system replaced the entire queue on every plan
(`install_plan`), with a small lockout window to protect imminent actions.
That worked but had two costs:

- Each plan had to **re-derive** every still-valid action, so the LLM had to
  reason about obstacles it had already correctly handled.
- A slow call could arrive just after the lockout window closed, racing with
  an imminent action being yanked.

The current `append_actions` design is strictly additive. The LLM is told:
"the queue is what the engine will do; you only need to plan what it does
*not* yet cover." This makes each call cheaper to reason about, and removes
the race entirely — nothing in the queue is ever removed by the planner.

The only downside is that if the LLM does emit a bad action, it stays in
the queue. In practice, with `temperature=0` and clear prompt invariants
(safety margins, anti-merge-with-queue rules), this is rare. When it does
happen, the next collision restarts the world.

---

## Latency handling

The engine continues to tick during inference, so a single 5 s call is
absorbed naturally by the plan buffer. There is no explicit safety-horizon
or skip-when-safe logic in the current build — empirically, with two
staggered workers and ~13 s of spawn warning, the queue stays full.

| Mechanism | What it buys |
|---|---|
| Plan buffer (queue + absolute `at_time`) | A single slow call up to several seconds long is invisible to the player |
| N parallel workers, staggered by `WORKER_STAGGER_SEC` | Effective planning rate is N× per-worker rate; one slow call no longer blocks the others |
| Spawn at `x = 14` (long warning window) | The LLM almost always sees a new obstacle well before it matters |
| Strict JSON mode + temperature 0 | Drastically reduces malformed / drifting responses |
| Server-side past-due drop | A response delivered late can't poison the queue with stale timestamps |

---

## Files

| File | Role |
|---|---|
| [engine.py](../engine.py) | Pure physics. `tick()`, `append_actions()`, `install_plan()`, collision detection, spawning. No HTTP. |
| [main.py](../main.py) | FastAPI server. Wraps the engine in `/api/*` endpoints, broadcasts state over `/ws`, runs the 10 Hz physics task. |
| [agent.py](../agent.py) | The multi-worker planner. Observe → LLM (Anthropic or Groq) → append. |
| [static/app.js](../static/app.js) | Canvas renderer. Subscribes to the WebSocket and draws the player, obstacles, and queue timeline. |
| [static/index.html](../static/index.html), [styles.css](../static/styles.css) | Dashboard UI. |
| [.env.example](../.env.example) | Template for the keys and model settings the agent needs. |

---

## Tuning knobs

| Constant | File | Default | What it does |
|---|---|---|---|
| `NUM_WORKERS` | agent.py | 2 | How many planner threads run in parallel. |
| `WORKER_STAGGER_SEC` | agent.py | 1.5 | Initial offset between workers so calls aren't in lockstep. |
| `ANTHROPIC_MAX_TOKENS` | agent.py | 1024 | Max tokens for the Anthropic call. |
| `tick_rate` | engine.py | 10 | Physics ticks per second. |
| `action_delay` | engine.py | 0.3 | Default delay used by the manual `/api/act` endpoint (not used by the LLM path). |
| spawn `position` | engine.py | 14.0 | Where new obstacles enter — sets the LLM warning window. |
| spawn cadence | engine.py | 25–55 ticks | Random gap between obstacles (2.5–5.5 s). |
