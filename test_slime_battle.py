import asyncio
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from slime_battle_server import (
    attack, create_app, damage_player, new_player, release_charge, room_state,
    update_rapid_fire, use_special,
)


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

    async def join(self, room="", create=False, slime="bubble"):
        connection = await self.client.ws_connect("/ws")
        self.connections.append(connection)
        await connection.send_json({
            "type": "join", "room": room, "create": create, "slime": slime,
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


if __name__ == "__main__":
    unittest.main()
