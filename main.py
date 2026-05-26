import asyncio
import os
import json
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from typing import Set, Optional, List, Dict, Any
from engine import GameEngine

app = FastAPI(title="Dino-Style Agentic Game Server")

# Instantiate global game engine (T_d = 0.3s, f_g = 10Hz)
engine = GameEngine(action_delay=0.3, tick_rate=10)

# WebSocket connection manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.add(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        if not self.active_connections:
            return
        # Broadcast concurrently
        tasks = [
            asyncio.create_task(self._send_message(connection, message))
            for connection in self.active_connections
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _send_message(self, websocket: WebSocket, message: dict):
        try:
            await websocket.send_text(json.dumps(message))
        except Exception:
            # Connection might have closed uncleanly
            pass

manager = ConnectionManager()

# Pydantic models for API requests
class ActionRequest(BaseModel):
    action: str
    reasoning: Optional[str] = None

class PlanRequest(BaseModel):
    plan: List[Dict[str, Any]]
    reasoning: Optional[str] = None
    lockout: Optional[float] = 0.35

class AppendActionsRequest(BaseModel):
    actions: List[Dict[str, Any]]
    reasoning: Optional[str] = None

# API Endpoints for the Agent Tool interface
@app.get("/api/observe")
def observe_state():
    """Tool API to observe the current game environment state."""
    return engine.get_state()

@app.post("/api/act")
def act(request: ActionRequest):
    """Tool API to execute an action (PRESS, RELEASE, NOOP) with optional reasoning."""
    if request.reasoning:
        engine.latest_agent_reasoning = request.reasoning
    engine.enqueue_action(request.action)
    return {"status": "SUCCESS", "current_action_queue": engine.get_state()["action_queue"]}

@app.post("/api/install_plan")
def install_plan(request: PlanRequest):
    """Tool API to install a multi-step action plan from the planner agent."""
    if request.reasoning:
        engine.latest_agent_reasoning = request.reasoning
    summary = engine.install_plan(request.plan, lockout=request.lockout or 0.35)
    return {"status": "SUCCESS", "summary": summary, "current_action_queue": engine.get_state()["action_queue"]}

@app.post("/api/append_actions")
def append_actions(request: AppendActionsRequest):
    """Tool API to append new future actions to the running queue."""
    if request.reasoning:
        engine.latest_agent_reasoning = request.reasoning
    summary = engine.append_actions(request.actions)
    return {"status": "SUCCESS", "summary": summary, "current_action_queue": engine.get_state()["action_queue"]}

@app.post("/api/restart")
def restart_game():
    """Tool API to restart the game to a clean initial state."""
    engine.reset()
    return {"status": "SUCCESS", "message": "Game restarted."}

# WebSocket route for the Web UI
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        # Send initial state immediately
        await websocket.send_text(json.dumps(engine.get_state()))
        while True:
            # Just keep the socket alive
            data = await websocket.receive_text()
            # If the frontend requests a manual restart, we can handle it
            if data == "RESTART":
                engine.reset()
                await manager.broadcast(engine.get_state())
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)

# Background game loop
async def physics_loop():
    print("Core Physics Loop started at 10Hz.")
    while True:
        try:
            # Sleep for 100ms
            await asyncio.sleep(0.1)
            
            if engine.game_status == "RUNNING":
                engine.tick()
                # Broadcast the new state to all connected Web UI clients
                await manager.broadcast(engine.get_state())
        except Exception as e:
            print(f"Error in physics loop: {e}")

# Start background task when application starts
@app.on_event("startup")
async def startup_event():
    asyncio.create_task(physics_loop())

# Mount static folder
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/")
def get_index():
    # Redirect or read index.html
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r") as f:
            return HTMLResponse(content=f.read(), status_code=200)
    return HTMLResponse(content="<h1>Web UI not found. Please place static files in static/</h1>", status_code=404)
