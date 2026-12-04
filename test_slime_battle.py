import asyncio
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from slime_battle_server import (
    attack, blocked_by_wall, create_app, damage_player, finish_if_one_left, move_player, new_player, player_speed,
    release_charge, room_state, update_rapid_fire, update_zones, use_special, validate_player_name,
)


class PlayerNameTests(unittest.TestCase):
    def test_names_are_normalized_and_restricted(self):
        self.assertEqual(validate_player_name("  Slime   Hero  "), ("Slime Hero", None))
        self.assertEqual(validate_player_name(""), ("", None))
        for value in (None, 42, "a", "x" * 17, "<script>", "éclair", "___"):
            with self.subTest(value=value):
                name, error = validate_player_name(value)
                self.assertIsNone(name)
                self.assertIsNotNone(error)

    def test_filter_checks_leetspeak_separators_and_embedded_words(self):
        for value in ("damn", "d4mn", "d a m n", "d_a_m_n", "xxdamnxx"):
            with self.subTest(value=value):
                name, error = validate_player_name(value)
                self.assertIsNone(name)
                self.assertIsNotNone(error)
        for value in ("SlimeHero", "Sir Sparkles", "Tank-Master"):
            with self.subTest(value=value):
                self.assertEqual(validate_player_name(value), (value, None))


class KnightSlimeTests(unittest.TestCase):
    def setUp(self):
        self.knight = new_player("knight", "Knight", "knight", (100, 100))
        self.front = new_player("front", "Front", "bubble", (150, 100))
        self.behind = new_player("behind", "Behind", "ember", (50, 100))
        self.far = new_player("far", "Far", "frost", (200, 100))
        self.room = {
            "phase": "playing",
            "players": {player["id"]: player for player in (
                self.knight, self.front, self.behind, self.far
            )},
            "projectiles": [],
            "winner": None,
        }

    def test_sword_hits_only_nearby_targets_in_facing_direction(self):
        attack(self.room, self.knight, 10)
        self.assertEqual(self.front["hp"], 93)
        self.assertEqual(self.behind["hp"], 100)
        self.assertEqual(self.far["hp"], 100)
        self.assertEqual(self.knight["hp"], 100)
        self.assertEqual(self.room["projectiles"], [])
        self.assertEqual(self.knight["slash_x"], 1)

        attack(self.room, self.knight, 10.1)
        self.assertEqual(self.front["hp"], 93)
        self.knight["facing_x"] = -1
        attack(self.room, self.knight, 11)
        self.assertEqual(self.behind["hp"], 93)

    def test_bow_creates_projectile_in_facing_direction(self):
        self.knight["facing_x"] = 0
        self.knight["facing_y"] = -1
        use_special(self.room, self.knight, 1, 10)
        ball = self.room["projectiles"][0]
        self.assertEqual((ball["dx"], ball["dy"], ball["damage"]), (0, -1, 10))
        self.assertEqual(room_state(self.room)["projectiles"][0]["kind"], "arrow")
        use_special(self.room, self.knight, 1, 11)
        self.assertEqual(len(self.room["projectiles"]), 1)

    def test_shield_blocks_only_front_damage_for_two_seconds(self):
        use_special(self.room, self.knight, 2, 10)
        self.knight["facing_x"] = -1
        damage_player(self.knight, 5, 11, 1, 0)
        self.assertEqual(self.knight["hp"], 98.5)
        damage_player(self.knight, 5, 11, -1, 0)
        self.assertEqual(self.knight["hp"], 93.5)
        damage_player(self.knight, 5, 12, 1, 0)
        self.assertEqual(self.knight["hp"], 88.5)

    def test_bubble_shield_still_blocks_all_damage(self):
        use_special(self.room, self.front, 1, 10)
        damage_player(self.front, 20, 11, -1, 0)
        self.assertEqual(self.front["hp"], 100)


class SpecialMoveTests(unittest.TestCase):
    def setUp(self):
        self.frost = new_player("frost", "Frost", "frost", (100, 100))
        self.target = new_player("target", "Target", "bubble", (150, 100))
        self.room = {
            "phase": "playing",
            "players": {"frost": self.frost, "target": self.target},
            "projectiles": [],
            "winner": None,
        }

    def test_healing_is_limited_to_three_uses_and_respects_cooldown(self):
        self.frost["hp"] = 20
        use_special(self.room, self.frost, 2, 100)
        use_special(self.room, self.frost, 2, 101)
        self.assertEqual(self.frost["hp"], 40)
        self.assertEqual(self.frost["heals_used"], 1)
        use_special(self.room, self.frost, 2, 112)
        use_special(self.room, self.frost, 2, 124)
        self.assertEqual(self.frost["hp"], 80)
        use_special(self.room, self.frost, 2, 136)
        self.assertEqual(self.frost["hp"], 80)
        self.assertEqual(self.frost["heals_used"], 3)
        with patch("slime_battle_server.time.monotonic", return_value=136):
            view = room_state(self.room)["players"][0]
        self.assertEqual(view["healsLeft"], 0)
        self.assertEqual(view["specialCooldowns"][1], 0)

    def test_area_effects_are_visible_at_cast_location_and_expire(self):
        for slime, kind, radius in (("bubble", "splash", 105), ("ember", "fire", 115)):
            with self.subTest(slime=slime):
                caster = new_player("caster", "Caster", slime, (100, 100))
                target = new_player("target", "Target", "frost", (100 + radius, 100))
                self.room["players"] = {"caster": caster, "target": target}
                use_special(self.room, caster, 2, 100)
                self.assertEqual(target["hp"], 85)
                caster["x"] = 200
                with patch("slime_battle_server.time.monotonic", return_value=100.3):
                    view = room_state(self.room)["players"][0]
                self.assertEqual((view["effect"]["kind"], view["effect"]["x"]), (kind, 100))
                self.assertAlmostEqual(view["effect"]["progress"], 0.5)
                self.assertAlmostEqual(view["specialCooldowns"][1], 7.7)
                with patch("slime_battle_server.time.monotonic", return_value=100.7):
                    self.assertIsNone(room_state(self.room)["players"][0]["effect"])


class SlimeBallMasterTests(unittest.TestCase):
    def setUp(self):
        self.master = new_player("master", "Master", "master", (100, 100))
        target = new_player("target", "Target", "bubble", (700, 400))
        self.room = {
            "phase": "playing",
            "players": {"master": self.master, "target": target},
            "projectiles": [],
            "winner": None,
        }

    def test_rapid_fire_sends_six_normal_balls_and_has_cooldown(self):
        use_special(self.room, self.master, 1, 100)
        self.assertEqual(len(self.room["projectiles"]), 1)
        update_rapid_fire(self.room, self.master, 100.14)
        self.assertEqual(len(self.room["projectiles"]), 1)
        update_rapid_fire(self.room, self.master, 101)
        self.assertEqual(len(self.room["projectiles"]), 6)
        self.assertTrue(all(ball["damage"] == 5 for ball in self.room["projectiles"]))
        use_special(self.room, self.master, 1, 111.9)
        self.assertEqual(len(self.room["projectiles"]), 6)
        use_special(self.room, self.master, 1, 112)
        self.assertEqual(len(self.room["projectiles"]), 7)
        self.master["hp"] = 0
        update_rapid_fire(self.room, self.master, 113)
        self.assertEqual(len(self.room["projectiles"]), 7)

    def test_charged_ball_size_damage_and_cooldown(self):
        use_special(self.room, self.master, 2, 100)
        use_special(self.room, self.master, 2, 101)
        with patch("slime_battle_server.time.monotonic", return_value=101):
            self.assertEqual(room_state(self.room)["players"][0]["chargeProgress"], 0.5)
        release_charge(self.room, self.master, 102)
        ball = self.room["projectiles"][0]
        self.assertAlmostEqual(ball["radius"], 22 * 1.7)
        self.assertEqual(ball["damage"], 15)
        with patch("slime_battle_server.time.monotonic", return_value=102):
            state = room_state(self.room)
        self.assertAlmostEqual(state["projectiles"][0]["radius"], 22 * 1.7)
        self.assertEqual(state["players"][0]["specialCooldowns"][1], 8)
        use_special(self.room, self.master, 2, 109)
        release_charge(self.room, self.master, 109.5)
        self.assertEqual(len(self.room["projectiles"]), 1)
        use_special(self.room, self.master, 2, 110)
        release_charge(self.room, self.master, 111)
        self.assertEqual(self.room["projectiles"][1]["damage"], 10)
        self.assertAlmostEqual(self.room["projectiles"][1]["radius"], (8 + 22 * 1.7) / 2)

    def test_charge_cannot_fire_after_death_or_round_end(self):
        use_special(self.room, self.master, 2, 100)
        self.master["hp"] = 0
        release_charge(self.room, self.master, 102)
        self.assertEqual(self.room["projectiles"], [])
        self.master["hp"] = 100
        use_special(self.room, self.master, 2, 103)
        self.room["phase"] = "finished"
        release_charge(self.room, self.master, 105)
        self.assertEqual(self.room["projectiles"], [])


class ZoneSlimeTests(unittest.TestCase):
    def setUp(self):
        self.zone = new_player("zone", "Zone", "zone", (100, 100))
        self.target = new_player("target", "Target", "frost", (150, 100))
        self.room = {
            "phase": "playing", "players": {"zone": self.zone, "target": self.target},
            "projectiles": [], "walls": [], "zones": [], "winner": None,
        }

    def test_normal_attack_damages_only_nearby_opponents(self):
        far = new_player("far", "Far", "ember", (166, 100))
        self.room["players"]["far"] = far
        attack(self.room, self.zone, 100)
        self.assertEqual(self.target["hp"], 97)
        self.assertEqual(far["hp"], 100)
        self.assertEqual(self.zone["hp"], 100)
        self.assertEqual(self.room["projectiles"], [])
        self.assertEqual(self.zone["effect"]["kind"], "zone-hit")
        attack(self.room, self.zone, 100.1)
        self.assertEqual(self.target["hp"], 97)

    def test_wall_orientation_collision_owner_and_expiry(self):
        use_special(self.room, self.zone, 1, 100)
        wall = self.room["walls"][0]
        self.assertEqual((wall["x1"], wall["y1"], wall["x2"], wall["y2"]), (150, 40, 150, 160))
        self.assertEqual(self.zone["special_ready"][0], 112)
        use_special(self.room, self.zone, 1, 101)
        self.assertEqual(len(self.room["walls"]), 1)

        self.target["x"] = 200
        move_player(self.room, self.target, -60, 0, 101)
        self.assertEqual(self.target["x"], 200)
        self.assertTrue(blocked_by_wall(self.room, "target", (200, 100), (100, 100), 8, 101))
        self.assertFalse(blocked_by_wall(self.room, "zone", (100, 100), (200, 100), 8, 101))
        self.assertFalse(blocked_by_wall(self.room, "target", (200, 180), (100, 180), 8, 101))
        self.target["x"] = 160
        move_player(self.room, self.target, 20, 0, 101)
        self.assertEqual(self.target["x"], 180)
        move_player(self.room, self.target, -60, 0, 103)
        self.assertEqual(self.target["x"], 120)

        self.zone["facing_x"], self.zone["facing_y"] = 0, -1
        use_special(self.room, self.zone, 1, 112)
        wall = self.room["walls"][1]
        self.assertEqual((wall["x1"], wall["y1"], wall["x2"], wall["y2"]), (40, 50, 160, 50))

    def test_damage_zone_ticks_each_player_and_resets_after_leaving(self):
        use_special(self.room, self.zone, 2, 100)
        update_zones(self.room, 100)
        update_zones(self.room, 100.49)
        self.assertEqual(self.target["hp"], 100)
        update_zones(self.room, 100.5)
        update_zones(self.room, 101)
        self.assertEqual(self.target["hp"], 96)
        self.assertEqual(self.zone["hp"], 100)
        self.target["x"] = 201
        update_zones(self.room, 101.1)
        update_zones(self.room, 102)
        self.assertEqual(self.target["hp"], 96)
        self.target["x"] = 150
        update_zones(self.room, 102)
        update_zones(self.room, 102.5)
        self.assertEqual(self.target["hp"], 94)
        update_zones(self.room, 105)
        self.assertEqual(self.target["hp"], 94)
        self.assertEqual(self.room["zones"], [])


class TeamCombatTests(unittest.TestCase):
    def setUp(self):
        self.actor = new_player("actor", "Actor", "zone", (100, 100))
        self.ally = new_player("ally", "Ally", "frost", (150, 100))
        self.enemy = new_player("enemy", "Enemy", "frost", (155, 100))
        self.actor["team"] = self.ally["team"] = 1
        self.enemy["team"] = 2
        self.room = {
            "phase": "playing", "teamCount": 2, "winner": None,
            "players": {player["id"]: player for player in (self.actor, self.ally, self.enemy)},
            "projectiles": [], "walls": [], "zones": [],
        }

    def test_close_attacks_and_area_specials_skip_allies(self):
        for slime, slot, expected in (("zone", None, 3), ("knight", None, 7),
                                      ("bubble", 2, 15), ("ember", 2, 15)):
            with self.subTest(slime=slime):
                self.actor["slime"] = slime
                self.actor["attack_ready"] = 0
                self.actor["special_ready"] = [0, 0]
                self.ally["hp"] = self.enemy["hp"] = 100
                if slot is None:
                    attack(self.room, self.actor, 100)
                else:
                    use_special(self.room, self.actor, slot, 100)
                self.assertEqual(self.ally["hp"], 100)
                self.assertEqual(self.enemy["hp"], 100 - expected)

    def test_zone_and_wall_keep_team_protection_after_owner_leaves(self):
        use_special(self.room, self.actor, 1, 100)
        use_special(self.room, self.actor, 2, 100)
        del self.room["players"]["actor"]
        update_zones(self.room, 100)
        update_zones(self.room, 100.5)
        self.assertEqual(self.ally["hp"], 100)
        self.assertEqual(self.enemy["hp"], 98)
        self.assertFalse(blocked_by_wall(self.room, "ally", (200, 100), (100, 100), 8, 101, owner_team=1))
        self.assertTrue(blocked_by_wall(self.room, "enemy", (200, 100), (100, 100), 8, 101, owner_team=2))

    def test_round_ends_when_only_one_team_has_living_players(self):
        self.enemy["hp"] = 0
        finish_if_one_left(self.room)
        self.assertEqual(self.room["phase"], "finished")
        self.assertEqual(self.room["winner"], "Team 1")
        self.assertEqual(self.ally["hp"], 100)


class TankTests(unittest.TestCase):
    def setUp(self):
        self.tank = new_player("tank", "Tank", "tank", (100, 100))
        self.ally = new_player("ally", "Ally", "bubble", (130, 100))
        self.enemy = new_player("enemy", "Enemy", "frost", (160, 100))
        self.tank["team"] = self.ally["team"] = 1
        self.enemy["team"] = 2
        self.room = {
            "phase": "playing", "teamCount": 2, "winner": None,
            "players": {player["id"]: player for player in (self.tank, self.ally, self.enemy)},
            "projectiles": [], "walls": [], "zones": [],
        }

    def test_punch_has_200_health_and_hits_only_in_front(self):
        self.assertEqual((self.tank["hp"], self.tank["max_hp"]), (200, 200))
        self.enemy["x"] = 150
        behind = new_player("behind", "Behind", "ember", (60, 100))
        behind["team"] = 2
        self.room["players"]["behind"] = behind
        attack(self.room, self.tank, 100)
        self.assertEqual(self.enemy["hp"], 95)
        self.assertEqual(self.ally["hp"], 100)
        self.assertEqual(behind["hp"], 100)
        self.assertEqual(self.room["projectiles"], [])
        attack(self.room, self.tank, 100.1)
        self.assertEqual(self.enemy["hp"], 95)

    def test_ram_speed_duration_team_and_once_per_opponent(self):
        second_enemy = new_player("second", "Second", "ember", (185, 100))
        second_enemy["team"] = 2
        self.room["players"]["second"] = second_enemy
        use_special(self.room, self.tank, 2, 100)
        self.assertEqual(self.tank["special_ready"][1], 0)
        use_special(self.room, self.tank, 1, 100)
        self.assertEqual((self.tank["ram_until"], self.tank["special_ready"][0]), (103, 108))
        self.assertEqual(player_speed(self.tank, 102.99), 320)
        self.assertEqual(player_speed(self.tank, 103), 160)
        self.tank["slow_until"] = 101
        self.assertEqual(player_speed(self.tank, 100.5), 160)
        move_player(self.room, self.tank, 0, 0, 100.1)
        self.assertEqual(self.enemy["hp"], 100)
        move_player(self.room, self.tank, 30, 0, 100.2)
        self.assertEqual(self.enemy["hp"], 90)
        self.assertEqual(second_enemy["hp"], 100)
        self.assertEqual(self.ally["hp"], 100)
        move_player(self.room, self.tank, 20, 0, 100.3)
        self.assertEqual(self.enemy["hp"], 90)
        self.assertEqual(second_enemy["hp"], 90)
        use_special(self.room, self.tank, 1, 101)
        self.assertEqual(self.tank["ram_until"], 103)
        self.tank["x"] = 100
        move_player(self.room, self.tank, 30, 0, 103)
        self.assertEqual(self.enemy["hp"], 90)
        use_special(self.room, self.tank, 1, 108)
        self.tank["x"] = 100
        move_player(self.room, self.tank, 30, 0, 108.1)
        self.assertEqual(self.enemy["hp"], 80)

    def test_ram_respects_shields_and_does_not_hit_without_moving_towards_target(self):
        self.enemy["slime"] = "knight"
        self.enemy["shield_until"] = 105
        self.enemy["shield_x"] = -1
        use_special(self.room, self.tank, 1, 100)
        move_player(self.room, self.tank, -10, 0, 100.1)
        self.assertEqual(self.enemy["hp"], 100)
        move_player(self.room, self.tank, 30, 0, 100.2)
        self.assertEqual(self.enemy["hp"], 97)
        move_player(self.room, self.tank, 10, 0, 100.3)
        self.assertEqual(self.enemy["hp"], 97)


class RoomCapacityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.connections = []

    async def asyncTearDown(self):
        for connection in self.connections:
            await connection.close()
        await self.client.close()

    async def join(self, room="", create=False, slime="bubble", team_count=0, name=""):
        connection = await self.client.ws_connect("/ws")
        self.connections.append(connection)
        await connection.send_json({
            "type": "join", "room": room, "create": create, "slime": slime, "teamCount": team_count,
            "name": name,
        })
        return connection, await connection.receive_json(timeout=3)

    async def wait_for_state(self, connection, predicate):
        async with asyncio.timeout(3):
            while True:
                message = await connection.receive_json()
                if message.get("type") == "state" and predicate(message):
                    return message

    async def test_twelve_players_join_and_restart_thirteenth_is_rejected(self):
        first, created = await self.join(create=True)
        room_code = created["room"]
        for _ in range(11):
            _, joined = await self.join(room=room_code)
            self.assertEqual(joined["type"], "joined")

        state = await self.wait_for_state(first, lambda value: len(value["players"]) == 12)
        self.assertEqual(state["maxPlayers"], 12)
        self.assertEqual(len({(p["x"], p["y"]) for p in state["players"]}), 12)
        _, error = await self.join(room=room_code)
        self.assertEqual(error["type"], "error")
        self.assertIn("12 players", error["message"])

        room = self.app["rooms"][room_code]
        room["phase"] = "finished"
        await self.wait_for_state(first, lambda value: value["phase"] == "finished")
        await first.send_json({"type": "restart"})
        restarted = await self.wait_for_state(
            first, lambda value: value["phase"] == "playing" and len(value["players"]) == 12
        )
        self.assertEqual(len({(p["x"], p["y"]) for p in restarted["players"]}), 12)
        self.assertTrue(all(player["ws"] is not None for player in room["players"].values()))

        await self.connections[1].close()
        await self.wait_for_state(first, lambda value: len(value["players"]) == 11)
        room["phase"] = "finished"
        await self.wait_for_state(first, lambda value: value["phase"] == "finished")
        await first.send_json({"type": "restart"})
        await self.wait_for_state(first, lambda value: value["phase"] == "playing")
        _, replacement = await self.join(room=room_code)
        self.assertEqual(replacement["type"], "joined")
        state = await self.wait_for_state(first, lambda value: len(value["players"]) == 12)
        self.assertEqual(len({(p["x"], p["y"]) for p in state["players"]}), 12)

    async def test_names_are_enforced_by_server_and_spawns_are_unique(self):
        invalid, response = await self.join(create=True, name="d_a_m_n")
        self.assertEqual(response["type"], "error")
        self.assertEqual(len(self.app["rooms"]), 0)
        await invalid.close()

        first, created = await self.join(create=True, name="  Slime   2  ")
        second, joined = await self.join(room=created["room"])
        state = await self.wait_for_state(first, lambda value: len(value["players"]) == 2)
        self.assertEqual([player["name"] for player in state["players"]], ["Slime 2", "Slime 1"])
        self.assertEqual(len({(player["x"], player["y"]) for player in state["players"]}), 2)
        duplicate, response = await self.join(room=created["room"], name="sLiMe 2")
        self.assertEqual(response["type"], "error")
        self.assertIn("already", response["message"])
        self.assertEqual(len(self.app["rooms"][created["room"]]["players"]), 2)
        await duplicate.send_json({
            "type": "join", "room": created["room"], "slime": "bubble", "name": "Slime Hero",
        })
        self.assertEqual((await duplicate.receive_json(timeout=3))["type"], "joined")
        state = await self.wait_for_state(second, lambda value: len(value["players"]) == 3)
        self.assertEqual(state["players"][2]["name"], "Slime Hero")
        self.assertEqual(len({(player["x"], player["y"]) for player in state["players"]}), 3)

    async def test_restart_restores_frost_heals_and_cooldowns(self):
        first, created = await self.join(create=True, slime="frost")
        await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        frost = room["players"][created["playerId"]]
        frost["heals_used"] = 3
        frost["special_ready"][1] = float("inf")
        room["phase"] = "finished"
        await self.wait_for_state(first, lambda value: value["phase"] == "finished")
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(first, lambda value: value["phase"] == "playing")
        view = next(player for player in state["players"] if player["id"] == created["playerId"])
        self.assertEqual(view["healsLeft"], 3)
        self.assertEqual(view["specialCooldowns"], [0, 0])

    async def test_charged_ball_over_websocket_hits_with_its_full_size(self):
        first, created = await self.join(create=True, slime="master")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        master = room["players"][created["playerId"]]
        target = room["players"][joined["playerId"]]
        target["x"], target["y"] = 190, 100
        await first.send_json({"type": "special", "slot": 2})
        await self.wait_for_state(first, lambda value: value["players"][0]["chargeProgress"] is not None)
        master["charge_started"] -= 2
        await first.send_json({"type": "release_charge"})
        state = await self.wait_for_state(first, lambda value: value["players"][1]["hp"] < 100)
        self.assertEqual(state["players"][1]["hp"], 85)
        self.assertGreater(state["players"][0]["specialCooldowns"][1], 0)

    async def test_zone_abilities_broadcast_damage_and_reset(self):
        first, created = await self.join(create=True, slime="zone")
        other, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        target = room["players"][joined["playerId"]]
        target["x"], target["y"] = 150, 100
        await first.send_json({"type": "attack"})
        state = await self.wait_for_state(other, lambda value: value["players"][1]["hp"] == 97)
        self.assertEqual(state["players"][0]["effect"]["kind"], "zone-hit")
        await first.send_json({"type": "special", "slot": 1})
        await first.send_json({"type": "special", "slot": 2})
        state = await self.wait_for_state(other, lambda value: len(value["walls"]) == 1 and len(value["zones"]) == 1)
        self.assertEqual(state["zones"][0]["radius"], 100)
        state = await self.wait_for_state(other, lambda value: value["players"][1]["hp"] == 95)
        self.assertEqual(state["players"][0]["hp"], 100)
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(other, lambda value: value["phase"] == "playing" and not value["walls"] and not value["zones"])
        self.assertTrue(all(player["hp"] == 100 for player in state["players"]))

    async def test_wall_stops_enemy_projectiles_until_it_expires(self):
        first, created = await self.join(create=True, slime="zone")
        other, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        target = room["players"][joined["playerId"]]
        target["x"], target["y"], target["facing_x"] = 230, 100, -1
        await first.send_json({"type": "special", "slot": 1})
        await self.wait_for_state(other, lambda value: len(value["walls"]) == 1)
        await other.send_json({"type": "attack"})
        await self.wait_for_state(other, lambda value: len(value["projectiles"]) == 1)
        state = await self.wait_for_state(other, lambda value: len(value["projectiles"]) == 0)
        self.assertEqual(state["players"][0]["hp"], 100)
        room["walls"][0]["until"] = 0
        await self.wait_for_state(other, lambda value: value["players"][1]["attackCooldown"] == 0)
        await other.send_json({"type": "attack"})
        state = await self.wait_for_state(other, lambda value: value["players"][0]["hp"] == 95)
        self.assertEqual(state["walls"], [])

    async def test_late_joiner_spectates_in_normal_mode_until_restart(self):
        first, created = await self.join(create=True)
        await self.join(room=created["room"])
        late, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        state = await self.wait_for_state(late, lambda value: len(value["players"]) == 3)
        view = next(player for player in state["players"] if player["id"] == joined["playerId"])
        self.assertEqual((view["hp"], view["spectator"], state["phase"]), (0, True, "playing"))
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(late, lambda value: value["phase"] == "playing" and all(player["hp"] == 100 for player in value["players"]))
        self.assertFalse(next(player for player in state["players"] if player["id"] == joined["playerId"])["spectator"])

    async def test_join_after_round_finished_waits_for_next_round(self):
        first, created = await self.join(create=True)
        await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        room["phase"] = "finished"
        room["winner"] = "Slime 1"
        late, joined = await self.join(room=created["room"])
        state = await self.wait_for_state(late, lambda value: len(value["players"]) == 3)
        self.assertEqual((state["phase"], state["winner"]), ("finished", "Slime 1"))
        self.assertTrue(next(player for player in state["players"] if player["id"] == joined["playerId"])["spectator"])
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(late, lambda value: value["phase"] == "playing")
        self.assertEqual(next(player for player in state["players"] if player["id"] == joined["playerId"])["hp"], 100)

    async def test_team_lobby_winner_late_join_and_next_round(self):
        host, created = await self.join(create=True, team_count=4)
        other, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        state = await self.wait_for_state(host, lambda value: len(value["players"]) == 2)
        self.assertEqual((state["phase"], state["teamCount"], state["hostId"]), ("waiting", 4, created["playerId"]))
        await host.send_json({"type": "start"})
        await host.send_json({"type": "select_team", "team": 1})
        await other.send_json({"type": "select_team", "team": 2})
        await self.wait_for_state(host, lambda value: [p["team"] for p in value["players"]] == [1, 2])
        self.assertEqual(room["phase"], "waiting")
        await other.send_json({"type": "start"})
        await host.send_json({"type": "start"})
        await self.wait_for_state(host, lambda value: value["phase"] == "playing")
        late, late_joined = await self.join(room=created["room"])
        await late.send_json({"type": "select_team", "team": 4})
        state = await self.wait_for_state(late, lambda value: value["players"][-1]["team"] == 4)
        self.assertEqual((state["players"][-1]["hp"], state["players"][-1]["spectator"]), (0, True))
        room["players"][joined["playerId"]]["hp"] = 0
        state = await self.wait_for_state(host, lambda value: value["phase"] == "finished")
        self.assertEqual(state["winner"], "Team 1")
        await host.send_json({"type": "restart"})
        state = await self.wait_for_state(host, lambda value: value["phase"] == "waiting")
        self.assertEqual([p["team"] for p in state["players"]], [1, 2, 4])
        self.assertEqual(next(p for p in state["players"] if p["id"] == late_joined["playerId"])["hp"], 100)
        self.assertTrue(all(not player["spectator"] for player in state["players"]))
        await host.close()
        state = await self.wait_for_state(other, lambda value: value["hostId"] == joined["playerId"])
        self.assertEqual(state["phase"], "waiting")

    async def test_teammate_projectiles_do_not_damage_or_slow(self):
        host, created = await self.join(create=True, slime="frost", team_count=2)
        ally, ally_joined = await self.join(room=created["room"])
        enemy, enemy_joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        await host.send_json({"type": "select_team", "team": 1})
        await ally.send_json({"type": "select_team", "team": 1})
        await enemy.send_json({"type": "select_team", "team": 2})
        await self.wait_for_state(host, lambda value: [p["team"] for p in value["players"]] == [1, 1, 2])
        room["players"][ally_joined["playerId"]]["x"] = 150
        room["players"][ally_joined["playerId"]]["y"] = 100
        room["players"][enemy_joined["playerId"]]["x"] = 220
        room["players"][enemy_joined["playerId"]]["y"] = 100
        await host.send_json({"type": "start"})
        await self.wait_for_state(host, lambda value: value["phase"] == "playing")
        await host.send_json({"type": "special", "slot": 1})
        state = await self.wait_for_state(host, lambda value: value["players"][2]["hp"] == 90)
        self.assertEqual(state["players"][1]["hp"], 100)
        self.assertEqual(room["players"][ally_joined["playerId"]]["slow_until"], 0)
        self.assertGreater(room["players"][enemy_joined["playerId"]]["slow_until"], 0)

    async def test_tank_ram_and_health_reset_over_websocket(self):
        first, created = await self.join(create=True, slime="tank")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        room["players"][joined["playerId"]]["x"] = 150
        room["players"][joined["playerId"]]["y"] = 100
        state = await self.wait_for_state(first, lambda value: value["phase"] == "playing")
        self.assertEqual((state["players"][0]["hp"], state["players"][0]["maxHp"]), (200, 200))
        await first.send_json({"type": "attack"})
        await self.wait_for_state(first, lambda value: value["players"][1]["hp"] == 95)
        await first.send_json({"type": "special", "slot": 1})
        await first.send_json({"type": "move", "dx": 1, "dy": 0})
        state = await self.wait_for_state(first, lambda value: value["players"][1]["hp"] == 85)
        self.assertTrue(state["players"][0]["ramming"])
        self.assertGreater(state["players"][0]["specialCooldowns"][0], 0)
        room["players"][created["playerId"]]["hp"] = 120
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(first, lambda value: value["phase"] == "playing" and value["players"][0]["hp"] == 200)
        self.assertEqual(state["players"][0]["maxHp"], 200)
        self.assertFalse(state["players"][0]["ramming"])


if __name__ == "__main__":
    unittest.main()
