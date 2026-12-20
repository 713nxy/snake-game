"""V2.2 -> V2.3 稳定性修复的回归测试（无头、仅标准库）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import random
import sys
import unittest
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import snake as S  # noqa: E402


class TailReachTests(unittest.TestCase):
    """AI 吃食物时不能再把「到达旧尾格」当成安全前提。"""

    def test_growing_toward_food_is_safe(self):
        cfg = S.Config()
        game = S.SnakeGame(cfg, rng=random.Random(1))
        game.start(S.GameMode.CLASSIC, seed=1)
        game.state = S.GameState.PLAYING
        body = [(10, 10), (9, 10), (8, 10)]
        game.snake.body = deque(body)
        game.snake._occupied = set(body)
        game.snake.direction = S.Direction.RIGHT
        game.food = S.Food((11, 10), S.FoodKind.NORMAL, 10)
        finder = S.PathFinder(cfg)
        self.assertTrue(finder.tail_reachable(game, (11, 10), True))
        self.assertIs(
            finder.safe_direction(game, [(10, 10), (11, 10)]),
            S.Direction.RIGHT,
        )


class ShieldFoodTests(unittest.TestCase):
    """护盾改向与无敌逃生踩到食物时，必须走统一结算。"""

    def test_escape_onto_food_scores_and_respawns(self):
        cfg = S.Config()
        game = S.SnakeGame(cfg, rng=random.Random(3))
        game.start(S.GameMode.CLASSIC, seed=3)
        game.state = S.GameState.PLAYING
        x = cfg.grid_width - 1
        body = [(x, 10), (x - 1, 10), (x - 2, 10)]
        game.snake.body = deque(body)
        game.snake._occupied = set(body)
        game.snake.direction = S.Direction.RIGHT
        game.food = S.Food((x, 9), S.FoodKind.NORMAL, 10)
        game._free_cells.discard((x, 9))
        game.effects.activate(S.PowerUpKind.SHIELD)
        result = game.step()
        self.assertTrue(result.shield_blocked)
        self.assertTrue(result.ate_food)
        self.assertEqual(game.snake.head, (x, 9))
        self.assertEqual(game.score, 10)
        self.assertEqual(game.food_eaten, 1)
        self.assertNotEqual(game.food.cell, (x, 9))


class AiStrategyTests(unittest.TestCase):
    """四档策略使用不同权重；长期规划不再覆盖用户选择的算法。"""

    def test_strategies_can_diverge(self):
        choices = {}
        for strategy in range(4):
            cfg = S.Config()
            cfg.ai_strategy = strategy
            cfg.ai_difficulty = 0
            game = S.SnakeGame(cfg, rng=random.Random(11))
            game.start(S.GameMode.CLASSIC, seed=11)
            game.state = S.GameState.PLAYING
            game.snake.body = deque([(10, 10), (9, 10), (8, 10)])
            game.snake._occupied = set(game.snake.body)
            game.snake.direction = S.Direction.RIGHT
            game.food = S.Food((13, 10), S.FoodKind.NORMAL, 10)
            game.obstacles = {(11, 9), (11, 11)}
            choices[strategy] = S.AiController(cfg).decide(game)
        self.assertNotEqual(choices[0], choices[2])
        self.assertEqual(len(S.AiController.STRATEGY_WEIGHTS), 4)

    def test_strategy_does_not_override_algorithm(self):
        cfg = S.Config()
        cfg.ai_strategy = 3
        cfg.ai_difficulty = 0
        self.assertEqual(S.AiController(cfg)._algorithm_for(), "BFS")


class SettingsValidationTests(unittest.TestCase):
    """损坏的设置文件不能把非法值带进 UI 索引。"""

    class FakeStore:
        def __init__(self):
            self.saved = None

        def load(self):
            return {
                "master_volume": 5.0, "sfx_volume": -2.0,
                "difficulty": 99, "key_scheme": 99,
                "resolution_index": 77, "ai_difficulty": 88,
                "replay_speed": 3,
            }

        def save(self, data):
            self.saved = dict(data)
            return True

    def test_illegal_values_are_clamped_and_persisted(self):
        store = self.FakeStore()
        settings = S.SettingsStore(store)
        self.assertEqual(settings.data["master_volume"], 1.0)
        self.assertEqual(settings.data["sfx_volume"], 0.0)
        self.assertLess(settings.data["difficulty"], len(S.DIFFICULTIES))
        self.assertLess(settings.data["key_scheme"], 3)
        self.assertIn(settings.data["replay_speed"], S.REPLAY_SPEEDS)
        self.assertIsNotNone(store.saved)


class ControlModeAndReplayTests(unittest.TestCase):
    """中途切换控制方式应记为 mixed；录像带验证标记。"""

    def test_mixed_control_mode(self):
        cfg = S.Config()
        game = S.SnakeGame(cfg, rng=random.Random(1))
        game.start(S.GameMode.CLASSIC, seed=1)
        recorder = S.ReplayRecorder()
        recorder.start(game, 1, cfg, "PLAYER", "player")
        recorder.mark_control_mode("ai")
        entry = recorder.finish(game)
        self.assertEqual(entry.control_mode, "mixed")

    def test_replay_verification_flag_exists(self):
        player = S.ReplayPlayer(S.ReplayEntry(rule_version=S.RULE_VERSION),
                                S.Config())
        self.assertFalse(player.verified)
        self.assertFalse(player.incompatible)


class RuleVersionTests(unittest.TestCase):
    def test_rule_version_bumped(self):
        # 2.4：难度曲线改渐近（move_interval 变化）+ 连击倍率计分
        self.assertEqual(S.RULE_VERSION, "2.4")


if __name__ == "__main__":
    unittest.main(verbosity=2)
