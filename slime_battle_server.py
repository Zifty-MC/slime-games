import asyncio
import json
import logging
import math
import os
import random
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
BOSS_ARENA_SCALE = 1.5
MAPS = {
    "meadow": {"name": "Meadow", "floor": "#eaf5e9", "wall": "#738b6e", "segments": []},
    "ruins": {"name": "Ruins", "floor": "#f0e8d8", "wall": "#8f7965", "segments": [
        (200, 80, 200, 170), (600, 80, 600, 170),
        (200, 330, 200, 420), (600, 330, 600, 420),
    ]},
    "crossroads": {"name": "Crossroads", "floor": "#e6eef7", "wall": "#617b9a", "segments": [
        (400, 55, 400, 170), (400, 330, 400, 445),
        (200, 250, 245, 250), (555, 250, 600, 250),
    ]},
    "garden": {"name": "Garden", "floor": "#e5f3ea", "wall": "#4c8b69", "segments": [
        (200, 175, 340, 175), (460, 175, 600, 175),
        (200, 325, 340, 325), (460, 325, 600, 325),
    ]},
}


def arena_scale(room):
    return BOSS_ARENA_SCALE if room.get("mode") == "juggernaut" else 1


def arena_size(room):
    scale = arena_scale(room)
    return ARENA_WIDTH * scale, ARENA_HEIGHT * scale


def spawn_point(room, index):
    scale = arena_scale(room)
    return SPAWNS[index][0] * scale, SPAWNS[index][1] * scale


def map_obstacles(room):
    scale = arena_scale(room)
    segments = MAPS[room.get("map_id", "meadow")]["segments"]
    return [
        {"x1": x1 * scale, "y1": y1 * scale, "x2": x2 * scale, "y2": y2 * scale}
        for x1, y1, x2, y2 in segments
    ]


HEAL_LIMIT = 3
EFFECT_DURATION = 0.6
CHARGE_TIME = 2
SLIME_RADIUS = 22
BALL_RADIUS = 8
ZONE_RADIUS = 100
WALL_HALF_THICKNESS = 3
WALL_CHARGES = 2
TICK_INTERVAL = 1 / 30
PUBLIC_BOT_WAIT = 5
PUBLIC_BOT_REMOVAL_WAIT = 20
PUBLIC_BOT_REACTION_INTERVAL = 0.35
PUBLIC_BOT_DODGE_LOOKAHEAD = 0.45
PUBLIC_RESTART_WAIT = 5
PUBLIC_BOTS = 2
SLIMES = {
    "bubble": {"name": "Bubblegum", "color": "#e879d8", "specials": ["Shield", "Splash"]},
    "ember": {"name": "Ember", "color": "#f07842", "specials": ["Hot Shot", "Fire Ring"]},
    "frost": {"name": "Frostbite", "color": "#56aee8", "specials": ["Ice Ball", "Heal"]},
    "knight": {"name": "Knight Slime", "color": "#8f8dad", "specials": ["Dash", "Knight Shield"]},
    "master": {"name": "Slime Ball Master", "color": "#55bd85", "specials": ["Rapid Fire", "Charged Ball"]},
    "zone": {"name": "Zone", "color": "#a265d6", "specials": ["Wall", "Damage Zone"]},
    "tank": {"name": "Tank", "color": "#b0804d", "specials": ["Ram"]},
    "ninja": {"name": "Ninja", "color": "#3b4256", "specials": ["Smoke Cloud", "Kunai Wave"]},
    "sniper": {"name": "Sniper", "color": "#c9a227", "specials": ["Scope"]},
    "forest": {"name": "Forest", "color": "#558b46", "specials": ["Wood Thorns", "Mark of the Wild"]},
    "water": {"name": "Water", "color": "#399acb", "specials": ["Tsunami Wave", "Rain Shower"]},
    "shadow": {"name": "Shadow Weaver", "color": "#514665", "specials": ["Shadow Stealer", "Shadow Minion", "Shadow Ally"]},
    "slingshot": {"name": "Slingshot", "color": "#d99b59", "specials": ["Slingshot", "Rock Slingshot"]},
    "coal": {"name": "Coal", "color": "#55565b", "specials": ["Toxic Smoke", "Flaming Coals"]},
    "demolition": {"name": "Demolition", "color": "#cb6245", "specials": ["Dynamite", "C4"]},
}
BOSSES = {
    "juggernaut": {
        "name": "Juggernaut", "color": "#c4453f", "hp": 400,
        "specials": ["Fly", "Shockwave Punch", "Laser Eyes"],
    },
    "king": {
        "name": "King", "color": "#d4a72c", "hp": 500,
        "specials": ["Minion Summon", "Sword Rain", "Judgement of the King"],
    },
    "reaper": {
        "name": "Reaper", "color": "#554260", "hp": 300,
        "specials": ["Scythe Swing", "Rise of the Dead", "Life Leech"],
    },
}
SLIME_COLORS = {
    **{key: value["color"] for key, value in SLIMES.items()},
    **{key: value["color"] for key, value in BOSSES.items()},
    "minion": "#9bbf3a",
}
NINJA_SPEED = 1.4
BALL_SPEED = 300
SNIPER_BALL_SPEED = BALL_SPEED * 3
SNIPER_BALL_DAMAGE = 2
SNIPER_ATTACK_COOLDOWN = 1
SNIPER_SHOT_SPEED = BALL_SPEED * 4
SNIPER_SHOT_DAMAGE = 20
SNIPER_SCOPE_COOLDOWN = 8
SNIPER_AIM_TURN_RATE = 1.6
SMOKE_TIME = 2
SMOKE_COOLDOWN = 12
KUNAI_COUNT = 5
KUNAI_SPREAD = math.radians(15)
KUNAI_DAMAGE = 3
KUNAI_COOLDOWN = 10
MAX_HP = {"ninja": 80, "tank": 200, "juggernaut": 400, "king": 500, "reaper": 300, "minion": 25}
SLASH_STATS = {"knight": (70, 9), "tank": (55, 5), "juggernaut": (70, 8), "king": (75, 8)}
FOLLOWING_SLASHERS = ("knight", "juggernaut", "king")
BOSS_TEAM = 1
HERO_TEAM = 2
BOSS_PICK_TIME = 15
FLY_TIME = 1.5
FLY_SPEED = 500
FLY_TURN_RATE = 1.2
FLY_DAMAGE = 30
LASER_TIME = 3
LASER_LENGTH = 900
LASER_HIT_DISTANCE = SLIME_RADIUS + 10
RAIN_RADIUS = 140
RAIN_WARNING = 2
RAIN_SWORDS = 10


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


def new_player(player_id, name, slime_id, spawn, arena_width=ARENA_WIDTH):
    max_hp = MAX_HP.get(slime_id, 100)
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
        "facing_x": -1 if spawn[0] > arena_width / 2 else 1,
        "facing_y": 0,
        "shield_until": 0,
        "shield_x": 0,
        "shield_y": 0,
        "slash_until": 0,
        "slash_x": 0,
        "slash_y": 0,
        "slash_hits": set(),
        "slow_until": 0,
        "attack_ready": 0,
        "bot_next_reaction": 0,
        "special_ready": [0, 0, 0] if slime_id in BOSSES or slime_id == "shadow" else [0, 0],
        "heals_used": 0,
        "wall_charges": WALL_CHARGES,
        "effect": None,
        "charge_started": None,
        "rapid_remaining": 0,
        "rapid_next": 0,
        "dash_until": 0,
        "dash_x": 0,
        "dash_y": 0,
        "ram_until": 0,
        "invisible_until": 0,
        "scoped": False,
        "ram_hits": set(),
        "fly_until": 0,
        "fly_x": 1,
        "fly_y": 0,
        "fly_hits": set(),
        "laser_until": 0,
        "laser_next": 0,
        "laser_ticks": 0,
        "wild_until": 0,
        "shadows": 0,
        "shadow_held": False,
        "shadow_next": 0,
        "ability_charge_slot": None,
        "ability_charge_started": None,
        "burn_until": 0,
        "burn_next": 0,
        "burn_owner": None,
        "burn_team": None,
        "scythe_until": 0,
        "scythe_hits": set(),
        "launch_until": 0,
        "launch_x": 0,
        "launch_y": 0,
        "launch_speed": 0,
        "launch_bounces": 0,
        "launch_hits": set(),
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
    view = {
        "id": player["id"],
        "name": player["name"],
        "slime": player["slime"],
        "x": round(player["x"], 1),
        "y": round(player["y"], 1),
        "hp": player["hp"],
        "maxHp": player["max_hp"],
        "team": player["team"],
        "spectator": player["spectator"],
        "isBot": player.get("bot", False),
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
    if player.get("minion"):
        view["isMinion"] = True
    if player["invisible_until"] > now and player["hp"] > 0:
        view["invisible"] = True
    if player["scoped"] and player["hp"] > 0:
        view["scoped"] = True
    if player["wild_until"] > now and player["hp"] > 0:
        view["wild"] = True
    if player["slime"] == "shadow":
        view["shadows"] = player["shadows"]
        view["shadowBeam"] = player["shadow_held"] and player["hp"] > 0
    if player["ability_charge_started"] is not None:
        view["abilityCharge"] = min(1, max(0, (now - player["ability_charge_started"]) / 2))
        view["abilityChargeSlot"] = player["ability_charge_slot"]
    if player["scythe_until"] > now:
        view["scytheProgress"] = 1 - (player["scythe_until"] - now) / 2
    if player["burn_until"] > now and player["hp"] > 0:
        view["burning"] = True
    if player["fly_until"] > now and player["hp"] > 0:
        view["flying"] = True
    if player["laser_until"] > now and player["hp"] > 0:
        view["laser"] = True
    return view


def hazard_view(hazard, now):
    landed = now >= hazard["land"]
    if landed:
        progress = (now - hazard["land"]) / max(1e-6, hazard["until"] - hazard["land"])
    else:
        progress = (now - hazard["start"]) / max(1e-6, hazard["land"] - hazard["start"])
    view = {
        "kind": hazard["kind"],
        "x": round(hazard["x"], 1),
        "y": round(hazard["y"], 1),
        "radius": hazard["radius"],
        "progress": round(min(1, max(0, progress)), 3),
        "landed": landed,
    }
    if "throw_until" in hazard and now < hazard["throw_until"]:
        fraction = max(0, min(1, (now - hazard["start"]) / (hazard["throw_until"] - hazard["start"])))
        view["x"] = round(hazard["from_x"] + (hazard["x"] - hazard["from_x"]) * fraction, 1)
        view["y"] = round(hazard["from_y"] + (hazard["y"] - hazard["from_y"]) * fraction, 1)
    return view


def room_state(room):
    now = time.monotonic()
    map_id = room.get("map_id", "meadow")
    state = {
        "type": "state",
        "public": room.get("public", False),
        "phase": room["phase"],
        "winner": room["winner"],
        "maxPlayers": MAX_PLAYERS,
        "teamCount": room.get("teamCount", 0),
        "hostId": room.get("hostId"),
        "map": {"id": map_id, "name": MAPS[map_id]["name"], "floor": MAPS[map_id]["floor"],
                "wall": MAPS[map_id]["wall"], "obstacles": map_obstacles(room)},
        "players": [player_view(player, now) for player in room["players"].values()],
        "walls": [
            {key: round(wall[key], 1) for key in ("x1", "y1", "x2", "y2")}
            for wall in room.get("walls", []) if wall["until"] > now
        ],
        "zones": [
            {"x": round(zone["x"], 1), "y": round(zone["y"], 1),
             "radius": zone.get("radius", ZONE_RADIUS), "kind": zone.get("kind", "zone")}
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
    if room.get("mode") == "juggernaut":
        state["mode"] = "juggernaut"
        state["arenaWidth"], state["arenaHeight"] = arena_size(room)
        state["bossId"] = room.get("boss_id")
        if room["phase"] == "boss_pick":
            state["bossPickSeconds"] = max(0, math.ceil(room["boss_pick_until"] - now))
    if room["phase"] == "finished" and not room.get("public"):
        state["restartVoters"] = sorted(room.get("restart_votes", ()))
        state["restartNeeded"] = votes_needed(room)
    if room["phase"] == "finished":
        state["mapChoices"] = [{"id": key, "name": value["name"]} for key, value in MAPS.items()]
        state["mapVotes"] = room.get("map_votes", {}).copy()
    hazards = [hazard_view(hazard, now) for hazard in room.get("hazards", [])]
    if hazards:
        state["hazards"] = hazards
    return state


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
    player["invisible_until"] = 0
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


def uses_teams(room):
    return room.get("teamCount", 0) > 0 or room.get("mode") == "juggernaut"


def is_ally(room, owner_id, owner_team, target):
    owner = room["players"].get(owner_id)
    owner_root = owner.get("owner", owner_id) if owner else owner_id
    target_root = target.get("owner", target["id"])
    return target_root == owner_root or (
        uses_teams(room)
        and owner_team is not None
        and target["team"] == owner_team
    )


def fire_slime_ball(room, player, damage=5, radius=BALL_RADIUS, speed=BALL_SPEED):
    room["projectiles"].append({
        "x": player["x"],
        "y": player["y"],
        "dx": player["facing_x"],
        "dy": player["facing_y"],
        "owner": player["id"],
        "team": player["team"],
        "damage": damage,
        "speed": speed,
        "color": SLIME_COLORS[player["slime"]],
        "slow": 0,
        "radius": radius,
    })


def update_slash(room, player, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or player["slash_until"] <= now:
        return
    reach, damage = SLASH_STATS.get(player["slime"], (55, 5))
    if player["slime"] == "forest" and player["wild_until"] > now:
        damage *= 1.7
    for target in room["players"].values():
        if target["id"] in player["slash_hits"] or is_ally(room, player["id"], player["team"], target) or target["hp"] <= 0:
            continue
        dx = target["x"] - player["x"]
        dy = target["y"] - player["y"]
        distance = math.hypot(dx, dy)
        facing = dx * player["slash_x"] + dy * player["slash_y"]
        if distance <= reach and (distance == 0 or facing >= distance / math.sqrt(2)):
            player["slash_hits"].add(target["id"])
            damage_player(target, damage, now, -dx, -dy)
    finish_if_one_left(room)


def start_shadow_steal(player, now):
    if not player["shadow_held"]:
        player["shadow_held"] = True
        player["shadow_next"] = max(player["shadow_next"], now)


def attack(room, player, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or player["attack_ready"] > now:
        return
    if player["slime"] == "shadow":
        start_shadow_steal(player, now)
        return
    minion = player["slime"] == "minion"
    sniper = player["slime"] == "sniper"
    player["attack_ready"] = now + (1 if minion else SNIPER_ATTACK_COOLDOWN if sniper else 0.6)
    if sniper:
        if player["scoped"]:
            player["scoped"] = False
            player["special_ready"][0] = now + SNIPER_SCOPE_COOLDOWN
            fire_slime_ball(room, player, damage=SNIPER_SHOT_DAMAGE, speed=SNIPER_SHOT_SPEED)
        else:
            fire_slime_ball(room, player, damage=SNIPER_BALL_DAMAGE, speed=SNIPER_BALL_SPEED)
    elif player["slime"] == "zone":
        player["effect"] = {"kind": "zone-hit", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        for target in room["players"].values():
            if not is_ally(room, player["id"], player["team"], target) and math.hypot(target["x"] - player["x"], target["y"] - player["y"]) <= 65:
                damage_player(target, 3, now, player["x"] - target["x"], player["y"] - target["y"])
        finish_if_one_left(room)
    elif player["slime"] == "forest" and player["wild_until"] > now:
        player["slash_until"] = now + 0.25
        player["slash_x"], player["slash_y"] = unit_facing(player)
        player["slash_hits"].clear()
        update_slash(room, player, now)
    elif player["slime"] in SLASH_STATS:
        player["slash_until"] = now + 0.25
        player["slash_x"] = player["facing_x"]
        player["slash_y"] = player["facing_y"]
        player["slash_hits"].clear()
        update_slash(room, player, now)
    else:
        damage = player.get("pellet_damage", 10) if minion else 5
        fire_slime_ball(room, player, damage=damage)
        if player["slime"] == "forest":
            room["projectiles"][-1]["kind"] = "branch"
        elif player["slime"] == "water":
            room["projectiles"][-1]["kind"] = "droplet"
        elif player["slime"] == "demolition":
            room["projectiles"][-1].update({"kind": "explosive_ball", "damage": 7, "speed": 200})


def finish_if_one_left(room):
    if room["phase"] != "playing":
        return
    alive = [player for player in room["players"].values() if player["hp"] > 0 and not player.get("minion")]
    if room.get("mode") == "juggernaut":
        boss = room["players"].get(room.get("boss_id"))
        boss_alive = boss is not None and boss["hp"] > 0
        heroes_alive = any(player["team"] == HERO_TEAM and not player.get("minion") for player in alive)
        finished = not boss_alive or not heroes_alive
        if not boss_alive:
            winner = "Heroes" if heroes_alive else "Nobody"
        else:
            winner = boss["name"]
    else:
        teams_alive = {player["team"] for player in alive}
        finished = len(teams_alive) <= 1 if room.get("teamCount", 0) else len(alive) <= 1
        if not alive:
            winner = "Nobody"
        elif room.get("teamCount", 0):
            winner = f"Team {alive[0]['team']}"
        else:
            winner = alive[0]["name"]
    if finished:
        room["phase"] = "finished"
        room["winner"] = winner
        room["hazards"] = []
        for player in room["players"].values():
            player["charge_started"] = None
            player["rapid_remaining"] = 0
            player["dash_until"] = 0
            player["ram_until"] = 0
            player["invisible_until"] = 0
            player["scoped"] = False
            player["fly_until"] = 0
            player["laser_until"] = 0
            player["laser_ticks"] = 0
            if player.get("minion"):
                player["hp"] = 0


def unit_facing(player):
    length = math.hypot(player["facing_x"], player["facing_y"])
    if length == 0:
        return 1, 0
    return player["facing_x"] / length, player["facing_y"] / length


def add_hazard(room, kind, x, y, radius, start, land, until, damage=0, owner=None, team=None):
    room.setdefault("hazards", []).append({
        "kind": kind, "x": x, "y": y, "radius": radius, "start": start, "land": land,
        "until": until, "damage": damage, "owner": owner, "team": team, "applied": False,
    })


def update_hazards(room, now):
    hazards = room.get("hazards")
    if not hazards:
        return
    for hazard in hazards:
        if hazard["applied"] or not hazard["damage"] or now < hazard["land"]:
            continue
        hazard["applied"] = True
        for target in room["players"].values():
            if (
                target["hp"] > 0
                and not is_ally(room, hazard["owner"], hazard["team"], target)
                and math.hypot(target["x"] - hazard["x"], target["y"] - hazard["y"]) <= hazard["radius"]
            ):
                damage_player(target, hazard["damage"], now, 0, 0)
    room["hazards"] = [hazard for hazard in hazards if hazard["until"] > now]
    finish_if_one_left(room)


def fire_weapon(room, player, angle, kind, damage, speed, radius, color):
    room["projectiles"].append({
        "x": player["x"], "y": player["y"], "dx": math.cos(angle), "dy": math.sin(angle),
        "owner": player["id"], "team": player["team"], "damage": damage, "speed": speed,
        "color": color, "slow": 0, "radius": radius, "kind": kind,
    })


def shockwave_punch(room, player, now):
    fx, fy = unit_facing(player)
    player["effect"] = {"kind": "punch", "x": player["x"] + fx * 40, "y": player["y"] + fy * 40, "until": now + EFFECT_DURATION}
    punched = set()
    for target in room["players"].values():
        if target["hp"] <= 0 or is_ally(room, player["id"], player["team"], target):
            continue
        dx, dy = target["x"] - player["x"], target["y"] - player["y"]
        distance = math.hypot(dx, dy)
        if distance <= 75 and (distance == 0 or dx * fx + dy * fy >= distance / math.sqrt(2)):
            punched.add(target["id"])
            damage_player(target, 30, now, -dx, -dy)
    room["projectiles"].append({
        "x": player["x"] + fx * 30, "y": player["y"] + fy * 30, "dx": fx, "dy": fy,
        "owner": player["id"], "team": player["team"], "damage": 15, "speed": 320,
        "color": "#ff9f43", "slow": 0, "radius": 30, "kind": "shockwave",
        "pierce": True, "hit_ids": punched,
    })


def summon_minions(room, player):
    for minion_id in [key for key, other in room["players"].items() if other.get("minion") and other["owner"] == player["id"]]:
        del room["players"][minion_id]
    fx, fy = unit_facing(player)
    width, height = arena_size(room)
    for side in (-1, 1):
        minion_id = "minion-" + secrets.token_hex(4)
        x = max(25, min(width - 25, player["x"] + fx * 45 - fy * 45 * side))
        y = max(25, min(height - 25, player["y"] + fy * 45 + fx * 45 * side))
        minion = new_player(minion_id, "Minion", "minion", (x, y))
        minion.update({"bot": True, "minion": True, "owner": player["id"], "team": player["team"], "spawn_index": None})
        room["players"][minion_id] = minion


def summon_allies(room, player, count, hp, random_slimes=False, pellet_damage=10, speed=1):
    fx, fy = unit_facing(player)
    width, height = arena_size(room)
    choices = [key for key in SLIMES if key != "shadow"]
    for index in range(count):
        angle = math.atan2(fy, fx) + 2 * math.pi * index / count
        x = max(25, min(width - 25, player["x"] + math.cos(angle) * 55))
        y = max(25, min(height - 25, player["y"] + math.sin(angle) * 55))
        slime = random.choice(choices) if random_slimes else "minion"
        ally_id = "minion-" + secrets.token_hex(8)
        ally = new_player(ally_id, "Ally", slime, (x, y))
        ally.update({"bot": True, "minion": True, "owner": player["id"], "team": player["team"],
                     "spawn_index": None, "hp": hp, "max_hp": hp,
                     "pellet_damage": pellet_damage, "summon_speed": speed})
        room["players"][ally_id] = ally


def start_sword_rain(room, player, now):
    add_hazard(room, "warn", player["x"], player["y"], RAIN_RADIUS, now, now + RAIN_WARNING, now + RAIN_WARNING)
    for index in range(RAIN_SWORDS):
        angle = random.uniform(0, 2 * math.pi)
        distance = RAIN_RADIUS * math.sqrt(random.random())
        land = now + RAIN_WARNING + index * 0.1
        add_hazard(
            room, "sword", player["x"] + math.cos(angle) * distance, player["y"] + math.sin(angle) * distance,
            32, land - 0.35, land, land + 0.4, random.randint(25, 30), player["id"], player["team"],
        )


def judgement_of_the_king(room, player, now):
    for index in range(8):
        angle = index * math.pi / 4
        fire_weapon(room, player, angle, "arrow", 10, 400, BALL_RADIUS, "#c9a227")
        fire_weapon(room, player, angle + math.pi / 8, "spear", 15, 300, 10, "#8a5a2b")
    for index in range(4):
        angle = math.pi / 4 + index * math.pi / 2
        add_hazard(
            room, "slam", player["x"] + math.cos(angle) * 120, player["y"] + math.sin(angle) * 120,
            80, now, now + 0.8, now + 1.2, 25, player["id"], player["team"],
        )


def update_laser(room, player, now):
    if player["laser_ticks"] <= 0:
        return
    if room["phase"] != "playing" or player["hp"] <= 0:
        player["laser_ticks"] = 0
        player["laser_until"] = 0
        return
    while player["laser_ticks"] > 0 and player["laser_next"] <= now:
        fx, fy = unit_facing(player)
        start = (player["x"], player["y"])
        end = (start[0] + fx * LASER_LENGTH, start[1] + fy * LASER_LENGTH)
        for target in room["players"].values():
            if (
                target["hp"] > 0
                and not is_ally(room, player["id"], player["team"], target)
                and point_segment_distance((target["x"], target["y"]), start, end) <= LASER_HIT_DISTANCE + body_radius(target) - SLIME_RADIUS
            ):
                damage_player(target, 10, now, -fx, -fy)
        player["laser_ticks"] -= 1
        player["laser_next"] += 1
    finish_if_one_left(room)


def fly_step(room, player, now, delta):
    heading = math.atan2(player["fly_y"], player["fly_x"])
    if player["dx"] or player["dy"]:
        difference = (math.atan2(player["dy"], player["dx"]) - heading + math.pi) % (2 * math.pi) - math.pi
        turn = FLY_TURN_RATE * delta
        heading += max(-turn, min(turn, difference))
    player["fly_x"], player["fly_y"] = math.cos(heading), math.sin(heading)
    player["facing_x"], player["facing_y"] = player["fly_x"], player["fly_y"]
    start = (player["x"], player["y"])
    move_player(room, player, player["fly_x"] * FLY_SPEED * delta, player["fly_y"] * FLY_SPEED * delta, now)
    end = (player["x"], player["y"])
    for target in room["players"].values():
        if (
            target["hp"] > 0
            and target["id"] not in player["fly_hits"]
            and not is_ally(room, player["id"], player["team"], target)
            and point_segment_distance((target["x"], target["y"]), start, end) <= body_radius(player) + body_radius(target)
        ):
            player["fly_hits"].add(target["id"])
            damage_player(target, FLY_DAMAGE, now, start[0] - target["x"], start[1] - target["y"])
    finish_if_one_left(room)


def use_special(room, player, slot, now):
    if room["phase"] != "playing" or player["hp"] <= 0 or slot not in (1, 2, 3):
        return
    if slot > len(player["special_ready"]) or player["special_ready"][slot - 1] > now:
        return

    slime_id = player["slime"]
    if slime_id == "tank" and slot != 1:
        return
    if (slime_id == "slingshot" and slot in (1, 2)) or (slime_id == "reaper" and slot == 2):
        if player["ability_charge_started"] is None:
            player["ability_charge_started"] = now
            player["ability_charge_slot"] = slot
            player["dx"] = player["dy"] = 0
        return
    if slime_id == "shadow" and slot == 1:
        start_shadow_steal(player, now)
        return
    if slime_id == "shadow" and slot in (2, 3) and player["shadows"] < (7 if slot == 2 else 20):
        return
    if slime_id == "frost" and slot == 2 and player["heals_used"] >= HEAL_LIMIT:
        return
    if slime_id == "master" and slot == 2:
        if player["charge_started"] is None:
            player["charge_started"] = now
        return
    cooldown = 8
    if slime_id == "juggernaut" and slot == 1:
        player["fly_until"] = now + FLY_TIME
        player["fly_x"], player["fly_y"] = unit_facing(player)
        player["fly_hits"].clear()
        cooldown = 10
    elif slime_id == "juggernaut" and slot == 2:
        shockwave_punch(room, player, now)
        cooldown = 10
    elif slime_id == "juggernaut" and slot == 3:
        player["laser_until"] = now + LASER_TIME
        player["laser_next"] = now + 1
        player["laser_ticks"] = LASER_TIME
        cooldown = 14
    elif slime_id == "king" and slot == 1:
        summon_minions(room, player)
        cooldown = 15
    elif slime_id == "king" and slot == 2:
        start_sword_rain(room, player, now)
        cooldown = 12
    elif slime_id == "king" and slot == 3:
        judgement_of_the_king(room, player, now)
        cooldown = 20
    elif slime_id == "reaper" and slot == 1:
        player["scythe_until"] = now + 2
        player["scythe_previous"] = -0.001
        player["scythe_hits"].clear()
        cooldown = 10
    elif slime_id == "reaper" and slot == 3:
        targets = [target for target in room["players"].values()
                   if target["hp"] > 0 and not is_ally(room, player["id"], player["team"], target)
                   and math.hypot(target["x"] - player["x"], target["y"] - player["y"]) <= 160]
        if not targets:
            return
        target = min(targets, key=lambda target: math.hypot(target["x"] - player["x"], target["y"] - player["y"]))
        old_hp = target["hp"]
        damage_player(target, old_hp * 0.2, now, player["x"] - target["x"], player["y"] - target["y"])
        player["hp"] = round(player["hp"] + old_hp - target["hp"], 2)
        player["effect"] = {"kind": "leech", "x": target["x"], "y": target["y"], "until": now + EFFECT_DURATION}
        cooldown = 15
    elif slime_id == "forest" and slot == 1:
        damage = 4 * (1.7 if player["wild_until"] > now else 1)
        for direction in range(8):
            for spread in (-0.12, 0, 0.12):
                fire_weapon(room, player, direction * math.pi / 4 + spread, "thorn", damage, 340, 5, "#765032")
    elif slime_id == "forest" and slot == 2:
        player["wild_until"] = now + 7
        cooldown = 23
    elif slime_id == "water" and slot == 1:
        fx, fy = unit_facing(player)
        fire_weapon(room, player, math.atan2(fy, fx), "tsunami", 15, 320, 30, "#3fa9df")
        room["projectiles"][-1].update({"pierce": True, "hit_ids": set(), "push": 80})
        cooldown = 15
    elif slime_id == "water" and slot == 2:
        room["zones"].append({"owner": player["id"], "team": player["team"], "x": player["x"], "y": player["y"],
                              "until": now + 10, "next_damage": {}, "kind": "rain", "radius": 140,
                              "damage": 5, "interval": 0.5})
        cooldown = 20
    elif slime_id == "shadow" and slot in (2, 3):
        cost = 7 if slot == 2 else 20
        player["shadows"] -= cost
        summon_allies(room, player, 1, 25 if slot == 2 else 40, random_slimes=slot == 3, pellet_damage=5)
        cooldown = 1
    elif slime_id == "coal" and slot == 1:
        room["zones"].append({"owner": player["id"], "team": player["team"], "x": player["x"], "y": player["y"],
                              "until": now + 5, "next_damage": {}, "kind": "toxic", "radius": 100,
                              "damage": 3, "interval": 0.3})
        cooldown = 12
    elif slime_id == "coal" and slot == 2:
        fx, fy = unit_facing(player)
        for offset in (-0.2, 0, 0.2):
            fire_weapon(room, player, math.atan2(fy, fx) + offset, "coal", 5, 350, 8, "#ec7135")
            room["projectiles"][-1]["burn"] = True
    elif slime_id == "demolition" and slot == 1:
        fx, fy = unit_facing(player)
        width, height = arena_size(room)
        x = max(25, min(width - 25, player["x"] + fx * 110))
        y = max(25, min(height - 25, player["y"] + fy * 110))
        add_hazard(room, "dynamite", x, y,
                   80, now, now + 2, now + 2.4, 15, player["id"], player["team"])
        room["hazards"][-1].update({"from_x": player["x"], "from_y": player["y"], "throw_until": now + 0.5})
        cooldown = 10
    elif slime_id == "demolition" and slot == 2:
        existing = next((hazard for hazard in room.get("hazards", [])
                         if hazard["kind"] == "c4" and hazard["owner"] == player["id"]), None)
        if existing:
            existing.update({"land": now, "until": now + 0.4, "damage": 20})
            cooldown = 15
        else:
            add_hazard(room, "c4", player["x"], player["y"], 90, now, now + 86400, now + 86400,
                       0, player["id"], player["team"])
            cooldown = 0
    elif slime_id == "bubble" and slot == 1:
        player["shield_until"] = now + 3
        cooldown = 14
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
        player["dash_until"] = now + 1
        player["dash_x"] = player["facing_x"]
        player["dash_y"] = player["facing_y"]
        cooldown = 5
    elif slime_id == "knight" and slot == 2:
        player["shield_until"] = now + 6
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
    elif slime_id == "sniper" and slot == 1:
        if player["scoped"]:
            player["scoped"] = False
            cooldown = 1
        else:
            player["scoped"] = True
            player["dx"] = player["dy"] = 0
            cooldown = 1
    elif slime_id == "ninja" and slot == 1:
        player["invisible_until"] = now + SMOKE_TIME
        player["effect"] = {"kind": "smoke", "x": player["x"], "y": player["y"], "until": now + EFFECT_DURATION}
        cooldown = SMOKE_COOLDOWN
    elif slime_id == "ninja" and slot == 2:
        fx, fy = unit_facing(player)
        center = math.atan2(fy, fx)
        for index in range(KUNAI_COUNT):
            angle = center + (index - (KUNAI_COUNT - 1) / 2) * KUNAI_SPREAD
            fire_weapon(room, player, angle, "kunai", KUNAI_DAMAGE, 450, 6, "#3b4256")
        cooldown = KUNAI_COOLDOWN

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


def release_ability(room, player, now):
    started = player["ability_charge_started"]
    slot = player["ability_charge_slot"]
    player["ability_charge_started"] = None
    player["ability_charge_slot"] = None
    if started is None or room["phase"] != "playing" or player["hp"] <= 0:
        return
    held = max(0, now - started)
    if player["slime"] == "reaper" and slot == 2:
        if held >= 1:
            summon_allies(room, player, 2, 30, random_slimes=True)
        else:
            summon_allies(room, player, 3, 25, speed=2)
        player["special_ready"][1] = now + 15
    elif player["slime"] == "slingshot" and slot in (1, 2):
        progress = min(1, held / 2)
        fx, fy = unit_facing(player)
        if slot == 1:
            player.update({"launch_until": now + 5, "launch_x": fx, "launch_y": fy,
                           "launch_speed": 500 + 400 * progress, "launch_bounces": 1 + int(progress * 3),
                           "launch_hits": set()})
        else:
            fire_weapon(room, player, math.atan2(fy, fx), "rock", 20, 600 + 400 * progress, 10, "#746b60")
            room["projectiles"][-1].update({"bounces": 2, "hit_ids": set(), "expires": now + 5})
        player["special_ready"][slot - 1] = now + 10


def update_shadow(room, player, now):
    if not player["shadow_held"] or player["hp"] <= 0 or player["shadow_next"] > now:
        return
    fx, fy = unit_facing(player)
    start = (player["x"], player["y"])
    end = (start[0] + fx * 400, start[1] + fy * 400)
    if any(target["hp"] > 0 and not is_ally(room, player["id"], player["team"], target)
           and point_segment_distance((target["x"], target["y"]), start, end) <= body_radius(target) + 8
           for target in room["players"].values()):
        player["shadows"] += 1
        player["shadow_next"] = now + 1


def update_scythe(room, player, now):
    if player["scythe_until"] <= 0 or player["hp"] <= 0:
        return
    progress = min(1, max(0, 1 - (player["scythe_until"] - now) / 2))
    angle = progress * 4 * math.pi
    previous = player["scythe_previous"]
    for target in room["players"].values():
        if target["hp"] <= 0 or is_ally(room, player["id"], player["team"], target):
            continue
        dx, dy = target["x"] - player["x"], target["y"] - player["y"]
        if math.hypot(dx, dy) > 85 + body_radius(target):
            continue
        target_angle = math.atan2(dy, dx) % (2 * math.pi)
        for turn in (0, 1):
            crossing = target_angle + turn * 2 * math.pi
            key = (target["id"], turn)
            if previous < crossing <= angle and key not in player["scythe_hits"]:
                player["scythe_hits"].add(key)
                damage_player(target, 20, now, -dx, -dy)
    player["scythe_previous"] = angle
    if progress >= 1:
        player["scythe_until"] = 0
    finish_if_one_left(room)


def bounce_step(room, body, now, delta, radius, owner, team, bounds):
    remaining = body["speed"] * delta
    points = [(body["x"], body["y"])]
    width, height = arena_size(room)
    while remaining > 0:
        step = min(remaining, 8)
        remaining -= step
        for axis, direction, maximum in (("x", "dx", width), ("y", "dy", height)):
            start = (body["x"], body["y"])
            value = body[axis] + body[direction] * step
            end = (value, body["y"]) if axis == "x" else (body["x"], value)
            blocked = value < bounds or value > maximum - bounds or blocked_by_wall(
                room, owner, start, end, radius, now, allow_escape=True, owner_team=team)
            if blocked:
                if body["bounces"] <= 0:
                    return points, False
                body["bounces"] -= 1
                body[direction] *= -1
            else:
                body[axis] = value
                points.append((body["x"], body["y"]))
    return points, True


def update_launch(room, player, now, delta):
    body = {"x": player["x"], "y": player["y"], "dx": player["launch_x"], "dy": player["launch_y"],
            "speed": player["launch_speed"], "bounces": player["launch_bounces"]}
    points, active = bounce_step(room, body, now, delta, body_radius(player), player["id"], player["team"], 25)
    player["x"], player["y"] = body["x"], body["y"]
    player["launch_x"], player["launch_y"], player["launch_bounces"] = body["dx"], body["dy"], body["bounces"]
    for target in room["players"].values():
        if target["hp"] <= 0 or target["id"] in player["launch_hits"] or is_ally(room, player["id"], player["team"], target):
            continue
        if any(point_segment_distance((target["x"], target["y"]), start, end) <= body_radius(player) + body_radius(target)
               for start, end in zip(points, points[1:])):
            player["launch_hits"].add(target["id"])
            damage_player(target, 15, now, -body["dx"], -body["dy"])
    if not active:
        player["launch_until"] = 0
    finish_if_one_left(room)


def explode_ball(room, ball, now, x, y):
    for target in room["players"].values():
        if target["hp"] > 0 and not is_ally(room, ball["owner"], ball["team"], target) and math.hypot(
                target["x"] - x, target["y"] - y) <= 55 + body_radius(target):
            damage_player(target, ball["damage"], now, x - target["x"], y - target["y"])
    owner = room["players"].get(ball["owner"])
    if owner:
        owner["effect"] = {"kind": "explosion", "x": x, "y": y, "until": now + EFFECT_DURATION}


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
    active_walls = [
        wall for wall in room["walls"]
        if wall["until"] > now and wall["owner"] != owner
        and not (room.get("teamCount", 0) and owner_team is not None and owner_team == wall.get("team"))
    ]
    for wall in map_obstacles(room) + active_walls:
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
    width, height = arena_size(room)
    for axis, delta, maximum in (("x", dx, width), ("y", dy, height)):
        start = (player["x"], player["y"])
        value = max(25, min(maximum - 25, player[axis] + delta))
        end = (value, player["y"]) if axis == "x" else (player["x"], value)
        if not blocked_by_wall(room, player["id"], start, end, body_radius(player), now, allow_escape=True, owner_team=player["team"]):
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


def body_radius(player):
    return SLIME_RADIUS * 2 if player["slime"] in BOSSES else SLIME_RADIUS


def player_speed(player, now):
    speed = 80 if player["slow_until"] > now else 160
    if player["slime"] == "ninja":
        speed *= 2 if player["invisible_until"] > now else NINJA_SPEED
    elif player["slime"] == "tank":
        speed *= 0.75
    elif player["slime"] in BOSSES:
        speed *= 0.7
    elif player["slime"] == "minion":
        speed *= 0.8
    if player["wild_until"] > now:
        speed *= 1.6
    speed *= player.get("summon_speed", 1)
    return speed * 2 if player["ram_until"] > now else speed


def update_zones(room, now):
    for zone in room["zones"]:
        if "kind" not in zone and zone["until"] <= now:
            continue
        inside = set()
        for player in room["players"].values():
            if is_ally(room, zone["owner"], zone["team"], player) or player["hp"] <= 0:
                continue
            if math.hypot(player["x"] - zone["x"], player["y"] - zone["y"]) > zone.get("radius", ZONE_RADIUS):
                continue
            inside.add(player["id"])
            interval = zone.get("interval", 0.5)
            next_damage = zone["next_damage"].setdefault(player["id"], now + interval)
            while next_damage <= min(now, zone["until"]) and player["hp"] > 0:
                damage_player(player, zone.get("damage", 5), now, zone["x"] - player["x"], zone["y"] - player["y"])
                if "kind" not in zone:
                    next_damage = now + interval
                    break
                next_damage += interval
            zone["next_damage"][player["id"]] = next_damage
        zone["next_damage"] = {key: value for key, value in zone["next_damage"].items() if key in inside}
    room["zones"] = [zone for zone in room["zones"] if zone["until"] > now]
    finish_if_one_left(room)


def reset_player(room, player, slime_id):
    ws_connection = player["ws"]
    team = player["team"]
    player.update(new_player(player["id"], player["name"], slime_id, spawn_point(room, player["spawn_index"]), arena_size(room)[0]))
    player["ws"] = ws_connection
    player["team"] = team


def restart_round(room):
    room["players"] = {key: player for key, player in room["players"].items() if not player.get("minion")}
    room["projectiles"] = []
    room["walls"] = []
    room["zones"] = []
    room["winner"] = None
    room["phase"] = "waiting" if room["teamCount"] or len(room["players"]) < 2 else "playing"
    room["finished_since"] = None
    room["restart_votes"] = set()
    for current in room["players"].values():
        reset_player(room, current, current.get("base_slime", current["slime"]))


def human_players(room):
    return [player for player in room["players"].values() if not player.get("bot")]


def votes_needed(room):
    return max(1, (len(human_players(room)) + 1) // 2)


def vote_for_map(room, player, map_id):
    if room["phase"] != "finished":
        return "You can vote for a map after the round."
    if not isinstance(map_id, str) or map_id not in MAPS:
        return "Choose an available map."
    if player.get("bot") or player.get("minion"):
        return "Only players can vote for a map."
    room.setdefault("map_votes", {})[player["id"]] = map_id
    return None


def choose_next_map(room):
    humans = {player["id"] for player in human_players(room) if not player.get("minion")}
    votes = [map_id for player_id, map_id in room.get("map_votes", {}).items()
             if player_id in humans and map_id in MAPS]
    if votes:
        most_votes = max(votes.count(map_id) for map_id in MAPS)
        candidates = [map_id for map_id in MAPS if votes.count(map_id) == most_votes]
    else:
        candidates = [map_id for map_id in MAPS if map_id != room.get("map_id", "meadow")]
    room["map_id"] = random.choice(candidates)
    room["map_votes"] = {}


def check_restart_votes(room, now):
    if room["phase"] != "finished" or room.get("public"):
        return False
    humans = {player["id"] for player in human_players(room)}
    votes = room.setdefault("restart_votes", set())
    votes.intersection_update(humans)
    if len(votes) < votes_needed(room) or len(room["players"]) < 2:
        return False
    choose_next_map(room)
    if room.get("mode") == "juggernaut":
        begin_boss_round(room, now)
    else:
        restart_round(room)
    return True


def update_profile(room, player, data):
    if room["phase"] not in ("waiting", "finished"):
        return "You can change your slime or name between rounds."
    slime_id = data.get("slime", player.get("base_slime", player["slime"]))
    if slime_id not in SLIMES:
        return "Choose one of the available slimes."
    name = player["name"]
    if "name" in data:
        name, error = validate_player_name(data["name"])
        if error:
            return error
        if not name:
            name = player["name"]
    taken = {other["name"].casefold() for other in room["players"].values() if other is not player}
    if name.casefold() in taken:
        return "That name is already in this room. Please choose another."
    player["name"] = name
    player["base_slime"] = slime_id
    if room["phase"] == "waiting":
        reset_player(room, player, slime_id)
    return None


def begin_boss_round(room, now):
    room["restart_votes"] = set()
    room["players"] = {key: player for key, player in room["players"].items() if not player.get("minion")}
    room["projectiles"] = []
    room["walls"] = []
    room["zones"] = []
    room["hazards"] = []
    room["winner"] = None
    players = list(room["players"].values())
    contenders = [player for player in players if not player.get("bot")] or players
    used = room.setdefault("boss_used", set())
    used.intersection_update(room["players"])
    candidates = [player for player in contenders if player["id"] not in used]
    if not candidates:
        used.clear()
        candidates = [player for player in contenders if player["id"] != room.get("boss_id")] or contenders
    boss = random.choice(candidates)
    used.add(boss["id"])
    room["boss_id"] = boss["id"]
    for player in players:
        reset_player(room, player, player["base_slime"])
        player["team"] = BOSS_TEAM if player is boss else HERO_TEAM
    room["boss_pick_until"] = now + BOSS_PICK_TIME
    room["phase"] = "boss_pick"


def choose_boss(room, boss_id, choice):
    if room.get("mode") != "juggernaut" or room["phase"] != "boss_pick" or boss_id != room.get("boss_id"):
        return False
    if not isinstance(choice, str) or choice not in BOSSES or boss_id not in room["players"]:
        return False
    reset_player(room, room["players"][boss_id], choice)
    room["phase"] = "playing"
    return True


def update_boss_pick(room, now):
    if room.get("mode") != "juggernaut" or room["phase"] != "boss_pick":
        return
    if len(room["players"]) < 2:
        room["phase"] = "waiting"
    elif room.get("boss_id") not in room["players"]:
        begin_boss_round(room, now)
    elif now >= room["boss_pick_until"]:
        choose_boss(room, room["boss_id"], random.choice(tuple(BOSSES)))


def pick_public_team(room, joining):
    counts = {team: 0 for team in range(1, room["teamCount"] + 1)}
    for other in room["players"].values():
        if other is not joining and other["team"] in counts:
            counts[other["team"]] += 1
    return min(counts, key=lambda team: (counts[team], team))


def add_public_bot(room):
    used_spawns = {player["spawn_index"] for player in room["players"].values()}
    spawn_index = next(index for index in range(MAX_PLAYERS) if index not in used_spawns)
    used_names = {player["name"].casefold() for player in room["players"].values()}
    name = next(f"Bot {index}" for index in range(1, MAX_PLAYERS + 1) if f"bot {index}" not in used_names)
    bot_id = "bot-" + secrets.token_hex(8)
    bot = new_player(bot_id, name, secrets.choice(tuple(SLIMES)), spawn_point(room, spawn_index), arena_size(room)[0])
    bot["bot"] = True
    bot["spawn_index"] = spawn_index
    bot["base_slime"] = bot["slime"]
    if room["teamCount"]:
        bot["team"] = pick_public_team(room, bot)
    if room["phase"] == "finished":
        bot["hp"] = 0
        bot["spectator"] = True
    room["players"][bot_id] = bot


def update_public_room(room, now):
    humans = sum(not player.get("bot", False) for player in room["players"].values())
    bots = [player for player in room["players"].values() if player.get("bot", False) and not player.get("minion")]
    if humans >= 4:
        if room["many_humans_since"] is None:
            room["many_humans_since"] = now
    else:
        room["many_humans_since"] = None

    remove_bots = room["many_humans_since"] is not None and now - room["many_humans_since"] >= PUBLIC_BOT_REMOVAL_WAIT
    if remove_bots:
        for bot in bots:
            del room["players"][bot["id"]]
        room["bot_fill_since"] = None
        if bots:
            finish_if_one_left(room)
    elif len(bots) < PUBLIC_BOTS:
        if room["bot_fill_since"] is None:
            room["bot_fill_since"] = now
        elif now - room["bot_fill_since"] >= PUBLIC_BOT_WAIT:
            for _ in range(min(PUBLIC_BOTS - len(bots), MAX_PLAYERS - len(room["players"]))):
                add_public_bot(room)
            room["bot_fill_since"] = None
    else:
        room["bot_fill_since"] = None

    if room["phase"] == "waiting":
        start_public_round(room, now)
    if room["phase"] == "finished":
        if room["finished_since"] is None:
            room["finished_since"] = now
        elif now - room["finished_since"] >= PUBLIC_RESTART_WAIT:
            choose_next_map(room)
            if room.get("mode") == "juggernaut":
                room["phase"] = "waiting"
                start_public_round(room, now)
            else:
                restart_round(room)
                if room["phase"] == "waiting":
                    start_public_round(room, now)
    else:
        room["finished_since"] = None


def start_public_round(room, now):
    if len(room["players"]) < 2:
        return
    if room.get("mode") == "juggernaut":
        begin_boss_round(room, now)
    elif room["teamCount"]:
        if len({player["team"] for player in room["players"].values()}) >= 2:
            room["phase"] = "playing"
    else:
        room["phase"] = "playing"


def bot_dodge_direction(room, bot, now):
    threats = []
    lookahead = PUBLIC_BOT_DODGE_LOOKAHEAD if bot.get("bot") and not bot.get("minion") else 1
    for ball in room["projectiles"]:
        if is_ally(room, ball["owner"], ball["team"], bot):
            continue
        vx, vy = ball["dx"] * ball["speed"], ball["dy"] * ball["speed"]
        speed_squared = vx * vx + vy * vy
        if speed_squared == 0:
            continue
        dx, dy = bot["x"] - ball["x"], bot["y"] - ball["y"]
        impact_time = (dx * vx + dy * vy) / speed_squared
        if not 0 < impact_time <= lookahead:
            continue
        closest_x, closest_y = dx - vx * impact_time, dy - vy * impact_time
        if math.hypot(closest_x, closest_y) > SLIME_RADIUS + ball.get("radius", BALL_RADIUS) + 10:
            continue
        speed = math.sqrt(speed_squared)
        side_x, side_y = -vy / speed, vx / speed
        if closest_x * side_x + closest_y * side_y < 0:
            side_x, side_y = -side_x, -side_y
        threats.append((impact_time, side_x, side_y))
    if not threats:
        return None

    _, side_x, side_y = min(threats, key=lambda threat: threat[0])
    start = (bot["x"], bot["y"])
    choices = []
    width, height = arena_size(room)
    for direction_x, direction_y in ((side_x, side_y), (-side_x, -side_y)):
        end = (
            max(25, min(width - 25, bot["x"] + direction_x * 60)),
            max(25, min(height - 25, bot["y"] + direction_y * 60)),
        )
        distance = math.hypot(end[0] - start[0], end[1] - start[1])
        if blocked_by_wall(room, bot["id"], start, end, SLIME_RADIUS, now, allow_escape=True, owner_team=bot["team"]):
            distance = 0
        choices.append((distance, direction_x, direction_y))
    preferred, alternate = choices
    choice = preferred if preferred[0] >= 40 or preferred[0] >= alternate[0] else alternate
    return (choice[1], choice[2]) if choice[0] > 0 else None


def update_bot(room, bot, now):
    if room["phase"] != "playing" or bot["hp"] <= 0:
        return
    targets = [
        player for player in room["players"].values()
        if player["hp"] > 0 and not is_ally(room, bot["id"], bot["team"], player)
    ]
    if not targets:
        bot["dx"] = bot["dy"] = 0
        return
    if bot.get("bot") and not bot.get("minion"):
        if now < bot["bot_next_reaction"]:
            return
        bot["bot_next_reaction"] = now + PUBLIC_BOT_REACTION_INTERVAL
    target = min(targets, key=lambda player: math.hypot(player["x"] - bot["x"], player["y"] - bot["y"]))
    dx, dy = target["x"] - bot["x"], target["y"] - bot["y"]
    distance = math.hypot(dx, dy)
    if distance:
        bot["facing_x"], bot["facing_y"] = dx / distance, dy / distance
    melee_range = {"knight": 70, "tank": 55, "zone": 65}.get(bot["slime"])
    desired_distance = melee_range - 10 if melee_range is not None else 180
    dodge = bot_dodge_direction(room, bot, now)
    if dodge is not None:
        bot["dx"], bot["dy"] = dodge
    else:
        bot["dx"], bot["dy"] = (bot["facing_x"], bot["facing_y"]) if distance > desired_distance else (0, 0)
    if distance <= (melee_range if melee_range is not None else 500):
        attack(room, bot, now)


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
            quick_join = data.get("quickJoin") is True
            room_code = str(data.get("room", "")).strip().upper()
            slime_id = data.get("slime")
            if slime_id not in SLIMES:
                await send_error(ws, "Choose one of the available slimes.")
                continue

            name, name_error = validate_player_name(data.get("name", ""))
            if name_error:
                await send_error(ws, name_error)
                continue

            team_count = data.get("teamCount", 0)
            mode = data.get("mode", "normal")
            if mode not in ("normal", "juggernaut"):
                await send_error(ws, "Choose a game mode that exists.")
                continue
            if mode == "juggernaut":
                team_count = 0
            if type(team_count) is not int or team_count not in (0, 2, 3, 4):
                await send_error(ws, "Choose normal mode or 2, 3, or 4 teams.")
                continue

            if quick_join:
                match = next(
                    ((code, candidate) for code, candidate in request.app["rooms"].items()
                     if candidate.get("public") and len(candidate["players"]) < MAX_PLAYERS
                     and candidate.get("mode", "normal") == mode and candidate.get("teamCount", 0) == team_count),
                    None,
                )
                if match is None:
                    create = True
                else:
                    room_code, room = match
                    create = False

            if create:
                while not room_code or room_code in request.app["rooms"]:
                    room_code = new_room_code()
                room = {
                    "players": {},
                    "projectiles": [],
                    "walls": [],
                    "zones": [],
                    "hazards": [],
                    "phase": "waiting",
                    "winner": None,
                    "mode": mode,
                    "teamCount": team_count,
                    "hostId": player_id,
                    "public": quick_join,
                    "many_humans_since": None,
                    "bot_fill_since": None,
                    "finished_since": None,
                    "map_id": "meadow",
                    "map_votes": {},
                }
                request.app["rooms"][room_code] = room
            elif not quick_join:
                room = request.app["rooms"].get(room_code)
                if room is None:
                    await send_error(ws, "Room not found. Check the code with your friend.")
                    room = None
                    continue
            if sum(not current.get("minion") for current in room["players"].values()) >= MAX_PLAYERS:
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
            player = new_player(player_id, name, slime_id, spawn_point(room, spawn_index), arena_size(room)[0])
            if room["phase"] != "waiting":
                player["hp"] = 0
                player["spectator"] = True
            player["spawn_index"] = spawn_index
            player["base_slime"] = slime_id
            player["ws"] = ws
            room["players"][player_id] = player
            if room["public"] and room["teamCount"]:
                player["team"] = pick_public_team(room, player)
            if room["teamCount"] == 0 and room["mode"] != "juggernaut" and room["phase"] == "waiting" and len(room["players"]) >= 2:
                room["phase"] = "playing"
            if room["public"]:
                update_public_room(room, time.monotonic())
            await ws.send_str(json.dumps({
                "type": "joined", "room": room_code, "playerId": player_id, "public": room["public"],
            }))
            continue

        player = room["players"].get(player_id)
        if player is None:
            continue

        if data.get("type") == "select_team":
            team = data.get("team")
            if not room["teamCount"] or type(team) is not int or not 1 <= team <= room["teamCount"]:
                await send_notice(ws, "Choose an available team.")
            elif room["public"]:
                await send_notice(ws, "Teams are picked automatically in public matches.")
            elif room["phase"] == "playing" and not player["spectator"]:
                await send_notice(ws, "You can change teams before the next battle.")
            else:
                player["team"] = team
        elif data.get("type") == "start":
            if room["mode"] == "juggernaut":
                if room["phase"] != "waiting" or player_id != room["hostId"]:
                    await send_notice(ws, "Only the host can start a Juggernaut battle from the lobby.")
                elif len(room["players"]) < 2:
                    await send_notice(ws, "At least two players are needed to start.")
                else:
                    begin_boss_round(room, time.monotonic())
            elif room["teamCount"] == 0 or room["phase"] != "waiting" or player_id != room["hostId"]:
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
            if (dx != 0 or dy != 0) and not player["scoped"] and player["ability_charge_started"] is None:
                player["facing_x"] = dx
                player["facing_y"] = dy
        elif data.get("type") == "attack" and room["phase"] == "playing":
            attack(room, player, time.monotonic())
        elif data.get("type") == "special":
            use_special(room, player, data.get("slot"), time.monotonic())
        elif data.get("type") == "release_charge":
            release_charge(room, player, time.monotonic())
        elif data.get("type") == "release_ability":
            release_ability(room, player, time.monotonic())
        elif data.get("type") == "release_shadow":
            player["shadow_held"] = False
        elif data.get("type") == "boss_pick":
            choose_boss(room, player_id, data.get("boss"))
        elif data.get("type") == "profile":
            error = update_profile(room, player, data)
            if error:
                await send_notice(ws, error)
        elif data.get("type") == "vote_map":
            error = vote_for_map(room, player, data.get("map"))
            if error:
                await send_notice(ws, error)
        elif data.get("type") == "restart" and room["phase"] == "finished":
            if room["public"]:
                await send_notice(ws, "The next public round starts automatically.")
            elif len(room["players"]) < 2:
                await send_notice(ws, "At least two players are needed for another battle.")
            else:
                room.setdefault("restart_votes", set()).add(player_id)
                check_restart_votes(room, time.monotonic())

    if room is not None:
        player = room["players"].pop(player_id, None)
        for ally_id in [key for key, ally in room["players"].items() if ally.get("owner") == player_id]:
            del room["players"][ally_id]
        room.get("map_votes", {}).pop(player_id, None)
        if player is not None:
            task = player.get("state_send_task")
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        humans = [current for current in room["players"].values() if not current.get("bot", False)]
        if player_id == room["hostId"] and humans:
            room["hostId"] = humans[0]["id"]
        if room["public"] and humans:
            update_public_room(room, time.monotonic())
        finish_if_one_left(room)
        check_restart_votes(room, time.monotonic())
        if not humans:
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
            if room.get("public"):
                update_public_room(room, now)
            update_boss_pick(room, now)
            room["walls"] = [wall for wall in room["walls"] if wall["until"] > now]
            if room["phase"] in ("waiting", "playing"):
                for player in room["players"].values():
                    if player["hp"] <= 0:
                        continue
                    if player.get("bot"):
                        update_bot(room, player, now)
                        if room["phase"] == "finished":
                            break
                    if room["phase"] == "playing" and player["launch_until"] > now:
                        update_launch(room, player, now, delta)
                        if room["phase"] == "finished":
                            break
                        continue
                    if room["phase"] == "playing" and player["ability_charge_started"] is not None:
                        if player["slime"] == "slingshot":
                            angle = math.atan2(player["facing_y"], player["facing_x"]) + player["dx"] * SNIPER_AIM_TURN_RATE * delta
                            player["facing_x"], player["facing_y"] = math.cos(angle), math.sin(angle)
                        continue
                    if room["phase"] == "playing" and player["fly_until"] > now:
                        fly_step(room, player, now, delta)
                        if room["phase"] == "finished":
                            break
                        continue
                    if room["phase"] == "playing" and player["scoped"]:
                        angle = math.atan2(player["facing_y"], player["facing_x"]) + player["dx"] * SNIPER_AIM_TURN_RATE * delta
                        player["facing_x"], player["facing_y"] = math.cos(angle), math.sin(angle)
                        continue
                    speed = player_speed(player, now)
                    if room["phase"] == "playing" and player["dash_until"] > now:
                        dx, dy = player["dash_x"], player["dash_y"]
                        speed *= 3
                    else:
                        dx, dy = player["dx"], player["dy"]
                    move_player(room, player, dx * speed * delta, dy * speed * delta, now)
                    if room["phase"] == "finished":
                        break

            if room["phase"] == "playing":
                for player in room["players"].values():
                    if player["slime"] in FOLLOWING_SLASHERS and player["slash_until"] > now:
                        update_slash(room, player, now)
                    update_laser(room, player, now)
                    update_shadow(room, player, now)
                    update_scythe(room, player, now)
                    while player["burn_next"] and player["burn_next"] <= min(now, player["burn_until"]) and player["hp"] > 0:
                        damage_player(player, 3, now, 0, 0)
                        player["burn_next"] += 1
                    if player["burn_until"] <= now:
                        player["burn_next"] = 0
                update_hazards(room, now)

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
                    active = True
                    if ball.get("kind") == "rock":
                        points, active = bounce_step(room, ball, now, delta, ball["radius"], ball["owner"], ball["team"], ball["radius"])
                        if now >= ball["expires"]:
                            continue
                    else:
                        ball["x"] += ball["dx"] * ball["speed"] * delta
                        ball["y"] += ball["dy"] * ball["speed"] * delta
                        points = [start, (ball["x"], ball["y"])]
                        if blocked_by_wall(room, ball["owner"], start, (ball["x"], ball["y"]), ball.get("radius", BALL_RADIUS), now, owner_team=ball["team"]):
                            if ball.get("kind") == "explosive_ball":
                                explode_ball(room, ball, now, ball["x"], ball["y"])
                            continue
                    pierce = ball.get("pierce", False)
                    hits = []
                    for target in room["players"].values():
                        if is_ally(room, ball["owner"], ball["team"], target) or target["hp"] <= 0:
                            continue
                        if (pierce or ball.get("kind") == "rock") and target["id"] in ball["hit_ids"]:
                            continue
                        hit_radius = 27 if ball.get("radius", BALL_RADIUS) == BALL_RADIUS else SLIME_RADIUS + ball["radius"]
                        if target.get("minion"):
                            hit_radius -= 8
                        hit_radius += body_radius(target) - SLIME_RADIUS
                        hit = (any(point_segment_distance((target["x"], target["y"]), a, b) <= hit_radius
                                   for a, b in zip(points, points[1:])) if ball.get("kind") == "rock"
                               else math.hypot(target["x"] - ball["x"], target["y"] - ball["y"]) <= hit_radius)
                        if hit:
                            hits.append(target)
                            if not pierce:
                                break
                    for hit in hits:
                        if ball.get("kind") == "explosive_ball":
                            explode_ball(room, ball, now, hit["x"], hit["y"])
                        else:
                            damage_player(hit, ball["damage"], now, -ball["dx"], -ball["dy"])
                        if ball.get("burn") and hit["hp"] > 0:
                            hit["burn_until"], hit["burn_next"] = now + 3, now + 1
                            hit["burn_owner"], hit["burn_team"] = ball["owner"], ball["team"]
                        if ball.get("push") and hit["hp"] > 0:
                            move_player(room, hit, ball["dx"] * ball["push"], ball["dy"] * ball["push"], now)
                        shooter = room["players"].get(ball["owner"])
                        if shooter is not None:
                            shooter["invisible_until"] = 0
                        if ball["slow"] > 0 and hit["hp"] > 0:
                            hit["slow_until"] = now + ball["slow"]
                        if pierce or ball.get("kind") == "rock":
                            ball["hit_ids"].add(hit["id"])
                    arena_width, arena_height = arena_size(room)
                    if active and (not hits or pierce or ball.get("kind") == "rock") and 0 <= ball["x"] <= arena_width and 0 <= ball["y"] <= arena_height:
                        remaining.append(ball)
                room["projectiles"] = remaining
                finish_if_one_left(room)

            for minion_id in [key for key, other in room["players"].items() if other.get("minion") and
                              (other["hp"] <= 0 or other.get("owner") not in room["players"] or
                               room["players"][other["owner"]]["hp"] <= 0)]:
                del room["players"][minion_id]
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
    return web.FileResponse(
        Path(__file__).with_name("slime-battle.html"),
        headers={"Cache-Control": "no-cache"},
    )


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
