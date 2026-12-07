import asyncio
import json
import logging
import math
import os
import re
import secrets
import string
import time
from pathlib import Path

from aiohttp import WSMsgType, web
from better_profanity import profanity


logger = logging.getLogger(__name__)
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
ZONE_RADIUS = 100
WALL_HALF_THICKNESS = 3
WALL_CHARGES = 2
TICK_INTERVAL = 1 / 30
SLIMES = {
    "bubble": {"name": "Bubblegum", "color": "#e879d8", "specials": ["Shield", "Splash"]},
    "ember": {"name": "Ember", "color": "#f07842", "specials": ["Hot Shot", "Fire Ring"]},
    "frost": {"name": "Frostbite", "color": "#56aee8", "specials": ["Ice Ball", "Heal"]},
    "knight": {"name": "Knight Slime", "color": "#8f8dad", "specials": ["Bow Shot", "Knight Shield"]},
    "master": {"name": "Slime Ball Master", "color": "#55bd85", "specials": ["Rapid Fire", "Charged Ball"]},
    "zone": {"name": "Zone", "color": "#a265d6", "specials": ["Wall", "Damage Zone"]},
    "tank": {"name": "Tank", "color": "#b0804d", "specials": ["Ram"]},
}


def new_room_code():
    return "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))


def validate_player_name(value):
    if not isinstance(value, str):
        return None, "Enter a valid player name."
    name = re.sub(r" +", " ", value.strip())
    if not name:
        return "", None
    if not re.fullmatch(r"[A-Za-z0-9 _-]{2,16}", name) or not re.search(r"[A-Za-z0-9]", name):
        return None, "Names must be 2–16 characters using letters, numbers, spaces, hyphens, or underscores."
    compact = re.sub(r"[ _-]", "", name)
    if (
        profanity.contains_profanity(name)
        or profanity.contains_profanity(compact)
        or any(
            profanity.contains_profanity(compact[start:end])
            for start in range(len(compact))
            for end in range(start + 4, len(compact) + 1)
        )
    ):
        return None, "That name may be inappropriate. Please choose another."
    return name, None


def new_player(player_id, name, slime_id, spawn):
    max_hp = 200 if slime_id == "tank" else 100
    return {
        "id": player_id,
        "name": name,
        "slime": slime_id,
        "x": spawn[0],
        "y": spawn[1],
        "hp": max_hp,
        "max_hp": max_hp,
        "team": None,
        "spectator": False,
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
        "wall_charges": WALL_CHARGES,
        "effect": None,
        "charge_started": None,
        "rapid_remaining": 0,
        "rapid_next": 0,
        "ram_until": 0,
        "ram_hits": set(),
        "ws": None,
    }


def available_wall_charges(player, now):
    if player["wall_charges"] == 0 and player["special_ready"][0] <= now:
        return WALL_CHARGES
    return player["wall_charges"]


def cooldown_view(ready, now):
    remaining = max(0, ready - now)
    return max(0.01, round(remaining, 2)) if remaining else 0


def player_view(player, now):
    effect = player["effect"]
    return {
        "id": player["id"],
        "name": player["name"],
        "slime": player["slime"],
        "x": round(player["x"], 1),
        "y": round(player["y"], 1),
        "hp": player["hp"],
        "maxHp": player["max_hp"],
        "team": player["team"],
        "spectator": player["spectator"],
        "shielded": player["shield_until"] > now,
        "shield_x": round(player["shield_x"], 3),
        "shield_y": round(player["shield_y"], 3),
        "slashing": player["slash_until"] > now,
        "ramming": player["ram_until"] > now and player["hp"] > 0,
        "slash_x": round(player["slash_x"], 3),
        "slash_y": round(player["slash_y"], 3),
        "facing_x": round(player["facing_x"], 3),
        "facing_y": round(player["facing_y"], 3),
        "chargeProgress": (
            round(min(1, max(0, (now - player["charge_started"]) / CHARGE_TIME)), 3)
            if player["charge_started"] is not None and player["hp"] > 0 else None
        ),
        "attackCooldown": cooldown_view(player["attack_ready"], now),
        "specialCooldowns": [cooldown_view(ready, now) for ready in player["special_ready"]],
        "healsLeft": HEAL_LIMIT - player["heals_used"],
        "wallCharges": available_wall_charges(player, now),
        "effect": {
            "kind": effect["kind"],
            "x": round(effect["x"], 1),
            "y": round(effect["y"], 1),
            "progress": round(1 - (effect["until"] - now) / EFFECT_DURATION, 3),
        } if effect and effect["until"] > now else None,
    }


def room_state(room):
    now = time.monotonic()
    return {
        "type": "state",
        "phase": room["phase"],
        "winner": room["winner"],
        "maxPlayers": MAX_PLAYERS,
        "teamCount": room.get("teamCount", 0),
        "hostId": room.get("hostId"),
        "players": [player_view(player, now) for player in room["players"].values()],
        "walls": [
            {key: round(wall[key], 1) for key in ("x1", "y1", "x2", "y2")}
            for wall in room.get("walls", []) if wall["until"] > now
        ],
        "zones": [
            {"x": round(zone["x"], 1), "y": round(zone["y"], 1), "radius": ZONE_RADIUS}
            for zone in room.get("zones", []) if zone["until"] > now
        ],
        "projectiles": [
            {
                "x": round(ball["x"], 1),
                "y": round(ball["y"], 1),
                "color": ball["color"],
                "kind": ball.get("kind", "ball"),
                "dx": round(ball["dx"], 3),
                "dy": round(ball["dy"], 3),
                "radius": round(ball.get("radius", BALL_RADIUS), 1),
            }
            for ball in room["projectiles"]
        ],
    }


async def send_error(ws, message):
    await ws.send_str(json.dumps({"type": "error", "message": message}))


async def send_notice(ws, message):
    await ws.send_str(json.dumps({"type": "notice", "message": message}))


async def send_latest_states(player):
    ws = player["ws"]
    while player.get("pending_state") is not None and not ws.closed:
        message = player["pending_state"]
        player["pending_state"] = None
        try:
            await ws.send_str(message)
        except (ConnectionResetError, RuntimeError) as error:
            logger.warning("Could not send game state to player %s: %s", player["id"], error)
            await ws.close()
            return


async def broadcast(room):
    message = json.dumps(room_state(room), separators=(",", ":"))
    for player in list(room["players"].values()):
        ws = player["ws"]
        if ws is not None and not ws.closed:
            player["pending_state"] = message
            task = player.get("state_send_task")
            if task is None or task.done():
                player["state_send_task"] = asyncio.create_task(send_latest_states(player))


def damage_player(player, damage, now, source_x, source_y):
    if player["hp"] <= 0:
        return
    if player["slime"] == "tank" and player["ram_until"] > now:
        damage *= 2
    if player["shield_until"] > now:
        if player["slime"] == "bubble":
            return
        if player["slime"] == "knight":
            direction = source_x * player["shield_x"] + source_y * player["shield_y"]
            if direction > 0:
                damage *= 0.3
    player["hp"] = max(0, round(player["hp"] - damage, 2))


def is_ally(room, owner_id, owner_team, target):
    return target["id"] == owner_id or (
        room.get("teamCount", 0) > 0
        and owner_team is not None
        and target["team"] == owner_team
    )


def fire_slime_ball(room, player, damage=5, radius=BALL_RADIUS):
    room["projectiles"].append({
        "x": player["x"],
        "y": player["y"],
        "dx": player["facing_x"],
        "dy": player["facing_y"],
        "owner": player["id"],
        "team": player["team"],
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
    if player["slime"] == "zone":
        player["effect"] = {"kind": "zone-hit", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        for target in room["players"].values():
            if not is_ally(room, player["id"], player["team"], target) and math.hypot(target["x"] - player["x"], target["y"] - player["y"]) <= 65:
                damage_player(target, 3, now, player["x"] - target["x"], player["y"] - target["y"])
        finish_if_one_left(room)
    elif player["slime"] in ("knight", "tank"):
        player["slash_until"] = now + 0.25
        player["slash_x"] = player["facing_x"]
        player["slash_y"] = player["facing_y"]
        for target in room["players"].values():
            if is_ally(room, player["id"], player["team"], target) or target["hp"] <= 0:
                continue
            dx = target["x"] - player["x"]
            dy = target["y"] - player["y"]
            distance = math.hypot(dx, dy)
            facing = dx * player["facing_x"] + dy * player["facing_y"]
            reach = 70 if player["slime"] == "knight" else 55
            if distance <= reach and (distance == 0 or facing >= distance / math.sqrt(2)):
                damage_player(target, 7 if player["slime"] == "knight" else 5, now, -dx, -dy)
        finish_if_one_left(room)
    else:
        fire_slime_ball(room, player)


def finish_if_one_left(room):
    alive = [player for player in room["players"].values() if player["hp"] > 0]
    teams_alive = {player["team"] for player in alive}
    finished = len(teams_alive) <= 1 if room.get("teamCount", 0) else len(alive) <= 1
    if room["phase"] == "playing" and finished:
        room["phase"] = "finished"
        if not alive:
            room["winner"] = "Nobody"
        elif room.get("teamCount", 0):
            room["winner"] = f"Team {alive[0]['team']}"
        else:
            room["winner"] = alive[0]["name"]
        for player in room["players"].values():
            player["charge_started"] = None
            player["rapid_remaining"] = 0
            player["ram_until"] = 0


def use_special(room, player, slot, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or slot not in (1, 2):
        return
    if player["special_ready"][slot - 1] > now:
        return

    slime_id = player["slime"]
    if slime_id == "tank" and slot != 1:
        return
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
            if not is_ally(room, player["id"], player["team"], target) and distance <= 105:
                damage_player(target, 15, now, player["x"] - target["x"], player["y"] - target["y"])
    elif slime_id == "ember" and slot == 1:
        room["projectiles"].append({
            "x": player["x"],
            "y": player["y"],
            "dx": player["facing_x"],
            "dy": player["facing_y"],
            "owner": player["id"],
            "team": player["team"],
            "damage": 10,
            "speed": 350,
            "color": "#ff7a32",
            "slow": 0,
        })
    elif slime_id == "ember" and slot == 2:
        player["effect"] = {"kind": "fire", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        for target in room["players"].values():
            distance = math.hypot(target["x"] - player["x"], target["y"] - player["y"])
            if not is_ally(room, player["id"], player["team"], target) and distance <= 115:
                damage_player(target, 15, now, player["x"] - target["x"], player["y"] - target["y"])
        cooldown = 12
    elif slime_id == "frost" and slot == 1:
        room["projectiles"].append({
            "x": player["x"],
            "y": player["y"],
            "dx": player["facing_x"],
            "dy": player["facing_y"],
            "owner": player["id"],
            "team": player["team"],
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
            "team": player["team"],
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
    elif slime_id == "zone" and slot == 1:
        x = player["x"] + player["facing_x"] * 50
        y = player["y"] + player["facing_y"] * 50
        perpendicular_x = -player["facing_y"] * 60
        perpendicular_y = player["facing_x"] * 60
        room["walls"].append({
            "owner": player["id"],
            "team": player["team"],
            "x1": x - perpendicular_x, "y1": y - perpendicular_y,
            "x2": x + perpendicular_x, "y2": y + perpendicular_y,
            "until": now + 3,
        })
        player["wall_charges"] = available_wall_charges(player, now) - 1
        cooldown = 12 if player["wall_charges"] == 0 else 0
    elif slime_id == "zone" and slot == 2:
        room["zones"].append({
            "owner": player["id"], "team": player["team"], "x": player["x"], "y": player["y"],
            "until": now + 5, "next_damage": {},
        })
    elif slime_id == "tank" and slot == 1:
        player["ram_until"] = now + 3
        player["ram_hits"].clear()
        cooldown = 15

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


def point_segment_distance(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    fraction = max(0, min(1, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length_squared))
    return math.hypot(point[0] - start[0] - fraction * dx, point[1] - start[1] - fraction * dy)


def segment_distance(a, b, c, d):
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    cross = rx * sy - ry * sx
    if cross != 0:
        qx, qy = c[0] - a[0], c[1] - a[1]
        t = (qx * sy - qy * sx) / cross
        u = (qx * ry - qy * rx) / cross
        if 0 <= t <= 1 and 0 <= u <= 1:
            return 0
    return min(
        point_segment_distance(a, c, d), point_segment_distance(b, c, d),
        point_segment_distance(c, a, b), point_segment_distance(d, a, b),
    )


def blocked_by_wall(room, owner, start, end, radius, now, allow_escape=False, owner_team=None):
    for wall in room["walls"]:
        if wall["until"] <= now or wall["owner"] == owner:
            continue
        if room.get("teamCount", 0) and owner_team is not None and owner_team == wall.get("team"):
            continue
        wall_start = (wall["x1"], wall["y1"])
        wall_end = (wall["x2"], wall["y2"])
        limit = radius + WALL_HALF_THICKNESS
        start_distance = point_segment_distance(start, wall_start, wall_end)
        if allow_escape and start_distance < limit:
            if point_segment_distance(end, wall_start, wall_end) >= start_distance:
                continue
            return True
        if segment_distance(start, end, wall_start, wall_end) < limit:
            return True
    return False


def move_player(room, player, dx, dy, now):
    start_position = (player["x"], player["y"])
    for axis, delta, maximum in (("x", dx, ARENA_WIDTH), ("y", dy, ARENA_HEIGHT)):
        start = (player["x"], player["y"])
        value = max(25, min(maximum - 25, player[axis] + delta))
        end = (value, player["y"]) if axis == "x" else (player["x"], value)
        if not blocked_by_wall(room, player["id"], start, end, SLIME_RADIUS, now, allow_escape=True, owner_team=player["team"]):
            player[axis] = value

    end_position = (player["x"], player["y"])
    for other in room["players"].values():
        if player["id"] in other["ram_hits"] and math.hypot(
            player["x"] - other["x"], player["y"] - other["y"]
        ) > SLIME_RADIUS * 2:
            other["ram_hits"].discard(player["id"])

    player["ram_hits"].intersection_update(
        target["id"] for target in room["players"].values()
        if math.hypot(start_position[0] - target["x"], start_position[1] - target["y"]) <= SLIME_RADIUS * 2
    )
    if room["phase"] != "playing" or player["hp"] <= 0 or player["ram_until"] <= now or start_position == end_position:
        return
    dx, dy = end_position[0] - start_position[0], end_position[1] - start_position[1]
    for target in room["players"].values():
        if target["hp"] <= 0 or target["id"] in player["ram_hits"] or is_ally(room, player["id"], player["team"], target):
            continue
        target_position = (target["x"], target["y"])
        towards = (target["x"] - start_position[0]) * dx + (target["y"] - start_position[1]) * dy
        if towards > 0 and point_segment_distance(target_position, start_position, end_position) <= SLIME_RADIUS * 2:
            player["ram_hits"].add(target["id"])
            damage_player(target, 10, now, start_position[0] - target["x"], start_position[1] - target["y"])
    player["ram_hits"].intersection_update(
        target["id"] for target in room["players"].values()
        if math.hypot(end_position[0] - target["x"], end_position[1] - target["y"]) <= SLIME_RADIUS * 2
    )
    finish_if_one_left(room)


def player_speed(player, now):
    speed = 80 if player["slow_until"] > now else 160
    if player["slime"] == "tank":
        speed *= 0.75
    return speed * 2 if player["ram_until"] > now else speed


def update_zones(room, now):
    room["zones"] = [zone for zone in room["zones"] if zone["until"] > now]
    for zone in room["zones"]:
        inside = set()
        for player in room["players"].values():
            if is_ally(room, zone["owner"], zone["team"], player) or player["hp"] <= 0:
                continue
            if math.hypot(player["x"] - zone["x"], player["y"] - zone["y"]) > ZONE_RADIUS:
                continue
            inside.add(player["id"])
            next_damage = zone["next_damage"].setdefault(player["id"], now + 0.5)
            if now >= next_damage:
                damage_player(player, 5, now, zone["x"] - player["x"], zone["y"] - player["y"])
                zone["next_damage"][player["id"]] = now + 0.5
        zone["next_damage"] = {key: value for key, value in zone["next_damage"].items() if key in inside}
    finish_if_one_left(room)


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

            name, name_error = validate_player_name(data.get("name", ""))
            if name_error:
                await send_error(ws, name_error)
                continue

            if create:
                team_count = data.get("teamCount", 0)
                if type(team_count) is not int or team_count not in (0, 2, 3, 4):
                    await send_error(ws, "Choose normal mode or 2, 3, or 4 teams.")
                    continue
                room_code = new_room_code()
                while room_code in request.app["rooms"]:
                    room_code = new_room_code()
                room = {
                    "players": {},
                    "projectiles": [],
                    "walls": [],
                    "zones": [],
                    "phase": "waiting",
                    "winner": None,
                    "teamCount": team_count,
                    "hostId": player_id,
                }
                request.app["rooms"][room_code] = room
            else:
                room = request.app["rooms"].get(room_code)
                if room is None:
                    await send_error(ws, "Room not found. Check the code with your friend.")
                    room = None
                    continue
            if len(room["players"]) >= MAX_PLAYERS:
                await send_error(ws, f"That room already has {MAX_PLAYERS} players.")
                room = None
                continue

            used_names = {player["name"].casefold() for player in room["players"].values()}
            if not name:
                name = next(
                    "Slime " + str(index) for index in range(1, MAX_PLAYERS + 1)
                    if ("Slime " + str(index)).casefold() not in used_names
                )
            elif name.casefold() in used_names:
                await send_error(ws, "That name is already in this room. Please choose another.")
                room = None
                continue
            used_spawns = {player["spawn_index"] for player in room["players"].values()}
            spawn_index = next(index for index in range(MAX_PLAYERS) if index not in used_spawns)
            player = new_player(player_id, name, slime_id, SPAWNS[spawn_index])
            if room["phase"] != "waiting":
                player["hp"] = 0
                player["spectator"] = True
            player["spawn_index"] = spawn_index
            player["ws"] = ws
            room["players"][player_id] = player
            await ws.send_str(json.dumps({"type": "joined", "room": room_code, "playerId": player_id}))
            if room["teamCount"] == 0 and room["phase"] == "waiting" and len(room["players"]) >= 2:
                room["phase"] = "playing"
            continue

        player = room["players"].get(player_id)
        if player is None:
            continue

        if data.get("type") == "select_team":
            team = data.get("team")
            if not room["teamCount"] or type(team) is not int or not 1 <= team <= room["teamCount"]:
                await send_notice(ws, "Choose an available team.")
            elif room["phase"] == "playing" and not player["spectator"]:
                await send_notice(ws, "You can change teams before the next battle.")
            else:
                player["team"] = team
        elif data.get("type") == "start":
            if room["teamCount"] == 0 or room["phase"] != "waiting" or player_id != room["hostId"]:
                await send_notice(ws, "Only the host can start a team battle from the lobby.")
            elif any(current["team"] is None for current in room["players"].values()):
                await send_notice(ws, "Everyone needs to choose a team first.")
            elif len({current["team"] for current in room["players"].values()}) < 2:
                await send_notice(ws, "Choose at least two different teams before starting.")
            else:
                room["phase"] = "playing"
        elif data.get("type") == "move" and room["phase"] in ("waiting", "playing") and player["hp"] > 0:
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
            if room["teamCount"] and player_id != room["hostId"]:
                await send_notice(ws, "Only the host can set up the next team battle.")
            elif len(room["players"]) >= 2:
                room["projectiles"] = []
                room["walls"] = []
                room["zones"] = []
                room["winner"] = None
                room["phase"] = "waiting" if room["teamCount"] else "playing"
                for current in room["players"].values():
                    ws_connection = current["ws"]
                    team = current["team"]
                    current.update(new_player(
                        current["id"],
                        current["name"],
                        current["slime"],
                        SPAWNS[current["spawn_index"]],
                    ))
                    current["ws"] = ws_connection
                    current["team"] = team
            else:
                await send_notice(ws, "At least two players are needed for another battle.")

    if room is not None:
        player = room["players"].pop(player_id, None)
        if player is not None:
            task = player.get("state_send_task")
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if player_id == room["hostId"] and room["players"]:
            room["hostId"] = next(iter(room["players"]))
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
            room["walls"] = [wall for wall in room["walls"] if wall["until"] > now]
            if room["phase"] in ("waiting", "playing"):
                for player in room["players"].values():
                    if player["hp"] <= 0:
                        continue
                    speed = player_speed(player, now)
                    move_player(room, player, player["dx"] * speed * delta, player["dy"] * speed * delta, now)
                    if room["phase"] == "finished":
                        break

            if room["phase"] == "playing":
                update_zones(room, now)

            if room["phase"] == "playing":
                for player in room["players"].values():
                    update_rapid_fire(room, player, now)
                    if player["hp"] <= 0:
                        player["charge_started"] = None
                remaining = []
                for ball in room["projectiles"]:
                    start = (ball["x"], ball["y"])
                    ball["x"] += ball["dx"] * ball["speed"] * delta
                    ball["y"] += ball["dy"] * ball["speed"] * delta
                    if blocked_by_wall(room, ball["owner"], start, (ball["x"], ball["y"]), ball.get("radius", BALL_RADIUS), now, owner_team=ball["team"]):
                        continue
                    hit = None
                    for target in room["players"].values():
                        if is_ally(room, ball["owner"], ball["team"], target) or target["hp"] <= 0:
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
        await asyncio.sleep(max(0, TICK_INTERVAL - (time.monotonic() - now)))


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
