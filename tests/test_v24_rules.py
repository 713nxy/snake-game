"""阶段 2 规则变更回归测试（无头、仅标准库）。

覆盖：难度渐近曲线、连击计分倍率、规则版本隔离。
运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import snake as S  # noqa: E402


def make_game(difficulty: int = 1, speed_bonus: int = 0):
    cfg = S.Config()
    cfg.speed_bonus = speed_bonus
    game = S.SnakeGame(cfg, seed=1)
    game.start(S.GameMode.CLASSIC, difficulty, seed=1)
    game.begin()
    return game, cfg


class DifficultyCurveTests(unittest.TestCase):
    """速度必须持续渐近增长，不能在 6 块食物后就永久封顶。"""

    def test_initial_speed_matches_difficulty_level(self):
        for difficulty, expected in enumerate((5, 8, 12)):
            with self.subTest(difficulty=difficulty):
                game, _ = make_game(difficulty)
                self.assertAlmostEqual(game.move_fps, float(expected), places=2)

    def test_speed_still_grows_after_six_foods(self):
        game, _ = make_game()
        game.score = 60          # 旧实现在此处已封顶
        early = game.move_fps
        game.score = 200
        middle = game.move_fps
        game.score = 600
        late = game.move_fps
        self.assertGreater(middle, early, "60 分之后速度应继续增长")
        self.assertGreater(late, middle, "200 分之后速度仍应增长")

    def test_curve_is_monotonic_and_bounded(self):
        game, cfg = make_game()
        previous = 0.0
        for score in range(0, 1201, 50):
            game.score = score
            current = game.move_fps
            self.assertGreaterEqual(current, previous,
                                    f"score={score} 时速度不应回落")
            self.assertLessEqual(current, game._max_speed,
                                 "渐近曲线不应超过难度上限")
            previous = current

    def test_three_difficulties_preserve_order(self):
        speeds = []
        for difficulty in (0, 1, 2):
            game, _ = make_game(difficulty)
            game.score = 100
            speeds.append(game.move_fps)
        self.assertEqual(speeds, sorted(speeds), "同一分数下轻松 < 标准 < 硬核")

    def test_speed_bonus_shifts_start_only(self):
        plain, _ = make_game()
        boosted, _ = make_game(speed_bonus=4)
        self.assertGreater(boosted.move_fps, plain.move_fps)
        plain.score = boosted.score = 2000
        self.assertLessEqual(boosted.move_fps, boosted._max_speed)
        self.assertLessEqual(plain.move_fps, plain._max_speed)


class ComboScoringTests(unittest.TestCase):
    """连击必须真正转化为分数收益，且倍率有上界。"""

    def eat_front(self, game, kind=S.FoodKind.NORMAL, score=10):
        head = game.snake.head
        target = (head[0], head[1] - 1)
        game.food = S.Food(target, kind, score,
                           S.Config().golden_ttl if kind is S.FoodKind.GOLDEN else None)
        game._free_cells.discard(target)
        return game.step()

    def prepare(self):
        from collections import deque
        game, _ = make_game()
        game.snake.body = deque([(5, 5), (5, 6), (5, 7)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.UP
        game.snake.clear_turns()
        return game

    def test_three_consecutive_foods_score_more_than_flat(self):
        game = self.prepare()
        for _ in range(3):
            result = self.eat_front(game)
            self.assertTrue(result.ate_food)
        self.assertGreater(game.score, 30,
                           "连击 3 次得分应高于无倍率的 3×10")
        self.assertEqual(game.score, 37)  # 10 + 12 + 15

    def test_multiplier_caps_at_two(self):
        game, _ = make_game()
        game.combo = 10
        self.assertAlmostEqual(game.combo_multiplier(), S.COMBO_MULTIPLIER_CAP)
        game.food = S.Food((0, 0), S.FoodKind.NORMAL, 10)
        game._apply_food(S.StepResult(ate_food=True))
        self.assertEqual(game.last_gain, 20, "2.0 倍时普通食物应为 20 分")

    def test_golden_food_uses_multiplier(self):
        game, _ = make_game()
        game.combo = 3  # 1.5 倍
        game.food = S.Food((0, 0), S.FoodKind.GOLDEN, 30, 6.0)
        game._apply_food(S.StepResult(ate_food=True))
        self.assertEqual(game.last_gain, 45, "黄金食物也应享受连击倍率")

    def test_combo_survives_short_gap(self):
        """窗口内绕路不应断连击，倍率得以在真实对局中生效。"""
        game = self.prepare()
        self.eat_front(game)
        self.eat_front(game)
        self.assertAlmostEqual(game.combo_multiplier(), 1.25)
        game.combo_steps = 0
        game.food = S.Food((0, 0), S.FoodKind.NORMAL, 10)
        game.step()  # 空走一步，仍在窗口内
        self.assertEqual(game.combo, 2, "窗口内绕路不应断连击")
        self.assertAlmostEqual(game.combo_multiplier(), 1.25)

    def test_combo_break_resets_multiplier(self):
        game = self.prepare()
        self.eat_front(game)
        self.eat_front(game)
        game.combo_steps = S.COMBO_WINDOW_STEPS
        game.food = S.Food((0, 0), S.FoodKind.NORMAL, 10)
        game.step()  # 超过窗口且未吃到食物
        self.assertEqual(game.combo, 0)
        self.assertEqual(game.combo_steps, 0)
        self.assertAlmostEqual(game.combo_multiplier(), 1.0)


class RuleVersionCompatibilityTests(unittest.TestCase):
    """版本严格相等：旧规则录像必须被拒绝，避免按新速度错位重放。"""

    def test_previous_version_replay_is_rejected(self):
        entry = S.ReplayEntry(rule_version="2.3", actions=[])
        player = S.ReplayPlayer(entry, S.Config())
        self.assertTrue(player.incompatible, "2.3 录像在 2.4 规则下应不可回放")

    def test_current_version_replay_is_accepted(self):
        entry = S.ReplayEntry(rule_version=S.RULE_VERSION, actions=[])
        player = S.ReplayPlayer(entry, S.Config())
        self.assertFalse(player.incompatible)

    def test_rule_version_is_2_4(self):
        self.assertEqual(S.RULE_VERSION, "2.4")


if __name__ == "__main__":
    unittest.main(verbosity=2)
