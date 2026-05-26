// ----------------------------------------------------
// Dino-Style Agentic Game - Frontend Manager
// ----------------------------------------------------

const canvas = document.getElementById("game-canvas");
const ctx = canvas.getContext("2d");

// Render scales & coordinates
const SCALE_X = 55; // Pixels per unit
const PLAYER_X_RELATIVE = 0.5; // Player position in units (starts at 0.5 to look balanced)
const CANVAS_PLAYER_X = 60;   // Canvas X pixel for player left edge
const GROUND_Y = 210;         // Canvas Y pixel for the ground line
const PLAYER_HEIGHT = 40;
const PLAYER_WIDTH = 40;

// Game state cache
let state = null;
let socket = null;
let lastStatus = "RUNNING";

// Particle System
let particles = [];
let explosionParticles = [];

// Interpolation values for smooth visualization
let playerY = GROUND_Y - PLAYER_HEIGHT;
let targetPlayerY = GROUND_Y - PLAYER_HEIGHT;

// Audio context or sound synthesis (optional, let's stick to beautiful visual animations!)
let trackScrollOffset = 0;

// Connect to Server WebSocket
function connectWebSocket() {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws`;
    
    socket = new WebSocket(wsUrl);
    
    const badge = document.getElementById("conn-badge");
    const badgeText = document.getElementById("conn-text");
    
    socket.onopen = () => {
        badge.className = "connection-badge status-connected";
        badgeText.textContent = "Server Online";
        console.log("WebSocket Connected successfully.");
    };
    
    socket.onmessage = (event) => {
        const newState = JSON.parse(event.data);
        handleStateUpdate(newState);
    };
    
    socket.onclose = () => {
        badge.className = "connection-badge status-disconnected";
        badgeText.textContent = "Offline (Reconnecting...)";
        setTimeout(connectWebSocket, 1500); // Auto reconnect
    };
}

// Handle State updates from the backend WebSocket
function handleStateUpdate(newState) {
    const oldState = state;
    state = newState;
    
    // Update Stats Cards
    document.getElementById("survival-time-val").textContent = state.metrics.survival_time.toFixed(1);
    
    const groundRatio = Math.round(state.metrics.airtime_ratio * 100);
    // Ground time ratio is 100% minus the airtime ratio
    const groundTimePercentage = 100 - groundRatio;
    
    const ratioEl = document.getElementById("ground-ratio-val");
    ratioEl.textContent = groundTimePercentage;
    document.getElementById("ground-ratio-bar").style.width = `${groundTimePercentage}%`;
    
    document.getElementById("airtime-val").textContent = state.metrics.total_airtime.toFixed(1);
    document.getElementById("unnecessary-jumps-val").textContent = state.metrics.unnecessary_jumps;
    document.getElementById("total-jumps-val").textContent = state.metrics.jump_count;
    document.getElementById("episode-id-val").textContent = state.episode_id;
    document.getElementById("action-delay-val").textContent = Math.round(state.world.action_delay * 1000);
    
    // Game Status Badge
    const statusBadge = document.getElementById("game-status-text");
    statusBadge.textContent = state.game_status;
    if (state.game_status === "GAME_OVER") {
        statusBadge.className = "game-badge badge-gameover";
        document.getElementById("game-glow-effect").className = "card-glow game-glow neon-red-glow";
        
        // Spawn collision explosion once
        if (lastStatus === "RUNNING") {
            createExplosion(CANVAS_PLAYER_X + PLAYER_WIDTH / 2, playerY + PLAYER_HEIGHT / 2);
        }
    } else {
        statusBadge.className = "game-badge badge-running";
        document.getElementById("game-glow-effect").className = "card-glow game-glow";
    }
    lastStatus = state.game_status;
    
    // Player state text indicator
    const playerBadge = document.getElementById("player-state-badge");
    playerBadge.textContent = state.player.state;
    playerBadge.className = `state-txt ${state.player.state === "AIR" ? "text-air" : "text-ground"}`;
    
    // Update Target player Y for smooth lerp
    if (state.player.state === "AIR") {
        targetPlayerY = GROUND_Y - PLAYER_HEIGHT - 70; // Float 70px above ground
    } else {
        targetPlayerY = GROUND_Y - PLAYER_HEIGHT;
    }
    
    // Update Action Timeline Queue
    renderActionTimeline(state.action_queue);
    
    // Update Agent Brain terminal logs
    updateBrainTerminal(state.latest_agent_reasoning, state.timestamp);
}

// Render the action queue list as a beautiful visual timeline
function renderActionTimeline(queue) {
    const list = document.getElementById("action-timeline-list");
    list.innerHTML = "";
    
    if (!queue || queue.length === 0) {
        list.innerHTML = '<p class="empty-queue-msg">No actions currently queued</p>';
        return;
    }
    
    queue.forEach(item => {
        const itemEl = document.createElement("div");
        itemEl.className = "timeline-item";

        let actionClass = "action-noop";
        if (item.action === "PRESS") actionClass = "action-press";
        if (item.action === "RELEASE") actionClass = "action-release";

        const delayInMs = item.execute_in_ticks * 100;
        const atTime = (typeof item.at_time === "number") ? `t=${item.at_time.toFixed(2)}s` : "";

        itemEl.innerHTML = `
            <span class="item-action ${actionClass}">${item.action}</span>
            <div class="item-arrow"></div>
            <div class="item-delay">
                ${item.execute_in_ticks} <span>ticks (${delayInMs}ms) ${atTime}</span>
            </div>
        `;
        list.appendChild(itemEl);
    });
}

// Append new agent brain reasoning logs to the terminal
let lastReasonLog = "";
function updateBrainTerminal(reasonText, timestamp) {
    if (!reasonText || reasonText === lastReasonLog) return;
    lastReasonLog = reasonText;
    
    const terminal = document.getElementById("brain-terminal-log");
    
    // Create new line elements
    const timeLine = document.createElement("div");
    timeLine.className = "term-line timestamp";
    timeLine.textContent = `[t = ${timestamp.toFixed(1)}s] SYSTEM STATE UPDATED:`;
    
    const reasonLine = document.createElement("div");
    reasonLine.className = "term-line reasoning-line";
    reasonLine.textContent = reasonText;
    
    // Parse formatting if action triggers
    if (reasonText.includes("PRESS")) {
        reasonLine.classList.add("action-press-line");
    } else if (reasonText.includes("RELEASE")) {
        reasonLine.classList.add("action-release-line");
    } else if (reasonText.includes("COLLISION")) {
        reasonLine.classList.add("alert-line");
    }
    
    terminal.appendChild(timeLine);
    terminal.appendChild(reasonLine);
    
    // Auto scroll to bottom
    terminal.scrollTop = terminal.scrollHeight;
}

// Particle System Functions
function createTrailParticle(x, y, isAir) {
    particles.push({
        x: x,
        y: y,
        vx: -1.5 - Math.random() * 1.5,
        vy: isAir ? 0.3 - Math.random() * 0.6 : -0.2 - Math.random() * 0.8,
        size: 2 + Math.random() * 4,
        color: isAir ? "rgba(189, 0, 255, 0.4)" : "rgba(0, 242, 254, 0.35)",
        life: 1.0,
        decay: 0.04 + Math.random() * 0.04
    });
}

function createExplosion(x, y) {
    explosionParticles = [];
    for (let i = 0; i < 45; i++) {
        const angle = Math.random() * Math.PI * 2;
        const speed = 2 + Math.random() * 6;
        explosionParticles.push({
            x: x,
            y: y,
            vx: Math.cos(angle) * speed,
            vy: Math.sin(angle) * speed,
            size: 3 + Math.random() * 6,
            color: Math.random() > 0.3 ? "rgba(255, 8, 68, 0.8)" : "rgba(255, 94, 58, 0.8)",
            life: 1.0,
            decay: 0.015 + Math.random() * 0.02
        });
    }
}

// Main Canvas Animation Loop (60 FPS)
function draw() {
    // Clear Canvas
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    
    // 1. Draw Grid / Scrolling Track background
    if (state && state.game_status === "RUNNING") {
        trackScrollOffset = (trackScrollOffset + 3) % 40;
    }
    
    ctx.strokeStyle = "rgba(255, 255, 255, 0.02)";
    ctx.lineWidth = 1;
    for (let x = -trackScrollOffset; x < canvas.width; x += 40) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, GROUND_Y);
        ctx.stroke();
    }
    
    // 2. Draw Ground Line
    ctx.beginPath();
    ctx.moveTo(0, GROUND_Y);
    ctx.lineTo(canvas.width, GROUND_Y);
    ctx.strokeStyle = "rgba(255, 255, 255, 0.15)";
    ctx.lineWidth = 2;
    ctx.stroke();
    
    // Draw Ground glowing shadow
    ctx.shadowColor = "rgba(0, 242, 254, 0.1)";
    ctx.shadowBlur = 8;
    ctx.strokeStyle = "rgba(0, 242, 254, 0.08)";
    ctx.beginPath();
    ctx.moveTo(0, GROUND_Y + 1);
    ctx.lineTo(canvas.width, GROUND_Y + 1);
    ctx.stroke();
    ctx.shadowBlur = 0; // Reset
    
    if (state) {
        // Smoothly interpolate player Y
        playerY += (targetPlayerY - playerY) * 0.18;
        
        // Generate player trail particles
        if (state.game_status === "RUNNING") {
            const isAir = state.player.state === "AIR";
            createTrailParticle(
                CANVAS_PLAYER_X + 2, 
                playerY + PLAYER_HEIGHT - (isAir ? 20 : 5) - Math.random() * 8, 
                isAir
            );
        }
        
        // Draw Particles
        particles.forEach((p, idx) => {
            p.x += p.vx;
            p.y += p.vy;
            p.life -= p.decay;
            
            ctx.fillStyle = p.color;
            ctx.beginPath();
            ctx.arc(p.x, p.y, Math.max(0, p.size * p.life), 0, Math.PI * 2);
            ctx.fill();
        });
        particles = particles.filter(p => p.life > 0);
        
        // Draw Obstacles
        state.obstacles.forEach(obs => {
            // Map pos to screen X coordinate
            // Obstacle left boundary relative coordinate mapping
            const obsCanvasX = CANVAS_PLAYER_X + obs.position * SCALE_X;
            const obsCanvasWidth = obs.size * SCALE_X;
            const obsHeight = 35;
            const obsY = GROUND_Y - obsHeight;
            
            // Draw glowing obstacle
            ctx.shadowColor = varToColor("--neon-red");
            ctx.shadowBlur = state.game_status === "GAME_OVER" ? 15 : 8;
            ctx.fillStyle = "rgba(255, 8, 68, 0.85)";
            
            // Draw warning container box
            drawRoundedRect(ctx, obsCanvasX, obsY, obsCanvasWidth, obsHeight, 6);
            ctx.fill();
            
            // Draw hazard lines inside obstacle
            ctx.shadowBlur = 0; // reset
            ctx.strokeStyle = "#000000";
            ctx.lineWidth = 3;
            ctx.beginPath();
            for (let offset = 4; offset < obsCanvasWidth; offset += 12) {
                ctx.moveTo(obsCanvasX + offset, obsY + obsHeight - 2);
                ctx.lineTo(obsCanvasX + offset + 8, obsY + 2);
            }
            ctx.stroke();
            
            // Pulsing warning indicator above approaching obstacle
            if (state.game_status === "RUNNING") {
                const pulseScale = (Math.sin(Date.now() / 80) + 1.2) * 2.5;
                ctx.strokeStyle = "rgba(255, 8, 68, 0.4)";
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                ctx.arc(obsCanvasX + obsCanvasWidth / 2, obsY + obsHeight / 2, obsCanvasWidth / 2 + pulseScale, 0, Math.PI * 2);
                ctx.stroke();
            }
        });
        
        // Draw Player
        const playerIsAir = state.player.state === "AIR";
        ctx.shadowBlur = playerIsAir ? 18 : 8;
        ctx.shadowColor = playerIsAir ? varToColor("--neon-purple") : varToColor("--neon-cyan");
        
        // Gradient fill for player
        const gradient = ctx.createLinearGradient(CANVAS_PLAYER_X, playerY, CANVAS_PLAYER_X + PLAYER_WIDTH, playerY + PLAYER_HEIGHT);
        if (playerIsAir) {
            gradient.addColorStop(0, varToColor("--neon-purple"));
            gradient.addColorStop(1, varToColor("--neon-pink"));
        } else {
            gradient.addColorStop(0, varToColor("--neon-cyan"));
            gradient.addColorStop(1, varToColor("--neon-blue"));
        }
        
        ctx.fillStyle = gradient;
        drawRoundedRect(ctx, CANVAS_PLAYER_X, playerY, PLAYER_WIDTH, PLAYER_HEIGHT, 8);
        ctx.fill();
        
        // Inner detail ring for futuristic look
        ctx.shadowBlur = 0;
        ctx.strokeStyle = "rgba(255, 255, 255, 0.4)";
        ctx.lineWidth = 2;
        ctx.beginPath();
        drawRoundedRect(ctx, CANVAS_PLAYER_X + 6, playerY + 6, PLAYER_WIDTH - 12, PLAYER_HEIGHT - 12, 4);
        ctx.stroke();
        
        // Draw Game Over indicators overlaying the visualizer
        if (state.game_status === "GAME_OVER") {
            ctx.fillStyle = "rgba(0, 0, 0, 0.4)";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            
            ctx.fillStyle = varToColor("--neon-red");
            ctx.font = "800 24px 'Outfit', sans-serif";
            ctx.textAlign = "center";
            ctx.shadowBlur = 12;
            ctx.shadowColor = varToColor("--neon-red");
            ctx.fillText("COLLISION TERMINATION", canvas.width / 2, canvas.height / 2 - 10);
            
            ctx.fillStyle = "rgba(255, 255, 255, 0.6)";
            ctx.font = "500 13px 'Fira Code', monospace";
            ctx.shadowBlur = 0;
            ctx.fillText("Awaiting agent restart command...", canvas.width / 2, canvas.height / 2 + 20);
        }
    }
    
    // Draw explosion blast particles
    explosionParticles.forEach(p => {
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.05; // light gravity for blast
        p.life -= p.decay;
        
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, Math.max(0, p.size * p.life), 0, Math.PI * 2);
        ctx.fill();
    });
    explosionParticles = explosionParticles.filter(p => p.life > 0);
    
    requestAnimationFrame(draw);
}

// Utility to fetch CSS variables
function varToColor(varName) {
    return getComputedStyle(document.documentElement).getPropertyValue(varName).trim();
}

// Draw rounded rectangle path
function drawRoundedRect(ctx, x, y, width, height, radius) {
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + width - radius, y);
    ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
    ctx.lineTo(x + width, y + height - radius);
    ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
    ctx.lineTo(x + radius, y + height - radius);
    ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
}

// Trigger game restart via UI button
async function triggerRestart() {
    try {
        const response = await fetch("/api/restart", { method: "POST" });
        if (response.ok) {
            console.log("Game successfully restarted via API.");
            particles = [];
            explosionParticles = [];
        }
    } catch (e) {
        console.error("Error triggering restart: ", e);
    }
}

// Init UI Event Handlers
document.getElementById("btn-restart-ui").addEventListener("click", triggerRestart);

// Start
connectWebSocket();
requestAnimationFrame(draw);
console.log("Dino-Style UI visualizer loaded and active.");
