import asyncio
import json
import math
import os
import secrets
import string
import time
from pathlib import Path

from aiohttp import WSMsgType, web


ARENA_WIDTH = 800
ARENA_HEIGHT = 500
SPAWNS = [
    (100, 100), (700, 100), (100, 400), (700, 400),
    (300, 100), (500, 100), (100, 250), (300, 250),
    (500, 250), (700, 250), (300, 400), (500, 400),
]
MAX_PLAYERS = len(SPAWNS)
HEAL_LIMIT = 3
EFFECT_DURATION = 0.6
CHARGE_TIME = 2
SLIME_RADIUS = 22
BALL_RADIUS = 8
SLIMES = {
    "bubble": {"name": "Bubblegum", "color": "#e879d8", "specials": ["Shield", "Splash"]},
    "ember": {"name": "Ember", "color": "#f07842", "specials": ["Hot Shot", "Fire Ring"]},
    "frost": {"name": "Frostbite", "color": "#56aee8", "specials": ["Ice Ball", "Heal"]},
    "knight": {"name": "Knight Slime", "color": "#8f8dad", "specials": ["Bow Shot", "Knight Shield"]},
    "master": {"name": "Slime Ball Master", "color": "#55bd85", "specials": ["Rapid Fire", "Charged Ball"]},
}


def new_room_code():
    return "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))


def new_player(player_id, name, slime_id, spawn):
    return {
        "id": player_id,
        "name": name,
        "slime": slime_id,
        "x": spawn[0],
        "y": spawn[1],
        "hp": 100,
        "dx": 0,
        "dy": 0,
        "facing_x": -1 if spawn[0] > ARENA_WIDTH / 2 else 1,
        "facing_y": 0,
        "shield_until": 0,
        "shield_x": 0,
        "shield_y": 0,
        "slash_until": 0,
        "slash_x": 0,
        "slash_y": 0,
        "slow_until": 0,
        "attack_ready": 0,
        "special_ready": [0, 0],
        "heals_used": 0,
        "effect": None,
        "charge_started": None,
        "rapid_remaining": 0,
        "rapid_next": 0,
        "ws": None,
    }


def player_view(player, now):
    effect = player["effect"]
    return {
        "id": player["id"],
        "name": player["name"],
        "slime": player["slime"],
        "x": round(player["x"], 1),
        "y": round(player["y"], 1),
        "hp": player["hp"],
        "shielded": player["shield_until"] > now,
        "shield_x": player["shield_x"],
        "shield_y": player["shield_y"],
        "slashing": player["slash_until"] > now,
        "slash_x": player["slash_x"],
        "slash_y": player["slash_y"],
        "facing_x": player["facing_x"],
        "facing_y": player["facing_y"],
        "chargeProgress": (
            min(1, max(0, (now - player["charge_started"]) / CHARGE_TIME))
            if player["charge_started"] is not None and player["hp"] > 0 else None
        ),
        "attackCooldown": max(0, player["attack_ready"] - now),
        "specialCooldowns": [max(0, ready - now) for ready in player["special_ready"]],
        "healsLeft": HEAL_LIMIT - player["heals_used"],
        "effect": {
            "kind": effect["kind"],
            "x": effect["x"],
            "y": effect["y"],
            "progress": 1 - (effect["until"] - now) / EFFECT_DURATION,
        } if effect and effect["until"] > now else None,
    }


def room_state(room):
    now = time.monotonic()
    return {
        "type": "state",
        "phase": room["phase"],
        "winner": room["winner"],
        "maxPlayers": MAX_PLAYERS,
        "players": [player_view(player, now) for player in room["players"].values()],
        "projectiles": [
            {
                "x": round(ball["x"], 1),
                "y": round(ball["y"], 1),
                "color": ball["color"],
                "kind": ball.get("kind", "ball"),
                "dx": ball["dx"],
                "dy": ball["dy"],
                "radius": ball.get("radius", BALL_RADIUS),
            }
            for ball in room["projectiles"]
        ],
    }


async def send_error(ws, message):
    await ws.send_str(json.dumps({"type": "error", "message": message}))


async def broadcast(room):
    message = json.dumps(room_state(room))
    for player in list(room["players"].values()):
        ws = player["ws"]
        if ws is not None and not ws.closed:
            try:
                await ws.send_str(message)
            except (ConnectionResetError, RuntimeError):
                continue


def damage_player(player, damage, now, source_x, source_y):
    if player["hp"] <= 0:
        return
    if player["shield_until"] > now:
        if player["slime"] == "bubble":
            return
        if player["slime"] == "knight":
            direction = source_x * player["shield_x"] + source_y * player["shield_y"]
            if direction > 0:
                damage *= 0.3
    player["hp"] = max(0, round(player["hp"] - damage, 2))


def fire_slime_ball(room, player, damage=5, radius=BALL_RADIUS):
    room["projectiles"].append({
        "x": player["x"],
        "y": player["y"],
        "dx": player["facing_x"],
        "dy": player["facing_y"],
        "owner": player["id"],
        "damage": damage,
        "speed": 300,
        "color": SLIMES[player["slime"]]["color"],
        "slow": 0,
        "radius": radius,
    })


def attack(room, player, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or player["attack_ready"] > now:
        return
    player["attack_ready"] = now + 0.6
    if player["slime"] == "knight":
        player["slash_until"] = now + 0.25
        player["slash_x"] = player["facing_x"]
        player["slash_y"] = player["facing_y"]
        for target in room["players"].values():
            if target["id"] == player["id"] or target["hp"] <= 0:
                continue
            dx = target["x"] - player["x"]
            dy = target["y"] - player["y"]
            distance = math.hypot(dx, dy)
            facing = dx * player["facing_x"] + dy * player["facing_y"]
            if distance <= 70 and (distance == 0 or facing >= distance / math.sqrt(2)):
                damage_player(target, 7, now, -dx, -dy)
        finish_if_one_left(room)
    else:
        fire_slime_ball(room, player)


def finish_if_one_left(room):
    alive = [player for player in room["players"].values() if player["hp"] > 0]
    if room["phase"] == "playing" and len(alive) <= 1:
        room["phase"] = "finished"
        room["winner"] = alive[0]["name"] if alive else "Nobody"
        for player in room["players"].values():
            player["charge_started"] = None
            player["rapid_remaining"] = 0


def use_special(room, player, slot, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or slot not in (1, 2):
        return
    if player["special_ready"][slot - 1] > now:
        return

    slime_id = player["slime"]
    if slime_id == "frost" and slot == 2 and player["heals_used"] >= HEAL_LIMIT:
        return
    if slime_id == "master" and slot == 2:
        if player["charge_started"] is None:
            player["charge_started"] = now
        return
    cooldown = 8
    if slime_id == "bubble" and slot == 1:
        player["shield_until"] = now + 3
    elif slime_id == "bubble" and slot == 2:
        player["effect"] = {"kind": "splash", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        for target in room["players"].values():
            distance = math.hypot(target["x"] - player["x"], target["y"] - player["y"])
            if target["id"] != player["id"] and distance <= 105:
                damage_player(target, 15, now, player["x"] - target["x"], player["y"] - target["y"])
    elif slime_id == "ember" and slot == 1:
        room["projectiles"].append({
            "x": player["x"],
            "y": player["y"],
            "dx": player["facing_x"],
            "dy": player["facing_y"],
            "owner": player["id"],
            "damage": 20,
            "speed": 350,
            "color": "#ff7a32",
            "slow": 0,
        })
    elif slime_id == "ember" and slot == 2:
        player["effect"] = {"kind": "fire", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        for target in room["players"].values():
            distance = math.hypot(target["x"] - player["x"], target["y"] - player["y"])
            if target["id"] != player["id"] and distance <= 115:
                damage_player(target, 15, now, player["x"] - target["x"], player["y"] - target["y"])
    elif slime_id == "frost" and slot == 1:
        room["projectiles"].append({
            "x": player["x"],
            "y": player["y"],
            "dx": player["facing_x"],
            "dy": player["facing_y"],
            "owner": player["id"],
            "damage": 10,
            "speed": 300,
            "color": "#63d9ff",
            "slow": 3,
        })
    elif slime_id == "frost" and slot == 2:
        player["hp"] = min(100, player["hp"] + 20)
        player["heals_used"] += 1
        cooldown = 12
    elif slime_id == "knight" and slot == 1:
        room["projectiles"].append({
            "x": player["x"],
            "y": player["y"],
            "dx": player["facing_x"],
            "dy": player["facing_y"],
            "owner": player["id"],
            "damage": 10,
            "speed": 350,
            "color": "#745236",
            "slow": 0,
            "kind": "arrow",
        })
    elif slime_id == "knight" and slot == 2:
        player["shield_until"] = now + 2
        player["shield_x"] = player["facing_x"]
        player["shield_y"] = player["facing_y"]
    elif slime_id == "master" and slot == 1:
        player["rapid_remaining"] = 6
        player["rapid_next"] = now
        update_rapid_fire(room, player, now)
        cooldown = 12

    player["special_ready"][slot - 1] = now + cooldown
    finish_if_one_left(room)


def update_rapid_fire(room, player, now):
    if room["phase"] != "playing" or player["hp"] <= 0:
        player["rapid_remaining"] = 0
        return
    while player["rapid_remaining"] > 0 and player["rapid_next"] <= now:
        fire_slime_ball(room, player)
        player["rapid_remaining"] -= 1
        player["rapid_next"] += 0.15


def release_charge(room, player, now):
    started = player["charge_started"]
    if player["slime"] != "master" or started is None:
        return
    player["charge_started"] = None
    if room["phase"] != "playing" or player["hp"] <= 0:
        return
    progress = min(1, max(0, (now - started) / CHARGE_TIME))
    radius = BALL_RADIUS + (SLIME_RADIUS * 1.7 - BALL_RADIUS) * progress
    fire_slime_ball(room, player, damage=round(5 + 10 * progress, 2), radius=radius)
    player["special_ready"][1] = now + 8


async def websocket_handler(request):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024)
    await ws.prepare(request)
    room = None
    player_id = secrets.token_hex(4)

    async for message in ws:
        if message.type != WSMsgType.TEXT:
            continue
        try:
            data = json.loads(message.data)
        except json.JSONDecodeError:
            await send_error(ws, "That message was not valid game data.")
            continue
        if not isinstance(data, dict):
            await send_error(ws, "That message was not valid game data.")
            continue

        if room is None:
            if data.get("type") != "join":
                await send_error(ws, "Create or join a room first.")
                continue

            create = data.get("create") is True
            room_code = str(data.get("room", "")).strip().upper()
            slime_id = data.get("slime")
            if slime_id not in SLIMES:
                await send_error(ws, "Choose one of the available slimes.")
                continue

            if create:
                room_code = new_room_code()
                while room_code in request.app["rooms"]:
                    room_code = new_room_code()
                room = {
                    "players": {},
                    "projectiles": [],
                    "phase": "waiting",
                    "winner": None,
                }
                request.app["rooms"][room_code] = room
            else:
                room = request.app["rooms"].get(room_code)
                if room is None:
                    await send_error(ws, "Room not found. Check the code with your friend.")
                    room = None
                    continue
                if room["phase"] == "finished":
                    await send_error(ws, "That battle is over. Create a new room to play again.")
                    room = None
                    continue

            if len(room["players"]) >= MAX_PLAYERS:
                await send_error(ws, f"That room already has {MAX_PLAYERS} players.")
                room = None
                continue

            used_names = {player["name"] for player in room["players"].values()}
            number = next(index for index in range(1, MAX_PLAYERS + 1) if "Slime " + str(index) not in used_names)
            player = new_player(player_id, "Slime " + str(number), slime_id, SPAWNS[number - 1])
            player["spawn_index"] = number - 1
            player["ws"] = ws
            room["players"][player_id] = player
            await ws.send_str(json.dumps({"type": "joined", "room": room_code, "playerId": player_id}))
            if len(room["players"]) >= 2:
                room["phase"] = "playing"
            continue

        player = room["players"].get(player_id)
        if player is None:
            continue

        if data.get("type") == "move" and room["phase"] in ("waiting", "playing") and player["hp"] > 0:
            dx = data.get("dx", 0)
            dy = data.get("dy", 0)
            if not isinstance(dx, (int, float)) or not isinstance(dy, (int, float)):
                continue
            if not math.isfinite(dx) or not math.isfinite(dy):
                continue
            dx = max(-1, min(1, dx))
            dy = max(-1, min(1, dy))
            length = math.hypot(dx, dy)
            if length > 1:
                dx /= length
                dy /= length
            player["dx"] = dx
            player["dy"] = dy
            if dx != 0 or dy != 0:
                player["facing_x"] = dx
                player["facing_y"] = dy
        elif data.get("type") == "attack" and room["phase"] == "playing":
            attack(room, player, time.monotonic())
        elif data.get("type") == "special":
            use_special(room, player, data.get("slot"), time.monotonic())
        elif data.get("type") == "release_charge":
            release_charge(room, player, time.monotonic())
        elif data.get("type") == "restart" and room["phase"] == "finished":
            if len(room["players"]) >= 2:
                room["projectiles"] = []
                room["winner"] = None
                room["phase"] = "playing"
                for current in room["players"].values():
                    ws_connection = current["ws"]
                    current.update(new_player(
                        current["id"],
                        current["name"],
                        current["slime"],
                        SPAWNS[current["spawn_index"]],
                    ))
                    current["ws"] = ws_connection

    if room is not None:
        room["players"].pop(player_id, None)
        finish_if_one_left(room)
        if not room["players"]:
            for room_code, current_room in list(request.app["rooms"].items()):
                if current_room is room:
                    del request.app["rooms"][room_code]
                    break
    return ws


async def game_loop(app):
    previous = time.monotonic()
    while True:
        now = time.monotonic()
        delta = min(now - previous, 0.1)
        previous = now

        for room in list(app["rooms"].values()):
            if room["phase"] in ("waiting", "playing"):
                for player in room["players"].values():
                    if player["hp"] <= 0:
                        continue
                    speed = 80 if player["slow_until"] > now else 160
                    player["x"] = max(25, min(ARENA_WIDTH - 25, player["x"] + player["dx"] * speed * delta))
                    player["y"] = max(25, min(ARENA_HEIGHT - 25, player["y"] + player["dy"] * speed * delta))

            if room["phase"] == "playing":
                for player in room["players"].values():
                    update_rapid_fire(room, player, now)
                    if player["hp"] <= 0:
                        player["charge_started"] = None
                remaining = []
                for ball in room["projectiles"]:
                    ball["x"] += ball["dx"] * ball["speed"] * delta
                    ball["y"] += ball["dy"] * ball["speed"] * delta
                    hit = None
                    for target in room["players"].values():
                        if target["id"] == ball["owner"] or target["hp"] <= 0:
                            continue
                        hit_radius = 27 if ball.get("radius", BALL_RADIUS) == BALL_RADIUS else SLIME_RADIUS + ball["radius"]
                        if math.hypot(target["x"] - ball["x"], target["y"] - ball["y"]) <= hit_radius:
                            hit = target
                            break
                    if hit is not None:
                        damage_player(hit, ball["damage"], now, -ball["dx"], -ball["dy"])
                        if ball["slow"] > 0 and hit["hp"] > 0:
                            hit["slow_until"] = now + ball["slow"]
                    elif 0 <= ball["x"] <= ARENA_WIDTH and 0 <= ball["y"] <= ARENA_HEIGHT:
                        remaining.append(ball)
                room["projectiles"] = remaining
                finish_if_one_left(room)

            await broadcast(room)
        await asyncio.sleep(0.05)


async def start_background_tasks(app):
    app["game_task"] = asyncio.create_task(game_loop(app))


async def cleanup_background_tasks(app):
    app["game_task"].cancel()
    try:
        await app["game_task"]
    except asyncio.CancelledError:
        pass


async def index_handler(_request):
    return web.FileResponse(Path(__file__).with_name("slime-battle.html"))


def create_app():
    app = web.Application()
    app["rooms"] = {}
    app.router.add_get("/", index_handler)
    app.router.add_get("/ws", websocket_handler)
    app.on_startup.append(start_background_tasks)
    app.on_cleanup.append(cleanup_background_tasks)
    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print(f"Slime Showdown server: open http://localhost:{port}")
    print(f"For friends on the same Wi-Fi, share this computer's local IP address and port {port}.")
    web.run_app(create_app(), host="0.0.0.0", port=port)
