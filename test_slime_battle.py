import asyncio
import json
import math
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from slime_battle_server import (
    add_public_bot,
    pick_public_team,
    update_public_room,
    check_restart_votes,
    restart_round,
    update_profile,
    votes_needed,
    arena_size,
    MAPS,
    choose_next_map,
    map_obstacles,
    point_segment_distance,
    player_view,
    spawn_point,
    vote_for_map,
    add_public_bot, attack, begin_boss_round, blocked_by_wall, broadcast, choose_boss, create_app, damage_player,
    finish_if_one_left, fly_step, game_loop, move_player, new_player, player_speed,
    release_ability, release_charge, room_state, update_boss_pick, update_bot, update_hazards, update_laser, update_public_room,
    update_shadow, update_scythe, update_launch,
    update_rapid_fire, update_slash, update_zones, use_special, validate_player_name,
)


class NetworkUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_projectile_is_removed_when_it_hits_a_map_obstacle(self):
        shooter = new_player("shooter", "Shooter", "bubble", (180, 100))
        target = new_player("target", "Target", "bubble", (250, 100))
        room = {
            "phase": "playing", "winner": None, "map_id": "ruins",
            "players": {"shooter": shooter, "target": target},
            "projectiles": [], "walls": [], "zones": [],
        }
        attack(room, shooter, 99)
        with patch("slime_battle_server.time.monotonic", side_effect=[99.9, 100, 100]), \
                patch("slime_battle_server.broadcast", new_callable=AsyncMock), \
                patch("slime_battle_server.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await game_loop({"rooms": {"room": room}})
        self.assertEqual(room["projectiles"], [])
        self.assertEqual(target["hp"], 100)

    async def test_bot_stops_moving_when_melee_attack_ends_round(self):
        bot = new_player("bot", "Bot", "zone", (100, 100))
        bot["bot"] = True
        human = new_player("human", "Human", "bubble", (150, 100))
        human["hp"] = 3
        room = {
            "phase": "playing", "winner": None, "players": {"bot": bot, "human": human},
            "projectiles": [], "walls": [], "zones": [],
        }
        with patch("slime_battle_server.time.monotonic", side_effect=[100, 100.1, 100.1]), \
                patch("slime_battle_server.move_player") as move, \
                patch("slime_battle_server.broadcast", new_callable=AsyncMock), \
                patch("slime_battle_server.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await game_loop({"rooms": {"room": room}})
        self.assertEqual(room["phase"], "finished")
        move.assert_not_called()

    async def test_dash_uses_triple_speed_until_its_duration_ends(self):
        knight = new_player("knight", "Knight", "knight", (100, 100))
        target = new_player("target", "Target", "bubble", (300, 100))
        room = {
            "phase": "playing", "winner": None, "players": {"knight": knight, "target": target},
            "projectiles": [], "walls": [], "zones": [],
        }
        use_special(room, knight, 1, 100)
        knight["dx"] = -1
        for now, expected_dx in ((100.99, 48), (101, -16)):
            with self.subTest(now=now), \
                    patch("slime_battle_server.time.monotonic", side_effect=[now - 0.1, now, now]), \
                    patch("slime_battle_server.move_player") as move, \
                    patch("slime_battle_server.broadcast", new_callable=AsyncMock), \
                    patch("slime_battle_server.asyncio.sleep", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await game_loop({"rooms": {"room": room}})
                self.assertAlmostEqual(move.call_args_list[0].args[2], expected_dx)
                self.assertEqual(move.call_args_list[0].args[3], 0)

    async def test_slow_player_does_not_hold_up_other_players_or_rooms(self):
        slow_started = asyncio.Event()
        release_slow = asyncio.Event()

        async def slow_send(_message):
            slow_started.set()
            await release_slow.wait()

        slow = new_player("slow", "Slow", "bubble", (100, 100))
        fast = new_player("fast", "Fast", "bubble", (200, 100))
        other = new_player("other", "Other", "bubble", (300, 100))
        slow["ws"] = Mock(closed=False, send_str=AsyncMock(side_effect=slow_send))
        fast["ws"] = Mock(closed=False, send_str=AsyncMock())
        other["ws"] = Mock(closed=False, send_str=AsyncMock())
        room = {"phase": "waiting", "winner": None, "players": {"slow": slow, "fast": fast}, "projectiles": []}
        other_room = {"phase": "waiting", "winner": None, "players": {"other": other}, "projectiles": []}
        try:
            await asyncio.wait_for(broadcast(room), 0.1)
            await asyncio.wait_for(slow_started.wait(), 0.1)
            await asyncio.wait_for(broadcast(other_room), 0.1)
            await asyncio.sleep(0)
            self.assertEqual(fast["ws"].send_str.await_count, 1)
            self.assertEqual(other["ws"].send_str.await_count, 1)
            for position in (110, 120, 130):
                slow["x"] = position
                await broadcast(room)
            release_slow.set()
            await asyncio.wait_for(slow["state_send_task"], 0.1)
            sent = slow["ws"].send_str.await_args_list
            self.assertEqual(len(sent), 2)
            self.assertEqual(json.loads(sent[-1].args[0])["players"][0]["x"], 130)
        finally:
            release_slow.set()
            for player in (slow, fast, other):
                task = player.get("state_send_task")
                if task:
                    await task

    async def test_thirty_hz_tick_accounts_for_work_time(self):
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)
            if len(sleeps) == 2:
                raise asyncio.CancelledError

        with patch("slime_battle_server.time.monotonic", side_effect=[0, 0, 0.01, 0.04, 0.09]), \
                patch("slime_battle_server.asyncio.sleep", side_effect=fake_sleep):
            with self.assertRaises(asyncio.CancelledError):
                await game_loop({"rooms": {}})
        self.assertAlmostEqual(sleeps[0], 1 / 30 - 0.01)
        self.assertEqual(sleeps[1], 0)

    async def test_state_packet_is_compact_and_cooldowns_stay_positive(self):
        player = new_player("player", "Slime", "master", (100, 100))
        player["ws"] = Mock(closed=False, send_str=AsyncMock())
        player["facing_x"] = 0.7071067811865475
        player["facing_y"] = 0.7071067811865475
        player["attack_ready"] = 100.001
        player["special_ready"] = [101.123456789, 102.123456789]
        player["charge_started"] = 99.123456789
        room = {"phase": "playing", "winner": None, "players": {"player": player}, "projectiles": []}

        with patch("slime_battle_server.time.monotonic", return_value=100):
            await broadcast(room)
        await player["state_send_task"]
        message = player["ws"].send_str.call_args.args[0]
        state = json.loads(message)
        view = state["players"][0]
        self.assertEqual(view["attackCooldown"], 0.01)
        self.assertEqual(view["facing_x"], 0.707)
        self.assertEqual(view["chargeProgress"], 0.438)
        legacy = json.loads(message)
        legacy_view = legacy["players"][0]
        legacy_view.update({
            "facing_x": player["facing_x"], "facing_y": player["facing_y"],
            "attackCooldown": player["attack_ready"] - 100,
            "specialCooldowns": [ready - 100 for ready in player["special_ready"]],
            "chargeProgress": (100 - player["charge_started"]) / 2,
        })
        self.assertLess(len(message.encode()), len(json.dumps(legacy).encode()) * 0.8)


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


class PublicRoomTests(unittest.TestCase):
    def setUp(self):
        human = new_player("human", "Bot 1", "bubble", (100, 100))
        human["spawn_index"] = 0
        self.room = {
            "public": True, "phase": "waiting", "winner": None, "teamCount": 0,
            "players": {"human": human}, "projectiles": [], "walls": [], "zones": [],
            "many_humans_since": None, "bot_fill_since": None, "finished_since": None,
        }

    def add_human(self, player_id):
        used = {player["spawn_index"] for player in self.room["players"].values()}
        index = next(index for index in range(12) if index not in used)
        player = new_player(player_id, player_id, "bubble", (100, 100))
        player["spawn_index"] = index
        self.room["players"][player_id] = player

    def bots(self):
        return [player for player in self.room["players"].values() if player.get("bot")]

    def test_bots_choose_random_existing_characters(self):
        with patch("slime_battle_server.secrets.choice", side_effect=["knight", "tank"]) as choose:
            add_public_bot(self.room)
            add_public_bot(self.room)
        self.assertEqual([bot["slime"] for bot in self.bots()], ["knight", "tank"])
        self.assertEqual([bot["max_hp"] for bot in self.bots()], [100, 200])
        self.assertEqual(choose.call_count, 2)

    def test_fill_remove_and_refill_bots_at_time_boundaries(self):
        update_public_room(self.room, 100)
        update_public_room(self.room, 104.99)
        self.assertEqual(len(self.bots()), 0)
        update_public_room(self.room, 105)
        self.assertEqual(len(self.bots()), 2)
        self.assertEqual(self.room["phase"], "playing")
        self.assertEqual(len({player["name"].casefold() for player in self.room["players"].values()}), 3)
        self.assertEqual(len({player["spawn_index"] for player in self.room["players"].values()}), 3)

        for player_id in ("human2", "human3", "human4"):
            self.add_human(player_id)
        update_public_room(self.room, 110)
        update_public_room(self.room, 129.99)
        self.assertEqual(len(self.bots()), 2)
        update_public_room(self.room, 130)
        self.assertEqual(len(self.bots()), 0)
        update_public_room(self.room, 150)
        self.assertEqual(len(self.bots()), 0)
        del self.room["players"]["human4"]
        update_public_room(self.room, 151)
        update_public_room(self.room, 155.99)
        self.assertEqual(len(self.bots()), 0)
        update_public_room(self.room, 156)
        self.assertEqual(len(self.bots()), 2)
        self.assertTrue(all(bot["hp"] == bot["max_hp"] and not bot["spectator"] for bot in self.bots()))

    def test_removal_timer_resets_when_human_count_drops(self):
        update_public_room(self.room, 0)
        update_public_room(self.room, 5)
        for player_id in ("human2", "human3", "human4"):
            self.add_human(player_id)
        update_public_room(self.room, 10)
        del self.room["players"]["human4"]
        update_public_room(self.room, 25)
        self.add_human("human4")
        update_public_room(self.room, 26)
        update_public_room(self.room, 30)
        self.assertEqual(len(self.bots()), 2)
        update_public_room(self.room, 46)
        self.assertEqual(len(self.bots()), 0)

    def test_bots_join_even_if_four_humans_arrive_before_fill(self):
        for player_id in ("human2", "human3", "human4"):
            self.add_human(player_id)
        update_public_room(self.room, 0)
        update_public_room(self.room, 5)
        self.assertEqual(len(self.bots()), 2)
        update_public_room(self.room, 19.99)
        self.assertEqual(len(self.bots()), 2)
        update_public_room(self.room, 20)
        self.assertEqual(len(self.bots()), 0)

    def test_public_round_restarts_with_spectators_and_bots(self):
        update_public_room(self.room, 0)
        update_public_room(self.room, 5)
        self.add_human("late")
        late = self.room["players"]["late"]
        late["hp"] = 0
        late["spectator"] = True
        self.room["phase"] = "finished"
        self.room["winner"] = "Bot 2"
        update_public_room(self.room, 10)
        update_public_room(self.room, 14.99)
        self.assertEqual(self.room["phase"], "finished")
        update_public_room(self.room, 15)
        self.assertEqual(self.room["phase"], "playing")
        self.assertTrue(all(player["hp"] == player["max_hp"] and not player["spectator"] for player in self.room["players"].values()))
        self.assertEqual(len(self.bots()), 2)

    def test_bots_move_toward_targets_and_fire(self):
        update_public_room(self.room, 0)
        with patch("slime_battle_server.secrets.choice", return_value="bubble"):
            update_public_room(self.room, 5)
        bot = self.bots()[0]
        bot["x"], bot["y"] = 300, 100
        self.bots()[1]["hp"] = 0
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
        self.assertEqual(len(self.room["projectiles"]), 1)
        self.assertEqual(self.room["projectiles"][0]["owner"], bot["id"])
        update_bot(self.room, bot, 10.1)
        self.assertEqual(len(self.room["projectiles"]), 1)

    def test_public_bot_reacts_more_slowly_and_only_dodges_nearby_threats(self):
        bot = new_player("bot", "Bot", "bubble", (300, 250))
        bot["bot"] = True
        bot["attack_ready"] = 100
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 250
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        ball = {"x": 100, "y": 250, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None}
        self.room["projectiles"] = [ball]

        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
        ball["x"] = 180
        update_bot(self.room, bot, 10.34)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
        update_bot(self.room, bot, 10.36)
        self.assertEqual(bot["dx"], 0)
        self.assertEqual(abs(bot["dy"]), 1)

    def test_summoned_minion_keeps_its_existing_reaction_speed(self):
        bot = new_player("bot", "Minion", "bubble", (300, 250))
        bot.update({"bot": True, "minion": True, "attack_ready": 100})
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 250
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        ball = {"x": 100, "y": 250, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None}
        self.room["projectiles"] = [ball]
        update_bot(self.room, bot, 10)
        self.assertEqual(abs(bot["dy"]), 1)
        self.room["projectiles"] = []
        update_bot(self.room, bot, 10.01)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))

    def test_public_bot_can_be_hit_before_its_next_reaction(self):
        bot = new_player("bot", "Bot", "bubble", (300, 250))
        bot.update({"bot": True, "attack_ready": 100})
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 250
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        update_bot(self.room, bot, 10)
        ball = {"x": 150, "y": 250, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None}
        self.room["projectiles"] = [ball]

        hit = False
        for tick in range(1, 11):
            now = 10 + tick / 30
            update_bot(self.room, bot, now)
            move_player(self.room, bot, bot["dx"] * 160 / 30, bot["dy"] * 160 / 30, now)
            ball["x"] += ball["speed"] / 30
            if math.hypot(bot["x"] - ball["x"], bot["y"] - ball["y"]) <= 30:
                hit = True
                break
        self.assertTrue(hit)

    def test_melee_bots_approach_and_use_their_own_attack(self):
        for slime, remaining_hp in (("knight", 91), ("tank", 95), ("zone", 97)):
            with self.subTest(slime=slime):
                bot = new_player("bot", "Bot", slime, (300, 100))
                human = self.room["players"]["human"]
                human["hp"] = 100
                self.room["players"] = {"human": human, "bot": bot}
                self.room["phase"] = "playing"
                update_bot(self.room, bot, 10)
                self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
                self.assertEqual(bot["attack_ready"], 0)
                bot["x"] = 150
                update_bot(self.room, bot, 10.1)
                self.assertEqual(human["hp"], remaining_hp)

    def test_bot_dodges_threats_and_ignores_safe_projectiles(self):
        bot = new_player("bot", "Bot", "bubble", (300, 250))
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 250
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        bot["attack_ready"] = 100
        ball = {"x": 100, "y": 250, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None}
        self.room["projectiles"] = [ball]
        update_bot(self.room, bot, 10)
        self.assertEqual(bot["dx"], 0)
        self.assertEqual(abs(bot["dy"]), 1)
        ball["dx"] = -1
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
        ball["dx"], ball["y"] = 1, 180
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))
        ball["y"], ball["owner"] = 250, "bot"
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (-1, 0))

    def test_bot_dodges_away_from_edges_and_walls(self):
        bot = new_player("bot", "Bot", "bubble", (300, 475))
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 475
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        bot["attack_ready"] = 100
        self.room["projectiles"] = [
            {"x": 100, "y": 475, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None},
        ]
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (0, -1))
        bot["y"] = human["y"] = self.room["projectiles"][0]["y"] = 250
        self.room["walls"] = [
            {"owner": "human", "team": None, "x1": 0, "y1": 300, "x2": 800, "y2": 300, "until": 20},
        ]
        update_bot(self.room, bot, 10)
        self.assertEqual((bot["dx"], bot["dy"]), (0, -1))

    def test_bot_avoids_an_incoming_slime_ball(self):
        bot = new_player("bot", "Bot", "bubble", (300, 250))
        human = self.room["players"]["human"]
        human["x"], human["y"] = 100, 250
        self.room["players"] = {"human": human, "bot": bot}
        self.room["phase"] = "playing"
        bot["attack_ready"] = 100
        ball = {"x": 150, "y": 250, "dx": 1, "dy": 0, "speed": 300, "owner": "human", "team": None}
        self.room["projectiles"] = [ball]
        for tick in range(20):
            now = 10 + tick / 30
            update_bot(self.room, bot, now)
            move_player(self.room, bot, bot["dx"] * 160 / 30, bot["dy"] * 160 / 30, now)
            ball["x"] += ball["speed"] / 30
            self.assertGreater(math.hypot(bot["x"] - ball["x"], bot["y"] - ball["y"]), 27)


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
        self.assertEqual(self.front["hp"], 91)
        self.assertEqual(self.behind["hp"], 100)
        self.assertEqual(self.far["hp"], 100)
        self.assertEqual(self.knight["hp"], 100)
        self.assertEqual(self.room["projectiles"], [])
        self.assertEqual(self.knight["slash_x"], 1)

        attack(self.room, self.knight, 10.1)
        self.assertEqual(self.front["hp"], 91)
        self.knight["facing_x"] = -1
        attack(self.room, self.knight, 11)
        self.assertEqual(self.behind["hp"], 91)

    def test_sword_follows_knight_and_hits_each_target_once_per_swing(self):
        attack(self.room, self.knight, 10)
        self.knight["x"] = 140
        self.knight["facing_x"] = -1
        update_slash(self.room, self.knight, 10.1)
        self.assertEqual(self.far["hp"], 91)
        self.assertEqual(self.front["hp"], 91)
        self.assertEqual(self.behind["hp"], 100)
        self.far["x"] = 250
        update_slash(self.room, self.knight, 10.15)
        self.far["x"] = 200
        update_slash(self.room, self.knight, 10.2)
        self.assertEqual(self.far["hp"], 91)
        self.behind["x"] = 160
        update_slash(self.room, self.knight, 10.25)
        self.assertEqual(self.behind["hp"], 100)
        self.knight["facing_x"] = 1
        attack(self.room, self.knight, 10.6)
        self.assertEqual(self.front["hp"], 82)
        self.assertEqual(self.far["hp"], 82)
        self.assertEqual(self.behind["hp"], 91)

    def test_sword_does_not_hit_allies_or_continue_after_knight_dies(self):
        self.room["teamCount"] = 2
        self.knight["team"] = self.front["team"] = 1
        self.behind["team"] = self.far["team"] = 2
        attack(self.room, self.knight, 10)
        self.assertEqual(self.front["hp"], 100)
        self.knight["hp"] = 0
        self.far["x"] = 150
        update_slash(self.room, self.knight, 10.1)
        self.assertEqual(self.far["hp"], 100)

    def test_dash_uses_facing_direction_and_has_a_five_second_cooldown(self):
        self.knight["facing_x"] = 0
        self.knight["facing_y"] = -1
        use_special(self.room, self.knight, 1, 10)
        self.assertEqual(self.room["projectiles"], [])
        self.assertEqual((self.knight["dash_x"], self.knight["dash_y"]), (0, -1))
        self.assertEqual((self.knight["dash_until"], self.knight["special_ready"][0]), (11, 15))
        self.knight["facing_x"], self.knight["facing_y"] = 1, 0
        use_special(self.room, self.knight, 1, 14.99)
        self.assertEqual((self.knight["dash_until"], self.knight["dash_x"]), (11, 0))
        use_special(self.room, self.knight, 1, 15)
        self.assertEqual((self.knight["dash_until"], self.knight["dash_x"]), (16, 1))

    def test_shield_blocks_only_front_damage_for_six_seconds(self):
        use_special(self.room, self.knight, 2, 10)
        self.knight["facing_x"] = -1
        damage_player(self.knight, 5, 11, 1, 0)
        self.assertEqual(self.knight["hp"], 98.5)
        damage_player(self.knight, 5, 11, -1, 0)
        self.assertEqual(self.knight["hp"], 93.5)
        damage_player(self.knight, 5, 15.99, 1, 0)
        self.assertEqual(self.knight["hp"], 92)
        damage_player(self.knight, 5, 16, 1, 0)
        self.assertEqual(self.knight["hp"], 87)

    def test_bubble_shield_still_blocks_all_damage(self):
        use_special(self.room, self.front, 1, 10)
        damage_player(self.front, 20, 11, -1, 0)
        self.assertEqual(self.front["hp"], 100)

    def test_bubble_shield_recharges_after_fourteen_seconds(self):
        use_special(self.room, self.front, 1, 10)
        damage_player(self.front, 5, 12.99, -1, 0)
        damage_player(self.front, 5, 13, -1, 0)
        self.assertEqual(self.front["hp"], 95)
        use_special(self.room, self.front, 1, 23.99)
        self.assertEqual(self.front["shield_until"], 13)
        with patch("slime_battle_server.time.monotonic", return_value=23):
            view = next(player for player in room_state(self.room)["players"] if player["id"] == "front")
        self.assertEqual(view["specialCooldowns"][0], 1)
        use_special(self.room, self.front, 1, 24)
        self.assertEqual(self.front["shield_until"], 27)
        self.assertEqual(self.front["special_ready"][0], 38)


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
                expected_cooldown = 11.7 if slime == "ember" else 7.7
                self.assertAlmostEqual(view["specialCooldowns"][1], expected_cooldown)
                with patch("slime_battle_server.time.monotonic", return_value=100.7):
                    self.assertIsNone(room_state(self.room)["players"][0]["effect"])

    def test_ember_fireball_damage_and_fire_ring_cooldown(self):
        ember = new_player("ember", "Ember", "ember", (100, 100))
        self.room["players"]["ember"] = ember
        use_special(self.room, ember, 1, 100)
        self.assertEqual(self.room["projectiles"][0]["damage"], 10)
        self.assertEqual(ember["special_ready"][0], 108)
        use_special(self.room, ember, 2, 100)
        self.assertEqual(self.target["hp"], 85)
        use_special(self.room, ember, 2, 111.99)
        self.assertEqual(self.target["hp"], 85)
        use_special(self.room, ember, 2, 112)
        self.assertEqual(self.target["hp"], 70)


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
        self.assertEqual(self.zone["wall_charges"], 1)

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
        use_special(self.room, self.zone, 1, 101)
        wall = self.room["walls"][1]
        self.assertEqual((wall["x1"], wall["y1"], wall["x2"], wall["y2"]), (40, 50, 160, 50))

    def test_two_walls_recharge_together_after_second_placement(self):
        use_special(self.room, self.zone, 1, 100)
        with patch("slime_battle_server.time.monotonic", return_value=101):
            view = room_state(self.room)["players"][0]
        self.assertEqual((view["wallCharges"], view["specialCooldowns"][0]), (1, 0))
        use_special(self.room, self.zone, 1, 105)
        use_special(self.room, self.zone, 1, 116.99)
        self.assertEqual(len(self.room["walls"]), 2)
        with patch("slime_battle_server.time.monotonic", return_value=116):
            view = room_state(self.room)["players"][0]
        self.assertEqual((view["wallCharges"], view["specialCooldowns"][0]), (0, 1))
        with patch("slime_battle_server.time.monotonic", return_value=117):
            view = room_state(self.room)["players"][0]
        self.assertEqual((view["wallCharges"], view["specialCooldowns"][0]), (2, 0))
        use_special(self.room, self.zone, 1, 117)
        self.assertEqual(len(self.room["walls"]), 3)
        self.assertEqual(self.zone["wall_charges"], 1)

    def test_damage_zone_ticks_each_player_and_resets_after_leaving(self):
        use_special(self.room, self.zone, 2, 100)
        update_zones(self.room, 100)
        update_zones(self.room, 100.49)
        self.assertEqual(self.target["hp"], 100)
        update_zones(self.room, 100.5)
        update_zones(self.room, 101)
        self.assertEqual(self.target["hp"], 90)
        self.assertEqual(self.zone["hp"], 100)
        self.target["x"] = 201
        update_zones(self.room, 101.1)
        update_zones(self.room, 102)
        self.assertEqual(self.target["hp"], 90)
        self.target["x"] = 150
        update_zones(self.room, 102)
        update_zones(self.room, 102.5)
        self.assertEqual(self.target["hp"], 85)
        update_zones(self.room, 105)
        self.assertEqual(self.target["hp"], 85)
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
        for slime, slot, expected in (("zone", None, 3), ("knight", None, 9),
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
        self.assertEqual(self.enemy["hp"], 95)
        self.assertFalse(blocked_by_wall(self.room, "ally", (200, 100), (100, 100), 8, 101, owner_team=1))
        self.assertTrue(blocked_by_wall(self.room, "enemy", (200, 100), (100, 100), 8, 101, owner_team=2))

    def test_round_ends_when_only_one_team_has_living_players(self):
        self.enemy["hp"] = 0
        finish_if_one_left(self.room)
        self.assertEqual(self.room["phase"], "finished")
        self.assertEqual(self.room["winner"], "Team 1")
        self.assertEqual(self.ally["hp"], 100)


class NewCharactersTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = new_player("player", "Player", "forest", (100, 100))
        self.enemy = new_player("enemy", "Enemy", "bubble", (150, 100))
        self.player["team"], self.enemy["team"] = 1, 2
        self.room = {"phase": "playing", "teamCount": 2, "winner": None,
                     "players": {"player": self.player, "enemy": self.enemy},
                     "projectiles": [], "walls": [], "zones": [], "hazards": []}

    def change_slime(self, slime):
        self.player = new_player("player", "Player", slime, (100, 100))
        self.player["team"] = 1
        self.room["players"]["player"] = self.player

    async def tick(self, now):
        with patch("slime_battle_server.time.monotonic", side_effect=[now - 0.1, now, now]), \
                patch("slime_battle_server.broadcast", new_callable=AsyncMock), \
                patch("slime_battle_server.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await game_loop({"rooms": {"room": self.room}})

    def test_forest_thorns_and_wild_buff(self):
        use_special(self.room, self.player, 1, 100)
        self.assertEqual(len(self.room["projectiles"]), 24)
        self.assertEqual({ball["damage"] for ball in self.room["projectiles"]}, {4})
        use_special(self.room, self.player, 2, 100)
        self.assertAlmostEqual(player_speed(self.player, 101), 256)
        attack(self.room, self.player, 101)
        self.assertAlmostEqual(self.enemy["hp"], 91.5)
        self.assertEqual(self.player["special_ready"][1], 123)
        self.assertEqual(player_speed(self.player, 107), 160)

    async def test_tsunami_damages_and_pushes(self):
        self.change_slime("water")
        use_special(self.room, self.player, 1, 100)
        await self.tick(100.1)
        self.assertEqual(self.enemy["hp"], 85)
        self.assertGreater(self.enemy["x"], 150)
        self.assertEqual(self.player["special_ready"][0], 115)

    def test_rain_ticks_for_ten_seconds_then_cools_down(self):
        self.change_slime("water")
        self.enemy["hp"] = self.enemy["max_hp"] = 1000
        use_special(self.room, self.player, 2, 100)
        update_zones(self.room, 100)
        for index in range(1, 21):
            update_zones(self.room, 100 + index * 0.5)
        self.assertEqual(self.enemy["hp"], 900)
        self.assertEqual(self.room["zones"], [])
        self.assertEqual(self.player["special_ready"][1], 120)

    def test_shadow_steals_and_summons_allies_in_free_for_all(self):
        self.change_slime("shadow")
        self.room["teamCount"] = 0
        attack(self.room, self.player, 100)
        for now in range(100, 107):
            update_shadow(self.room, self.player, now)
        self.assertEqual(self.player["shadows"], 7)
        self.assertEqual(self.enemy["hp"], 100)
        use_special(self.room, self.player, 2, 107)
        ally = next(player for player in self.room["players"].values() if player.get("minion"))
        self.assertEqual((ally["hp"], ally["pellet_damage"], self.player["shadows"]), (25, 5, 0))
        from slime_battle_server import is_ally
        self.assertTrue(is_ally(self.room, self.player["id"], None, ally))
        self.assertTrue(is_ally(self.room, ally["id"], None, self.player))
        finish_if_one_left(self.room)
        self.assertEqual(self.room["phase"], "playing")
        self.player["shadows"] = 20
        use_special(self.room, self.player, 3, 108)
        self.assertEqual(sorted(p["hp"] for p in self.room["players"].values() if p.get("minion")), [25, 40])

    def test_shadow_steals_on_contact_and_cannot_bypass_rate_by_tapping(self):
        self.change_slime("shadow")
        self.enemy["y"] = 200
        use_special(self.room, self.player, 1, 100)
        update_shadow(self.room, self.player, 101)
        self.assertEqual(self.player["shadows"], 0)
        self.enemy["y"] = 100
        update_shadow(self.room, self.player, 101.1)
        self.assertEqual(self.player["shadows"], 1)
        self.player["shadow_held"] = False
        attack(self.room, self.player, 101.2)
        update_shadow(self.room, self.player, 101.2)
        self.assertEqual(self.player["shadows"], 1)
        update_shadow(self.room, self.player, 102.1)
        self.assertEqual(self.player["shadows"], 2)

    def test_slingshot_charge_and_rock_bounce(self):
        self.change_slime("slingshot")
        use_special(self.room, self.player, 1, 100)
        release_ability(self.room, self.player, 102)
        self.assertEqual(self.player["launch_bounces"], 4)
        self.player["x"] = 775
        update_launch(self.room, self.player, 102.1, 0.1)
        self.assertEqual(self.player["launch_bounces"], 3)
        self.assertLess(self.player["launch_x"], 0)
        use_special(self.room, self.player, 2, 103)
        release_ability(self.room, self.player, 105)
        self.assertEqual((self.room["projectiles"][0]["damage"], self.room["projectiles"][0]["bounces"]), (20, 2))

    async def test_rock_bounces_and_hits_each_enemy_only_once(self):
        self.change_slime("slingshot")
        use_special(self.room, self.player, 2, 100)
        release_ability(self.room, self.player, 102)
        for index in range(1, 17):
            await self.tick(102 + index * 0.1)
            if index == 8:
                self.assertEqual(self.room["projectiles"][0]["bounces"], 1)
        self.assertEqual(self.enemy["hp"], 80)

    async def test_coal_smoke_and_burning_damage(self):
        self.change_slime("coal")
        self.enemy["hp"] = self.enemy["max_hp"] = 200
        use_special(self.room, self.player, 1, 100)
        update_zones(self.room, 100)
        update_zones(self.room, 100.3)
        self.assertEqual(self.enemy["hp"], 197)
        self.room["zones"] = []
        use_special(self.room, self.player, 2, 101)
        await self.tick(101.1)
        hp = self.enemy["hp"]
        self.assertLess(hp, 197)
        for time_value in (102.1, 103.1, 104.1):
            await self.tick(time_value)
        self.assertEqual(self.enemy["hp"], hp - 9)

    def test_demolition_explosives_and_c4_rearm(self):
        self.change_slime("demolition")
        attack(self.room, self.player, 100)
        self.assertEqual((self.room["projectiles"][0]["damage"], self.room["projectiles"][0]["speed"]), (7, 200))
        use_special(self.room, self.player, 1, 100)
        update_hazards(self.room, 101.9)
        self.assertEqual(self.enemy["hp"], 100)
        update_hazards(self.room, 102)
        self.assertEqual(self.enemy["hp"], 85)
        use_special(self.room, self.player, 2, 103)
        use_special(self.room, self.player, 2, 104)
        update_hazards(self.room, 104)
        self.assertEqual(self.enemy["hp"], 65)
        self.assertEqual(self.player["special_ready"][1], 119)

    async def test_demolition_attack_explodes_nearby(self):
        self.change_slime("demolition")
        other = new_player("other", "Other", "bubble", (150, 140))
        other["team"] = 2
        self.room["players"]["other"] = other
        attack(self.room, self.player, 100)
        await self.tick(100.1)
        await self.tick(100.2)
        self.assertEqual((self.enemy["hp"], other["hp"]), (93, 93))

    def test_reaper_scythe_summon_and_uncapped_life_leech(self):
        self.change_slime("reaper")
        use_special(self.room, self.player, 1, 100)
        for time_value in (100.1, 101.1, 102):
            update_scythe(self.room, self.player, time_value)
        self.assertEqual(self.enemy["hp"], 60)
        use_special(self.room, self.player, 3, 102)
        self.assertEqual((self.enemy["hp"], self.player["hp"]), (48, 312))
        use_special(self.room, self.player, 2, 103)
        release_ability(self.room, self.player, 103.1)
        self.assertEqual([p["hp"] for p in self.room["players"].values() if p.get("minion")], [25, 25, 25])
        self.player["special_ready"][1] = 0
        use_special(self.room, self.player, 2, 104)
        release_ability(self.room, self.player, 105.5)
        self.assertEqual(sorted(p["hp"] for p in self.room["players"].values() if p.get("minion")), [25, 25, 25, 30, 30])


class NinjaTests(unittest.TestCase):
    def setUp(self):
        self.ninja = new_player("ninja", "Ninja", "ninja", (100, 100))
        self.enemy = new_player("enemy", "Enemy", "frost", (300, 100))
        self.ninja["team"], self.enemy["team"] = 1, 2
        self.room = {
            "phase": "playing", "teamCount": 2, "winner": None,
            "players": {"ninja": self.ninja, "enemy": self.enemy},
            "projectiles": [], "walls": [], "zones": [],
        }

    def test_health_and_speed(self):
        self.assertEqual((self.ninja["hp"], self.ninja["max_hp"]), (80, 80))
        self.assertAlmostEqual(player_speed(self.ninja, 100), 224)

    def test_smoke_makes_invisible_and_doubles_speed_for_two_seconds(self):
        use_special(self.room, self.ninja, 1, 100)
        self.assertTrue(player_view(self.ninja, 101.99)["invisible"])
        self.assertEqual(player_speed(self.ninja, 101.99), 320)
        self.assertNotIn("invisible", player_view(self.ninja, 102))
        self.assertAlmostEqual(player_speed(self.ninja, 102), 224)
        self.assertEqual(self.ninja["special_ready"][0], 112)

    def test_taking_damage_reveals_ninja(self):
        use_special(self.room, self.ninja, 1, 100)
        damage_player(self.ninja, 5, 101, -1, 0)
        self.assertNotIn("invisible", player_view(self.ninja, 101))
        self.assertAlmostEqual(player_speed(self.ninja, 101), 224)

    def test_kunai_wave_fires_five_kunai_for_three_damage(self):
        use_special(self.room, self.ninja, 2, 100)
        kunai = self.room["projectiles"]
        self.assertEqual(len(kunai), 5)
        self.assertEqual({ball["damage"] for ball in kunai}, {3})
        self.assertEqual({ball["kind"] for ball in kunai}, {"kunai"})
        self.assertEqual(len({round(ball["dy"], 3) for ball in kunai}), 5)
        self.assertEqual(self.ninja["special_ready"][1], 110)


class SniperTests(unittest.TestCase):
    def setUp(self):
        self.sniper = new_player("sniper", "Sniper", "sniper", (100, 100))
        self.enemy = new_player("enemy", "Enemy", "frost", (400, 100))
        self.room = {
            "phase": "playing", "teamCount": 0, "winner": None,
            "players": {"sniper": self.sniper, "enemy": self.enemy},
            "projectiles": [], "walls": [], "zones": [],
        }

    def test_normal_attack_is_fast_weak_and_slow_to_reload(self):
        attack(self.room, self.sniper, 100)
        ball = self.room["projectiles"][0]
        self.assertEqual((ball["damage"], round(ball["speed"])), (2, 900))
        attack(self.room, self.sniper, 100.9)
        self.assertEqual(len(self.room["projectiles"]), 1)
        attack(self.room, self.sniper, 101)
        self.assertEqual(len(self.room["projectiles"]), 2)

    def test_scope_shot_does_20_damage_at_quadruple_speed_then_cools_down(self):
        use_special(self.room, self.sniper, 1, 100)
        self.assertTrue(player_view(self.sniper, 100)["scoped"])
        attack(self.room, self.sniper, 100.1)
        ball = self.room["projectiles"][0]
        self.assertEqual((ball["damage"], ball["speed"]), (20, 1200))
        self.assertNotIn("scoped", player_view(self.sniper, 100.2))
        self.assertAlmostEqual(self.sniper["special_ready"][0], 108.1)

    def test_scope_can_be_cancelled_with_special_again(self):
        use_special(self.room, self.sniper, 1, 100)
        use_special(self.room, self.sniper, 1, 101)
        self.assertFalse(self.sniper["scoped"])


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

    def test_ram_speed_duration_team_and_cooldown(self):
        second_enemy = new_player("second", "Second", "ember", (185, 100))
        second_enemy["team"] = 2
        self.room["players"]["second"] = second_enemy
        use_special(self.room, self.tank, 2, 100)
        self.assertEqual(self.tank["special_ready"][1], 0)
        use_special(self.room, self.tank, 1, 100)
        self.assertEqual((self.tank["ram_until"], self.tank["special_ready"][0]), (103, 115))
        self.assertEqual(player_speed(self.tank, 102.99), 240)
        self.assertEqual(player_speed(self.tank, 103), 120)
        self.tank["slow_until"] = 101
        self.assertEqual(player_speed(self.tank, 100.5), 120)
        self.assertEqual(player_speed(self.tank, 103), 120)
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
        use_special(self.room, self.tank, 1, 114.9)
        self.assertEqual(self.tank["ram_until"], 103)
        use_special(self.room, self.tank, 1, 115)
        self.tank["x"] = 100
        move_player(self.room, self.tank, 30, 0, 115.1)
        self.assertEqual(self.enemy["hp"], 80)

    def test_ram_hits_again_only_after_separation(self):
        use_special(self.room, self.tank, 1, 100)
        move_player(self.room, self.tank, 30, 0, 100.1)
        move_player(self.room, self.tank, 5, 0, 100.2)
        self.assertEqual(self.enemy["hp"], 90)
        move_player(self.room, self.tank, -30, 0, 100.3)
        move_player(self.room, self.tank, 20, 0, 100.4)
        self.assertEqual(self.enemy["hp"], 80)
        move_player(self.room, self.enemy, 100, 0, 100.5)
        move_player(self.room, self.enemy, -100, 0, 100.6)
        move_player(self.room, self.tank, 5, 0, 100.7)
        self.assertEqual(self.enemy["hp"], 70)
        self.assertEqual(self.ally["hp"], 100)

    def test_tank_takes_double_damage_only_during_ram(self):
        damage_player(self.tank, 5, 99, -1, 0)
        use_special(self.room, self.tank, 1, 100)
        damage_player(self.tank, 5, 100, -1, 0)
        damage_player(self.tank, 5, 102.99, -1, 0)
        damage_player(self.tank, 5, 103, -1, 0)
        self.assertEqual(self.tank["hp"], 170)
        damage_player(self.ally, 5, 101, -1, 0)
        self.assertEqual(self.ally["hp"], 95)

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

    async def join(self, room="", create=False, slime="bubble", team_count=0, name="", quick=False, mode="normal"):
        connection = await self.client.ws_connect("/ws")
        self.connections.append(connection)
        await connection.send_json({
            "type": "join", "room": room, "create": create, "slime": slime, "teamCount": team_count,
            "name": name,
            "quickJoin": quick,
            "mode": mode,
        })
        return connection, await connection.receive_json(timeout=3)

    async def wait_for_state(self, connection, predicate):
        async with asyncio.timeout(3):
            while True:
                message = await connection.receive_json()
                if message.get("type") == "state" and predicate(message):
                    return message

    async def test_shadow_steals_promptly_when_enemy_enters_beam(self):
        shadow, created = await self.join(create=True, slime="shadow")
        _, enemy = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        await shadow.send_json({"type": "special", "slot": 1})
        await self.wait_for_state(shadow, lambda state: any(
            player["id"] == created["playerId"] and player.get("shadowBeam") for player in state["players"]))
        await asyncio.sleep(1.2)
        room["players"][enemy["playerId"]]["x"] = 300
        state = await asyncio.wait_for(self.wait_for_state(shadow, lambda value: any(
            player["id"] == created["playerId"] and player.get("shadows") == 1
            for player in value["players"])), timeout=0.5)
        self.assertEqual(next(player["shadows"] for player in state["players"]
                              if player["id"] == created["playerId"]), 1)

    async def test_map_vote_updates_and_leaving_removes_vote(self):
        first, created = await self.join(create=True, name="First")
        second, joined = await self.join(room=created["room"], name="Second")
        room = self.app["rooms"][created["room"]]
        room["phase"] = "finished"
        room["winner"] = "First"
        await second.send_json({"type": "vote_map", "map": "ruins"})
        state = await self.wait_for_state(first, lambda value: value.get("mapVotes", {}).get(joined["playerId"]) == "ruins")
        self.assertEqual(len(state["mapChoices"]), 4)
        await second.send_json({"type": "vote_map", "map": "garden"})
        await self.wait_for_state(first, lambda value: value.get("mapVotes", {}).get(joined["playerId"]) == "garden")
        await second.close()
        await self.wait_for_state(first, lambda value: value["phase"] == "finished" and not value["mapVotes"])

    async def test_quick_join_bots_late_join_restart_and_cleanup(self):
        private, private_room = await self.join(create=True, name="Private")
        first, created = await self.join(quick=True, name="Public1")
        self.assertTrue(created["public"])
        self.assertNotEqual(created["room"], private_room["room"])
        room = self.app["rooms"][created["room"]]
        room["bot_fill_since"] = time.monotonic() - 5
        state = await self.wait_for_state(first, lambda value: sum(player["isBot"] for player in value["players"]) == 2)
        self.assertEqual(state["phase"], "playing")
        self.assertTrue(state["public"])
        second, joined = await self.join(quick=True, name="Public2")
        self.assertEqual(joined["room"], created["room"])
        state = await self.wait_for_state(second, lambda value: len(value["players"]) == 4)
        self.assertTrue(next(player for player in state["players"] if player["id"] == joined["playerId"])["spectator"])
        room["phase"] = "finished"
        room["winner"] = "Bot 1"
        room["finished_since"] = time.monotonic() - 5
        state = await self.wait_for_state(
            second,
            lambda value: value["phase"] == "playing" and len(value["players"]) == 4
            and not next(player for player in value["players"] if player["id"] == joined["playerId"])["spectator"],
        )
        self.assertFalse(next(player for player in state["players"] if player["id"] == joined["playerId"])["spectator"])
        await first.close()
        await self.wait_for_state(second, lambda value: value["hostId"] == joined["playerId"])
        await second.close()
        async with asyncio.timeout(1):
            while created["room"] in self.app["rooms"]:
                await asyncio.sleep(0.01)
        self.assertIn(private_room["room"], self.app["rooms"])
        await private.close()

    async def test_quick_join_finds_another_room_when_public_room_is_full(self):
        _, created = await self.join(quick=True)
        for _ in range(11):
            _, joined = await self.join(quick=True)
            self.assertEqual(joined["room"], created["room"])
        _, overflow = await self.join(quick=True)
        self.assertNotEqual(overflow["room"], created["room"])
        self.assertTrue(overflow["public"])

    async def test_bots_join_active_public_round_if_people_join_first(self):
        first, created = await self.join(quick=True)
        await self.join(quick=True)
        room = self.app["rooms"][created["room"]]
        room["bot_fill_since"] = time.monotonic() - 5
        state = await self.wait_for_state(first, lambda value: sum(player["isBot"] for player in value["players"]) == 2)
        self.assertEqual(state["phase"], "playing")
        self.assertTrue(all(player["hp"] > 0 and not player["spectator"] for player in state["players"] if player["isBot"]))

    async def test_public_bot_attacks_player_over_websocket(self):
        first, created = await self.join(quick=True)
        room = self.app["rooms"][created["room"]]
        with patch("slime_battle_server.secrets.choice", return_value="bubble"):
            room["bot_fill_since"] = time.monotonic() - 5
            await self.wait_for_state(first, lambda value: sum(player["isBot"] for player in value["players"]) == 2)
        bots = [player for player in room["players"].values() if player.get("bot")]
        bots[0]["x"], bots[0]["y"] = 250, 100
        bots[0]["attack_ready"] = 0
        bots[1]["hp"] = 0
        state = await self.wait_for_state(first, lambda value: value["players"][0]["hp"] < 100)
        self.assertEqual(state["players"][0]["hp"], 95)

    async def test_state_updates_stay_within_each_room(self):
        first, created_a = await self.join(create=True, name="Alpha")
        second, joined_a = await self.join(room=created_a["room"], name="Bravo")
        third, created_b = await self.join(create=True, name="Charlie")
        fourth, joined_b = await self.join(room=created_b["room"], name="Delta")
        for connection, expected in (
            (first, {created_a["playerId"], joined_a["playerId"]}),
            (second, {created_a["playerId"], joined_a["playerId"]}),
            (third, {created_b["playerId"], joined_b["playerId"]}),
            (fourth, {created_b["playerId"], joined_b["playerId"]}),
        ):
            await self.wait_for_state(connection, lambda state: len(state["players"]) == 2)
            for _ in range(3):
                state = await self.wait_for_state(connection, lambda value: True)
                self.assertEqual({player["id"] for player in state["players"]}, expected)

    async def test_disconnect_cancels_stalled_state_sender(self):
        connection, created = await self.join(create=True)
        player = self.app["rooms"][created["room"]]["players"][created["playerId"]]
        started = asyncio.Event()

        async def stalled_send(_message):
            started.set()
            await asyncio.Event().wait()

        with patch.object(player["ws"], "send_str", side_effect=stalled_send):
            await asyncio.wait_for(started.wait(), 1)
            task = player["state_send_task"]
            await connection.close()
            async with asyncio.timeout(1):
                while created["room"] in self.app["rooms"]:
                    await asyncio.sleep(0.01)
            self.assertTrue(task.cancelled())

    async def test_ember_hot_shot_deals_ten_damage(self):
        first, created = await self.join(create=True, slime="ember")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        room["players"][joined["playerId"]]["x"] = 180
        room["players"][joined["playerId"]]["y"] = 100
        await first.send_json({"type": "special", "slot": 1})
        state = await self.wait_for_state(
            first, lambda value: len(value["players"]) >= 2 and value["players"][1]["hp"] < 100
        )
        self.assertEqual(state["players"][1]["hp"], 90)

    async def test_knight_sword_hits_enemy_entering_during_swing(self):
        first, created = await self.join(create=True, slime="knight")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        target = room["players"][joined["playerId"]]
        target["x"], target["y"] = 200, 100
        await first.send_json({"type": "attack"})
        state = await self.wait_for_state(first, lambda value: value["players"][0]["slashing"])
        self.assertEqual(state["players"][1]["hp"], 100)
        target["x"] = 150
        state = await self.wait_for_state(first, lambda value: value["players"][1]["hp"] < 100)
        self.assertEqual(state["players"][1]["hp"], 91)
        state = await self.wait_for_state(first, lambda value: not value["players"][0]["slashing"])
        self.assertEqual(state["players"][1]["hp"], 91)

    async def test_knight_dash_moves_without_input_and_does_not_damage(self):
        first, created = await self.join(create=True, slime="knight")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        knight = room["players"][created["playerId"]]
        target = room["players"][joined["playerId"]]
        target["x"], target["y"] = 150, 100
        await first.send_json({"type": "special", "slot": 1})
        await first.send_json({"type": "move", "dx": -1, "dy": 0})
        state = await self.wait_for_state(first, lambda value: value["players"][0]["x"] > 220)
        self.assertEqual(state["players"][1]["hp"], 100)
        self.assertEqual(state["projectiles"], [])
        self.assertGreater(state["players"][0]["specialCooldowns"][0], 0)
        knight["dash_until"] = time.monotonic()
        stopped_at = knight["x"]
        await self.wait_for_state(first, lambda value: value["players"][0]["x"] < stopped_at - 1)
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        await self.wait_for_state(first, lambda value: value["phase"] == "playing")
        self.assertEqual(knight["dash_until"], 0)

    async def test_knight_dash_cannot_cross_enemy_wall(self):
        first, created = await self.join(create=True, slime="knight")
        _, joined = await self.join(room=created["room"])
        room = self.app["rooms"][created["room"]]
        room["walls"].append({
            "owner": joined["playerId"], "team": None,
            "x1": 180, "y1": 0, "x2": 180, "y2": 200,
            "until": time.monotonic() + 5,
        })
        await first.send_json({"type": "special", "slot": 1})
        await self.wait_for_state(first, lambda value: value["players"][0]["x"] > 130)
        await asyncio.sleep(0.25)
        self.assertLessEqual(room["players"][created["playerId"]]["x"], 155)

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
        room["restart_votes"] = {pid for pid in list(room["players"])[1:7]}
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
        room["restart_votes"] = {pid for pid in list(room["players"])[1:6]}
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
        state = await self.wait_for_state(other, lambda value: value["players"][1]["hp"] == 92)
        self.assertEqual(state["players"][0]["hp"], 100)
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(other, lambda value: value["phase"] == "playing" and not value["walls"] and not value["zones"])
        self.assertTrue(all(player["hp"] == 100 for player in state["players"]))

    async def test_zone_wall_charges_are_broadcast_and_reset(self):
        first, created = await self.join(create=True, slime="zone")
        await self.join(room=created["room"])
        await first.send_json({"type": "special", "slot": 1})
        state = await self.wait_for_state(first, lambda value: value["players"][0]["wallCharges"] == 1)
        self.assertEqual(len(state["walls"]), 1)
        self.assertEqual(state["players"][0]["specialCooldowns"][0], 0)
        await first.send_json({"type": "special", "slot": 1})
        state = await self.wait_for_state(first, lambda value: value["players"][0]["wallCharges"] == 0)
        self.assertEqual(len(state["walls"]), 2)
        self.assertGreater(state["players"][0]["specialCooldowns"][0], 0)
        room = self.app["rooms"][created["room"]]
        room["phase"] = "finished"
        await first.send_json({"type": "restart"})
        state = await self.wait_for_state(first, lambda value: value["phase"] == "playing" and not value["walls"])
        self.assertEqual(state["players"][0]["wallCharges"], 2)
        self.assertEqual(state["players"][0]["specialCooldowns"][0], 0)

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
        await late.send_json({"type": "restart"})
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
        await late.send_json({"type": "restart"})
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
        await other.send_json({"type": "restart"})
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


    async def test_juggernaut_room_waits_for_host_then_boss_chooses_form(self):
        first, created = await self.join(create=True, name="Host", mode="juggernaut")
        second, joined = await self.join(room=created["room"], name="Guest")
        state = await self.wait_for_state(first, lambda value: len(value["players"]) == 2)
        self.assertEqual((state["phase"], state["mode"]), ("waiting", "juggernaut"))
        await second.send_json({"type": "start"})
        await second.receive_json(timeout=3)
        self.assertEqual(self.app["rooms"][created["room"]]["phase"], "waiting")
        await first.send_json({"type": "start"})
        state = await self.wait_for_state(first, lambda value: value["phase"] == "boss_pick")
        self.assertIn(state["bossId"], (created["playerId"], joined["playerId"]))
        boss_connection = first if state["bossId"] == created["playerId"] else second
        other_connection = second if boss_connection is first else first
        await other_connection.send_json({"type": "boss_pick", "boss": "king"})
        await boss_connection.send_json({"type": "boss_pick", "boss": ["king"]})
        await boss_connection.send_json({"type": "boss_pick", "boss": "king"})
        state = await self.wait_for_state(first, lambda value: value["phase"] == "playing")
        boss = next(player for player in state["players"] if player["id"] == state["bossId"])
        self.assertEqual((boss["slime"], boss["maxHp"], len(boss["specialCooldowns"])), ("king", 500, 3))


class JuggernautTests(unittest.IsolatedAsyncioTestCase):
    def make_voting_room(self, humans):
        players = {}
        for index in range(humans):
            player = new_player(f"p{index}", f"P{index}", "bubble", (100 + index * 50, 100))
            player.update({"spawn_index": index, "base_slime": "bubble", "ws": None, "team": None})
            players[player["id"]] = player
        return {
            "phase": "finished", "mode": "normal", "teamCount": 0, "winner": "P0", "public": False,
            "players": players, "projectiles": [], "walls": [], "zones": [], "restart_votes": set(),
        }

    def test_public_rooms_follow_selected_mode(self):
        team_room = self.make_voting_room(2)
        team_room.update({"phase": "waiting", "teamCount": 2, "public": True, "many_humans_since": None,
                          "bot_fill_since": None, "finished_since": None})
        for index, player in enumerate(team_room["players"].values()):
            player["team"] = pick_public_team(team_room, player)
        self.assertEqual({p["team"] for p in team_room["players"].values()}, {1, 2})
        update_public_room(team_room, 0)
        self.assertEqual(team_room["phase"], "playing")

        boss_room = self.make_voting_room(2)
        boss_room.update({"phase": "waiting", "mode": "juggernaut", "public": True, "many_humans_since": None,
                          "bot_fill_since": None, "finished_since": None, "hazards": []})
        add_public_bot(boss_room)
        update_public_room(boss_room, 0)
        self.assertEqual(boss_room["phase"], "boss_pick")
        self.assertFalse(boss_room["players"][boss_room["boss_id"]].get("bot"))

    def test_play_again_needs_half_of_players(self):
        room = self.make_voting_room(5)
        self.assertEqual(votes_needed(room), 3)
        room["restart_votes"] = {"p0", "p1"}
        self.assertFalse(check_restart_votes(room, 0))
        room["restart_votes"].add("p2")
        self.assertTrue(check_restart_votes(room, 0))
        self.assertEqual((room["phase"], room["restart_votes"]), ("playing", set()))

    def test_map_voting_replacement_validation_and_private_restart(self):
        room = self.make_voting_room(3)
        first, second = room["players"]["p0"], room["players"]["p1"]
        self.assertIsNone(vote_for_map(room, first, "ruins"))
        self.assertIsNone(vote_for_map(room, first, "garden"))
        self.assertIsNone(vote_for_map(room, second, "garden"))
        self.assertIsNotNone(vote_for_map(room, first, ["ruins"]))
        room["map_votes"]["gone"] = "ruins"
        room["restart_votes"] = {"p0", "p1"}
        self.assertTrue(check_restart_votes(room, 100))
        self.assertEqual(room["map_id"], "garden")
        self.assertEqual(room["map_votes"], {})
        self.assertIsNotNone(vote_for_map(room, first, "ruins"))

    def test_map_ties_are_random_and_no_votes_choose_another_map(self):
        room = self.make_voting_room(2)
        room["map_votes"] = {"p0": "garden", "p1": "ruins"}
        with patch("slime_battle_server.random.choice", return_value="ruins") as choose:
            choose_next_map(room)
        self.assertCountEqual(choose.call_args.args[0], ["garden", "ruins"])
        self.assertEqual(room["map_id"], "ruins")
        with patch("slime_battle_server.random.choice", return_value="garden") as choose:
            choose_next_map(room)
        self.assertNotIn("ruins", choose.call_args.args[0])

    def test_map_vote_applies_to_public_and_juggernaut_rounds(self):
        for mode, public in (("normal", True), ("juggernaut", True), ("juggernaut", False)):
            with self.subTest(mode=mode, public=public):
                room = self.make_voting_room(2)
                room.update({"mode": mode, "public": public, "map_votes": {"p0": "ruins"},
                             "many_humans_since": None, "bot_fill_since": None, "finished_since": 100})
                if public:
                    update_public_room(room, 105)
                else:
                    room["restart_votes"] = {"p0"}
                    check_restart_votes(room, 105)
                self.assertEqual(room["map_id"], "ruins")
                self.assertEqual(room["map_votes"], {})
                self.assertEqual(room["phase"], "boss_pick" if mode == "juggernaut" else "playing")

    def test_map_obstacles_block_players_and_projectiles_without_blocking_spawns(self):
        room = self.make_voting_room(2)
        room["map_id"] = "ruins"
        player = room["players"]["p0"]
        player["x"], player["y"] = 150, 100
        move_player(room, player, 80, 0, 100)
        self.assertEqual(player["x"], 150)
        self.assertTrue(blocked_by_wall(room, player["id"], (150, 100), (230, 100), 8, 100))
        self.assertFalse(blocked_by_wall(room, player["id"], (150, 250), (230, 250), 8, 100))
        for mode in ("normal", "juggernaut"):
            room["mode"] = mode
            for map_id in MAPS:
                room["map_id"] = map_id
                for index in range(12):
                    for wall in map_obstacles(room):
                        distance = point_segment_distance(spawn_point(room, index),
                                                          (wall["x1"], wall["y1"]), (wall["x2"], wall["y2"]))
                        self.assertGreater(distance, 47)

    def test_leaving_players_votes_are_ignored_and_leaving_can_reach_half(self):
        room = self.make_voting_room(4)
        room["restart_votes"] = {"p0", "gone"}
        self.assertFalse(check_restart_votes(room, 0))
        del room["players"]["p3"], room["players"]["p2"]
        self.assertTrue(check_restart_votes(room, 0))

    def test_profile_change_applies_to_next_round_and_checks_names(self):
        room = self.make_voting_room(2)
        player = room["players"]["p0"]
        self.assertIsNone(update_profile(room, player, {"slime": "tank", "name": "Newname"}))
        self.assertEqual((player["name"], player["slime"]), ("Newname", "bubble"))
        self.assertIn("already", update_profile(room, player, {"name": "p1"}))
        self.assertIn("inappropriate", update_profile(room, player, {"name": "d_a_m_n"}))
        restart_round(room)
        self.assertEqual((player["slime"], player["hp"]), ("tank", 200))
        self.assertIn("between rounds", update_profile(room, player, {"slime": "ember"}))

    def test_boss_arena_is_bigger_than_normal(self):
        self.assertEqual(arena_size({"mode": "juggernaut"}), (1200, 750))
        self.assertEqual(arena_size({"mode": "normal"}), (800, 500))
        self.assertEqual(spawn_point({"mode": "juggernaut"}, 1), (1050, 150))

    def make_player(self, player_id, slime, position, team, index):
        player = new_player(player_id, player_id.title(), slime, position)
        player.update({"team": team, "spawn_index": index, "base_slime": slime})
        return player

    def setUp(self):
        self.boss = self.make_player("boss", "juggernaut", (100, 250), 1, 0)
        self.hero = self.make_player("hero", "bubble", (200, 250), 2, 1)
        self.other = self.make_player("other", "ember", (100, 100), 2, 2)
        self.room = {
            "phase": "playing", "mode": "juggernaut", "boss_id": "boss", "teamCount": 0, "winner": None,
            "players": {player["id"]: player for player in (self.boss, self.hero, self.other)},
            "projectiles": [], "walls": [], "zones": [], "hazards": [],
        }

    async def run_tick(self, now):
        with patch("slime_battle_server.time.monotonic", side_effect=[now - 0.1, now, now]), \
                patch("slime_battle_server.broadcast", new_callable=AsyncMock), \
                patch("slime_battle_server.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await game_loop({"rooms": {"room": self.room}})

    def test_bosses_have_their_health_and_three_specials(self):
        king = self.make_player("king", "king", (300, 300), 1, 3)
        self.assertEqual((self.boss["hp"], king["hp"], len(self.boss["special_ready"]), len(self.hero["special_ready"])), (400, 500, 3, 2))
        use_special(self.room, self.hero, 3, 100)
        self.assertEqual(self.hero["special_ready"], [0, 0])

    def test_fly_is_fast_hits_once_for_30_and_turns_slowly(self):
        use_special(self.room, self.boss, 1, 100)
        self.assertEqual((self.boss["fly_until"], self.boss["special_ready"][0]), (101.5, 110))
        for step in range(4):
            fly_step(self.room, self.boss, 100 + step * 0.1, 0.1)
        self.assertEqual(self.boss["x"], 300)
        self.assertEqual((self.hero["hp"], self.other["hp"]), (70, 100))
        self.boss["dx"], self.boss["dy"] = 0, 1
        fly_step(self.room, self.boss, 100.5, 0.1)
        self.assertAlmostEqual(math.atan2(self.boss["fly_y"], self.boss["fly_x"]), 0.12)

    def test_laser_ticks_each_second_and_rotates_with_the_boss(self):
        use_special(self.room, self.boss, 3, 100)
        self.assertEqual(self.boss["special_ready"][2], 114)
        update_laser(self.room, self.boss, 100.99)
        self.assertEqual(self.hero["hp"], 100)
        update_laser(self.room, self.boss, 101)
        self.assertEqual((self.hero["hp"], self.other["hp"]), (90, 100))
        self.boss["facing_x"], self.boss["facing_y"] = 0, -1
        update_laser(self.room, self.boss, 102)
        self.assertEqual((self.hero["hp"], self.other["hp"]), (90, 90))
        update_laser(self.room, self.boss, 103)
        update_laser(self.room, self.boss, 104)
        self.assertEqual(self.other["hp"], 80)

    async def test_shockwave_punch_direct_hit_30_and_wave_15_only_once(self):
        self.hero["x"] = 150
        self.other["x"], self.other["y"] = 300, 250
        use_special(self.room, self.boss, 2, 100)
        self.assertEqual((self.hero["hp"], self.other["hp"], self.boss["special_ready"][1]), (70, 100, 110))
        wave = self.room["projectiles"][0]
        wave["x"] = 285
        await self.run_tick(100.1)
        self.assertEqual((self.hero["hp"], self.other["hp"]), (70, 85))
        await self.run_tick(100.2)
        self.assertEqual(self.other["hp"], 85)
        self.assertIn(wave, self.room["projectiles"])

    async def test_king_minions_shoot_10_every_second_and_are_replaced(self):
        king = self.make_player("king", "king", (400, 250), 1, 3)
        self.room["players"]["king"] = king
        self.room["boss_id"] = "king"
        del self.room["players"]["boss"]
        use_special(self.room, king, 1, 100)
        minions = [player for player in self.room["players"].values() if player.get("minion")]
        self.assertEqual([(minion["hp"], minion["team"]) for minion in minions], [(25, 1), (25, 1)])
        king["special_ready"][0] = 0
        use_special(self.room, king, 1, 100)
        self.assertEqual(sum(player.get("minion", False) for player in self.room["players"].values()), 2)
        minion = next(player for player in self.room["players"].values() if player.get("minion"))
        minion["facing_x"], minion["facing_y"] = 1, 0
        attack(self.room, minion, 100)
        self.assertEqual(self.room["projectiles"][-1]["damage"], 10)
        attack(self.room, minion, 100.9)
        self.assertEqual(len(self.room["projectiles"]), 1)
        attack(self.room, minion, 101)
        self.assertEqual(len(self.room["projectiles"]), 2)
        minion["hp"] = 0
        await self.run_tick(102)
        self.assertNotIn(minion["id"], self.room["players"])

    def test_sword_rain_warns_then_drops_ten_swords(self):
        king = self.make_player("king", "king", (400, 250), 1, 3)
        self.room["players"]["king"] = king
        self.room["boss_id"] = "king"
        self.hero["x"], self.hero["y"] = 400, 250
        self.hero["hp"] = 1000
        with patch("slime_battle_server.random.uniform", return_value=0), \
                patch("slime_battle_server.random.random", return_value=0), \
                patch("slime_battle_server.random.randint", return_value=25):
            use_special(self.room, king, 2, 100)
        self.assertEqual([hazard["kind"] for hazard in self.room["hazards"]].count("sword"), 10)
        update_hazards(self.room, 101.9)
        self.assertEqual(self.hero["hp"], 1000)
        update_hazards(self.room, 102)
        self.assertEqual(self.hero["hp"], 975)
        update_hazards(self.room, 103)
        self.assertEqual((self.hero["hp"], king["hp"], self.other["hp"]), (750, 500, 100))
        self.assertEqual(king["special_ready"][1], 112)

    def test_judgement_fires_weapons_in_different_directions_and_slams(self):
        king = self.make_player("king", "king", (400, 250), 1, 3)
        self.room["players"]["king"] = king
        self.room["boss_id"] = "king"
        use_special(self.room, king, 3, 100)
        kinds = [ball["kind"] for ball in self.room["projectiles"]]
        self.assertEqual((kinds.count("arrow"), kinds.count("spear")), (8, 8))
        self.assertEqual(len({(round(ball["dx"], 2), round(ball["dy"], 2)) for ball in self.room["projectiles"]}), 16)
        self.hero["x"], self.hero["y"] = 485, 335
        update_hazards(self.room, 100.7)
        self.assertEqual(self.hero["hp"], 100)
        update_hazards(self.room, 100.8)
        self.assertEqual(self.hero["hp"], 75)
        self.assertEqual(king["special_ready"][2], 120)

    def test_round_ends_for_heroes_or_boss_and_removes_minions(self):
        minion = self.make_player("minion", "minion", (150, 250), 1, None)
        minion["minion"] = True
        self.room["players"]["minion"] = minion
        self.boss["hp"] = 0
        finish_if_one_left(self.room)
        self.assertEqual((self.room["phase"], self.room["winner"], minion["hp"]), ("finished", "Heroes", 0))
        self.room["phase"] = "playing"
        self.boss["hp"] = 100
        self.hero["hp"] = self.other["hp"] = 0
        finish_if_one_left(self.room)
        self.assertEqual(self.room["winner"], "Boss")

    def test_everyone_gets_a_turn_as_boss_and_only_the_boss_picks(self):
        bosses = []
        for _ in range(3):
            begin_boss_round(self.room, 100)
            bosses.append(self.room["boss_id"])
            self.assertEqual(self.room["phase"], "boss_pick")
            self.assertEqual(sorted(player["team"] for player in self.room["players"].values()), [1, 2, 2])
        self.assertEqual(sorted(bosses), ["boss", "hero", "other"])
        begin_boss_round(self.room, 100)
        self.assertNotEqual(self.room["boss_id"], bosses[-1])
        boss_id = self.room["boss_id"]
        not_boss = next(key for key in self.room["players"] if key != boss_id)
        self.assertFalse(choose_boss(self.room, not_boss, "king"))
        self.assertFalse(choose_boss(self.room, boss_id, "tank"))
        self.assertTrue(choose_boss(self.room, boss_id, "king"))
        boss = self.room["players"][boss_id]
        self.assertEqual((self.room["phase"], boss["slime"], boss["hp"], boss["team"]), ("playing", "king", 500, 1))
        begin_boss_round(self.room, 200)
        self.assertEqual(self.room["players"][boss_id]["slime"], self.room["players"][boss_id]["base_slime"])

    def test_boss_pick_times_out_and_replaces_a_missing_boss(self):
        begin_boss_round(self.room, 100)
        boss_id = self.room["boss_id"]
        update_boss_pick(self.room, 114.9)
        self.assertEqual(self.room["phase"], "boss_pick")
        update_boss_pick(self.room, 115)
        self.assertEqual(self.room["phase"], "playing")
        self.assertIn(self.room["players"][boss_id]["slime"], ("juggernaut", "king", "reaper"))
        begin_boss_round(self.room, 200)
        del self.room["players"][self.room["boss_id"]]
        update_boss_pick(self.room, 201)
        self.assertEqual((self.room["phase"], len(self.room["players"])), ("boss_pick", 2))
        del self.room["players"][self.room["boss_id"]]
        update_boss_pick(self.room, 202)
        self.assertEqual(self.room["phase"], "waiting")


if __name__ == "__main__":
    unittest.main()
