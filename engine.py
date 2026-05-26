import time
import random
import threading
from typing import List, Dict, Any, Tuple

class Obstacle:
    def __init__(self, obs_id: int, position: float, size: float = 1.0, velocity: float = -1.0):
        self.id = obs_id
        self.position = position
        self.size = size
        self.velocity = velocity  # units per second

    def update(self, dt: float):
        # Move left
        self.position += self.velocity * dt

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "position": round(self.position, 3),
            "size": round(self.size, 3),
            "velocity": round(self.velocity, 3)
        }

class GameEngine:
    def __init__(self, action_delay: float = 0.3, tick_rate: int = 10):
        self.action_delay = action_delay  # in seconds (T_d)
        self.tick_rate = tick_rate        # Hz (f_g)
        self.dt = 1.0 / tick_rate          # 0.1s
        # Guards all reads/writes of mutable engine state so multiple agent
        # workers + the physics loop can safely interleave.
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._reset_unlocked()

    def _reset_unlocked(self):
        self.episode_id = int(time.time())
        self.game_status = "RUNNING"  # RUNNING, GAME_OVER
        self.player_state = "GROUND"  # GROUND, AIR
        self.obstacles: List[Obstacle] = []
        self.action_queue: List[Tuple[float, str]] = []  # List of (execute_time, action)
        
        self.timestamp = 0.0
        self.ticks = 0
        self.obstacle_id_counter = 0
        self.next_spawn_tick = 10  # Spawn first obstacle shortly after starting
        
        # Metrics
        self.total_air_ticks = 0
        self.total_ground_ticks = 0
        self.jump_count = 0
        self.unnecessary_jumps = 0
        
        # Reason log (received from the agent to display in UI)
        self.latest_agent_reasoning = "Game started. Awaiting LLM decisions..."

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return self._get_state_unlocked()

    def _get_state_unlocked(self) -> Dict[str, Any]:
        return {
            "timestamp": round(self.timestamp, 3),
            "episode_id": self.episode_id,
            "game_status": self.game_status,
            "player": {
                "state": self.player_state
            },
            "obstacles": [obs.to_dict() for obs in self.obstacles],
            "world": {
                "action_delay": self.action_delay,
                "tick_rate": self.tick_rate
            },
            "metrics": {
                "survival_time": round(self.timestamp, 1),
                "total_airtime": round(self.total_air_ticks * self.dt, 1),
                "airtime_ratio": round(self.total_air_ticks / max(1, self.ticks), 3),
                "jump_count": self.jump_count,
                "unnecessary_jumps": self.unnecessary_jumps
            },
            "action_queue": [
                {
                    "execute_in_ticks": max(0, int(round((t - self.timestamp) / self.dt))),
                    "at_time": round(t, 3),
                    "action": a
                }
                for t, a in self.action_queue
            ],
            "latest_agent_reasoning": self.latest_agent_reasoning
        }

    def enqueue_action(self, action: str):
        with self._lock:
            if self.game_status != "RUNNING":
                return
            if action not in ["PRESS", "RELEASE", "NOOP"]:
                return

            execute_time = self.timestamp + self.action_delay
            self.action_queue.append((execute_time, action))
            # Keep queue sorted by execution time
            self.action_queue.sort(key=lambda x: x[0])

    def install_plan(self, plan: List[Dict[str, Any]], lockout: float = 0.35) -> Dict[str, Any]:
        """
        Install a multi-step action plan returned by the LLM planner.
        - `plan` is a list of {"at_time": float, "action": "PRESS"|"RELEASE"} entries
          with absolute engine timestamps.
        - Existing queued actions inside the lockout window (t <= now + lockout) are
          preserved so imminent actions are never yanked out from under the engine.
        - Existing queued actions beyond the lockout window are discarded and replaced
          by the new plan entries beyond that cutoff.
        Returns a small summary dict for logging.
        """
        with self._lock:
            return self._install_plan_unlocked(plan, lockout)

    def _install_plan_unlocked(self, plan: List[Dict[str, Any]], lockout: float = 0.35) -> Dict[str, Any]:
        if self.game_status != "RUNNING":
            return {"installed": 0, "kept": 0, "dropped": 0, "reason": "game_not_running"}

        # Empty plan = no-op. We do NOT wipe the existing queue when the LLM
        # returns no actions; that would silently destroy a still-valid plan
        # whenever the LLM decided not to author a new one (e.g. when it
        # judges it can't react in time and gives up). Treat empty as
        # "no changes" and keep whatever is already queued.
        if not plan:
            return {"installed": 0, "kept": len(self.action_queue), "dropped": 0, "reason": "empty_plan_noop"}

        # Lockout protects ALREADY-QUEUED actions from being yanked at the last
        # second — anything scheduled within `lockout` of now is preserved.
        # OLDER queued actions (past the lockout) are revisable and get dropped.
        cutoff = self.timestamp + lockout
        kept = [(t, a) for t, a in self.action_queue if t <= cutoff]
        dropped = len(self.action_queue) - len(kept)

        # New entries from the planner only have to be in the FUTURE to install.
        # The lockout does not gate new additions — it only gates removals of
        # existing queued items. This avoids spuriously rejecting an entire
        # plan when the LLM call was slower than expected.
        installed = 0
        for entry in plan:
            try:
                at_time = float(entry["at_time"])
                action = entry["action"]
            except (KeyError, TypeError, ValueError):
                continue
            if action not in ("PRESS", "RELEASE"):
                continue
            if at_time <= self.timestamp:
                continue  # in the past — engine can't execute it
            kept.append((at_time, action))
            installed += 1

        kept.sort(key=lambda x: x[0])
        self.action_queue = kept

        return {"installed": installed, "kept": len(self.action_queue) - installed, "dropped": dropped}

    def append_actions(self, actions: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Append new future actions to the queue. Never drops existing entries."""
        with self._lock:
            if self.game_status != "RUNNING":
                return {"appended": 0, "reason": "game_not_running"}
            appended = 0
            for entry in actions:
                try:
                    at_time = float(entry["at_time"])
                    action = entry["action"]
                except (KeyError, TypeError, ValueError):
                    continue
                if action not in ("PRESS", "RELEASE"):
                    continue
                if at_time <= self.timestamp:
                    continue
                self.action_queue.append((at_time, action))
                appended += 1
            self.action_queue.sort(key=lambda x: x[0])
            return {"appended": appended, "queue_size": len(self.action_queue)}

    def get_plan_snapshot(self) -> List[Dict[str, Any]]:
        """Snapshot of upcoming queued actions in absolute time, for the LLM to see."""
        with self._lock:
            return [{"at_time": round(t, 3), "action": a} for t, a in self.action_queue]

    def tick(self):
        with self._lock:
            self._tick_unlocked()

    def _tick_unlocked(self):
        if self.game_status != "RUNNING":
            return

        self.ticks += 1
        self.timestamp = round(self.ticks * self.dt, 3)

        # 1. Apply delayed actions whose execution time has arrived
        actions_to_run = [a for t, a in self.action_queue if t <= self.timestamp]
        # Keep future actions
        self.action_queue = [(t, a) for t, a in self.action_queue if t > self.timestamp]

        for action in actions_to_run:
            if action == "PRESS":
                if self.player_state == "GROUND":
                    self.player_state = "AIR"
                    self.jump_count += 1
                    
                    # Check if this jump was unnecessary
                    # Unnecessary if no obstacle is within 4.0 units of the player (i.e. x < 4.0)
                    has_approaching_obstacle = False
                    for obs in self.obstacles:
                        # Since player is at [0.0, 1.0], look for obstacles in range [1.0, 5.0]
                        if 1.0 <= obs.position <= 5.0:
                            has_approaching_obstacle = True
                            break
                    if not has_approaching_obstacle:
                        self.unnecessary_jumps += 1
                        
            elif action == "RELEASE":
                if self.player_state == "AIR":
                    self.player_state = "GROUND"

        # 2. Move obstacles
        for obs in self.obstacles:
            obs.update(self.dt)

        # Remove obstacles that have moved off screen (e.g. left edge is past -2.0)
        self.obstacles = [obs for obs in self.obstacles if obs.position + obs.size > -2.0]

        # 3. Check collisions
        # Player occupies [0.0, 1.0] on the ground
        if self.player_state == "GROUND":
            player_left = 0.0
            player_right = 1.0
            for obs in self.obstacles:
                obs_left = obs.position
                obs_right = obs.position + obs.size
                # Overlap check
                if obs_left <= player_right and obs_right >= player_left:
                    self.game_status = "GAME_OVER"
                    self.latest_agent_reasoning = f"COLLISION DETECTED with Obstacle {obs.id} at position {round(obs.position, 2)}!"
                    break

        # 4. Spawning logic (Random spawn)
        # We spawn an obstacle when ticks reaches next_spawn_tick
        if self.game_status == "RUNNING" and self.ticks >= self.next_spawn_tick:
            self.obstacle_id_counter += 1
            # Spawn at x = 14.0 (right edge). 14 units / 1 unit-per-sec = 13s of
            # warning before the obstacle reaches the player's collision range,
            # giving the LLM headroom to plan even at slow response latencies.
            self.obstacles.append(Obstacle(
                obs_id=self.obstacle_id_counter,
                position=14.0,
                size=1.0,
                velocity=-1.0
            ))
            # Determine next spawn tick randomly (e.g., 2.5 to 5.5 seconds later)
            # This corresponds to 25 to 55 physics ticks
            spawn_delay_ticks = random.randint(25, 55)
            self.next_spawn_tick = self.ticks + spawn_delay_ticks

        # 5. Track metrics
        if self.game_status == "RUNNING":
            if self.player_state == "AIR":
                self.total_air_ticks += 1
            else:
                self.total_ground_ticks += 1
