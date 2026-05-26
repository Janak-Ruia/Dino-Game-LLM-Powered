import time
import json
import os
import threading
import requests
from typing import Dict, Any, List, Tuple
from dotenv import load_dotenv
from openai import OpenAI
from anthropic import Anthropic

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))

SERVER_URL = "http://localhost:8000"
OBSERVE_URL = f"{SERVER_URL}/api/observe"
APPEND_URL = f"{SERVER_URL}/api/append_actions"
RESTART_URL = f"{SERVER_URL}/api/restart"

# (no planning horizon — LLM sees full state and decides)

# Number of concurrent LLM workers. Each runs the same observe -> plan -> append
# loop independently. They naturally interleave because each blocks on its own
# LLM call; with N workers we get ~N observations per LLM-latency window.
NUM_WORKERS = 2
# Stagger workers by this many seconds at startup so their LLM calls are
# offset rather than firing in lockstep.
WORKER_STAGGER_SEC = 1.5

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"
ANTHROPIC_MAX_TOKENS = 1024


def log(msg: str) -> None:
    """Print a wall-clock-timestamped log line."""
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def fmt_actions(entries: List[Dict[str, Any]]) -> str:
    """Compact rendering of a list of {at_time, action} entries."""
    if not entries:
        return "[]"
    parts = []
    for e in entries:
        a = e.get("action", "?")
        glyph = "P" if a == "PRESS" else ("R" if a == "RELEASE" else a[:1])
        at = e.get("at_time")
        parts.append(f"{glyph}@{at:.2f}" if at is not None else glyph)
    return "[" + " ".join(parts) + "]"


PROMPT_TEMPLATE = """You control a Dino-style game. The player is a 1-unit-wide box at x in [0, 1]
on the ground. Obstacles move left at constant `velocity` (typically -1.0
units/sec), default size 1.0.

Collision (only when player is GROUND): the obstacle box overlaps the player
box, i.e. obstacle's left edge is in [-size, 1.0]. For each obstacle at
position p, size s, velocity v (v < 0):
  enters_at = current_timestamp + (p - 1.0) / |v|
  leaves_at = current_timestamp + (p + s) / |v|

Actions:
  PRESS   -> player becomes AIR (invulnerable)
  RELEASE -> player becomes GROUND (vulnerable)

PLAN AHEAD. Plan for EVERY visible obstacle, no matter how far in the future
its collision is. Do not skip obstacles just because they're far away --
planning early is free and avoids surprises.

SAFETY MARGINS (the engine collides at exact boundaries, so leave buffer):
  PRESS at  enters_at - 0.2
  RELEASE at leaves_at + 0.2
ALWAYS anchor PRESS to the obstacle's own `enters_at - 0.2`. NEVER anchor a
new PRESS to a queued RELEASE (e.g. RELEASE_time + 0.01). Such "back-to-back"
PRESSes land in the past whenever your reply is slower than a second or two.

MERGING (only between obstacles you are planning together in THIS call):
If two NEW obstacles you are now planning have a gap between
`first.leaves_at` and `second.enters_at` of less than ~1.5 seconds, emit a
single PRESS/RELEASE pair spanning both:
  PRESS at  first.enters_at - 0.2
  RELEASE at last.leaves_at + 0.2
Do NOT try to merge with actions already in the queue. If an obstacle is
already covered by the queue, leave it alone and plan only the new ones.
Each new obstacle gets its own clean PRESS/RELEASE anchored to its own
`enters_at` / `leaves_at`.

LATENCY: your reply takes 1-5 seconds to reach the engine. Any action with
`at_time` less than ~2 seconds after `current_timestamp` is likely to arrive
in the past and be silently dropped. Prefer planning obstacles whose
`enters_at` is comfortably more than 2s away.

The engine has an `action_queue` of already-scheduled actions; they run
automatically at their absolute `at_time`. Your job: APPEND new future actions
to cover obstacles the queue does not yet handle. Do not re-emit actions already
in the queue.

State:
{state_json}

Output ONLY raw JSON, no markdown:
{{
  "reasoning": "<short -- include enters_at/leaves_at for each obstacle you handle>",
  "actions": [
    {{"at_time": <float greater than current timestamp>, "action": "PRESS" | "RELEASE"}}
  ]
}}
"""


class AgentController:
    def __init__(self, provider: str, model: str, api_key: str, base_url: str = GROQ_BASE_URL):
        self.provider = provider.lower()
        self.model_name = model
        if self.provider == "anthropic":
            self.client = Anthropic(api_key=api_key)
        else:
            self.client = OpenAI(api_key=api_key, base_url=base_url)
        # Serializes restart() so two workers seeing GAME_OVER don't both reset.
        self._restart_lock = threading.Lock()
        log(f"[INIT] provider={self.provider} model={self.model_name}")

    def observe(self) -> Dict[str, Any]:
        return requests.get(OBSERVE_URL, timeout=5.0).json()

    def append_actions(self, actions: List[Dict[str, Any]], reasoning: str) -> Dict[str, Any]:
        payload = {"actions": actions, "reasoning": reasoning}
        return requests.post(APPEND_URL, json=payload, timeout=5.0).json()

    def restart(self):
        requests.post(RESTART_URL, timeout=5.0)

    def _call_llm(self, prompt: str) -> str:
        if self.provider == "anthropic":
            message = self.client.messages.create(
                model=self.model_name,
                max_tokens=ANTHROPIC_MAX_TOKENS,
                system="You are a real-time planning agent. Respond with raw JSON only.",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
            )
            return "".join(
                getattr(b, "text", "") for b in message.content
                if getattr(b, "type", None) == "text"
            ).strip()
        completion = self.client.chat.completions.create(
            model=self.model_name,
            messages=[
                {"role": "system", "content": "You are a real-time planning agent. Respond with raw JSON only."},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.0,
        )
        return (completion.choices[0].message.content or "").strip()

    def plan(self, state: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
        prompt = PROMPT_TEMPLATE.format(state_json=json.dumps(state, indent=2))
        try:
            text = self._call_llm(prompt)
            if text.startswith("```"):
                lines = text.split("\n")
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                text = "\n".join(lines).strip()
            decision = json.loads(text)
        except Exception as e:
            log(f"[WARN] LLM call failed: {e}")
            return [], f"llm_error: {e}"

        now = float(state["timestamp"])
        clean: List[Dict[str, Any]] = []
        for entry in decision.get("actions", []) or []:
            try:
                at_time = float(entry["at_time"])
                action = entry["action"]
            except (KeyError, TypeError, ValueError):
                continue
            if action not in ("PRESS", "RELEASE"):
                continue
            if at_time <= now:
                continue
            clean.append({"at_time": at_time, "action": action})
        clean.sort(key=lambda e: e["at_time"])
        return clean, decision.get("reasoning", "")

    def run(self, num_workers: int = NUM_WORKERS):
        log(f"[START] {num_workers} workers (stagger={WORKER_STAGGER_SEC}s). Ctrl+C to stop.")
        threads = []
        for i in range(num_workers):
            t = threading.Thread(
                target=self._worker_loop,
                args=(i, i * WORKER_STAGGER_SEC),
                daemon=True,
                name=f"worker-{i}",
            )
            t.start()
            threads.append(t)
        # Main thread idles; workers are daemons so Ctrl+C tears them down.
        while True:
            time.sleep(1.0)

    def _worker_loop(self, worker_id: int, initial_delay: float = 0.0):
        prefix = f"W{worker_id}"
        if initial_delay > 0:
            log(f"[{prefix}] starting in {initial_delay:.1f}s (stagger)")
            time.sleep(initial_delay)
        log(f"[{prefix}] started")

        while True:
            try:
                state = self.observe()
            except Exception as e:
                log(f"[{prefix} ERROR] observe failed: {e}")
                time.sleep(0.5)
                continue

            sim_t = state["timestamp"]
            queue = state.get("action_queue", [])
            obs = ", ".join(f"#{o['id']}@{o['position']:.2f}" for o in state.get("obstacles", [])) or "none"
            log(f"[{prefix} OBSERVE t={sim_t:.1f}] player={state['player']['state']} obs=[{obs}] queue={fmt_actions(queue)}")

            if state.get("game_status") == "GAME_OVER":
                # Only one worker handles the restart. Others just wait for the
                # game to come back up.
                if self._restart_lock.acquire(blocking=False):
                    try:
                        log(f"[{prefix} GAME_OVER t={sim_t:.1f}] Restarting.")
                        time.sleep(1.0)
                        self.restart()
                    finally:
                        self._restart_lock.release()
                else:
                    log(f"[{prefix} GAME_OVER t={sim_t:.1f}] another worker is restarting; waiting.")
                    time.sleep(1.0)
                continue

            t0 = time.time()
            new_actions, reasoning = self.plan(state)
            latency = time.time() - t0

            log(f"[{prefix} PLAN t={sim_t:.1f}] new={len(new_actions)} {fmt_actions(new_actions)} "
                f"({latency:.2f}s) :: {reasoning[:120]}")

            if new_actions:
                try:
                    resp = self.append_actions(new_actions, reasoning)
                    summary = resp.get("summary", {})
                    appended = summary.get("appended", 0)
                    reason = summary.get("reason")
                    dropped = len(new_actions) - appended
                    post_queue = resp.get("current_action_queue", [])
                    if reason == "game_not_running":
                        drop_note = f" (REJECTED -- engine already in GAME_OVER when plan arrived; LLM was too slow)"
                    elif dropped > 0:
                        drop_note = f" (DROPPED {dropped} as past-due -- their at_time was already <= engine clock)"
                    else:
                        drop_note = ""
                    log(f"[{prefix} APPEND t={sim_t:.1f}] engine appended {appended}/{len(new_actions)}{drop_note}; "
                        f"queue now {fmt_actions(post_queue)}")
                except Exception as e:
                    log(f"[{prefix} ERROR] append failed: {e}")


if __name__ == "__main__":
    provider = os.environ.get("LLM_PROVIDER", "anthropic").lower()
    if provider == "anthropic":
        model = os.environ.get("ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL)
        api_key = os.environ.get("ANTHROPIC_API_KEY")
    else:
        model = os.environ.get("GROQ_MODEL", DEFAULT_GROQ_MODEL)
        api_key = os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_API_KEY")
    base_url = os.environ.get("GROQ_BASE_URL", GROQ_BASE_URL)

    if not api_key:
        raise SystemExit(f"No API key for provider={provider}. Set ANTHROPIC_API_KEY or GROQ_API_KEY in .env.")

    controller = AgentController(provider=provider, model=model, api_key=api_key, base_url=base_url)
    try:
        controller.run()
    except KeyboardInterrupt:
        log("[STOP] Terminated by user.")
