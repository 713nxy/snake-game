"""NEON SNAKE 无头回归测试。

只依赖标准库 unittest；规则层不导入 pygame，可直接在无窗口环境运行。
运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path

# 让测试从项目根目录导入 snake.py
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import snake as S  # noqa: E402


def make_game(mode=S.GameMode.CLASSIC, seed=7, **cfg):
    """构造一个进入 PLAYING 的游戏，确定性随机种子。"""
    config = S.Config(**cfg)
    game = S.SnakeGame(config, seed=seed)
    game.start(mode, 1, seed=seed)
    game.state = S.GameState.PLAYING
    return game, config


class FreeCellsInvariantTests(unittest.TestCase):
    """生存模式：空闲格集合不应与蛇身/食物/道具/障碍/危险区重叠。"""

    def assert_invariant(self, game):
        occupied = set(game.snake.body)
        if game.food is not None:
            occupied.add(game.food.cell)
        if game.powerup is not None:
            occupied.add(game.powerup.cell)
        occupied |= game.obstacles
        # 空闲格不能与任何占用格重叠
        overlap = game._free_cells & occupied
        self.assertFalse(
            overlap,
            f"空闲格与占用格重叠: {sorted(overlap)[:8]}",
        )
        # 空闲格不能落在危险区
        if game.danger_margin > 0:
            danger = {c for c in game._free_cells if game._in_danger(c)}
            self.assertFalse(danger, f"空闲格落在危险区: {sorted(danger)[:8]}")

    def test_survival_invariant_many_seeds(self):
        for seed in range(1, 21):
            game, _ = make_game(S.GameMode.SURVIVAL, seed=seed)
            for _ in range(600):
                if game.is_over():
                    break
                # 用随机安全方向驱动，避免早早撞死
                ai = S.AiController(game.config)
                direction = ai.decide(game)
                if direction is not None:
                    game.queue_turn(direction)
                game.step()
                self.assert_invariant(game)


class _StubSfx:
    def refresh_volume(self):
        pass


class _StubRenderer:
    def refresh_settings(self):
        pass


class SettingActionTests(unittest.TestCase):
    """设置界面：grid/glow 左右键不应抛 KeyError，且与回车共用映射。"""

    def test_adjust_grid_glow_no_keyerror(self):
        path = Path(tempfile.gettempdir()) / "__snake_test_settings.json"
        path.unlink(missing_ok=True)
        settings = S.SettingsStore(S.JsonStore(path))
        config = S.Config()
        sfx, renderer = _StubSfx(), _StubRenderer()
        for action, key in (("grid", "show_grid"), ("glow", "show_glow")):
            before = bool(settings.data[key])
            S._adjust_setting(action, 1, settings, config, sfx, renderer)
            self.assertNotEqual(
                bool(settings.data[key]), before, f"{action} 未改变 {key}"
            )
        path.unlink(missing_ok=True)


class TailReachableTests(unittest.TestCase):
    """AI：不增长时检查尾格逃生通道；增长时改为评估可达空间面积。"""

    def test_will_grow_switches_from_tail_target_to_space(self):
        """will_grow 必须真正改变判定语义，而不只是多一个参数。"""
        game, _ = make_game(seed=3)
        finder = S.PathFinder(game.config)
        body = [(5, 5), (5, 6), (5, 7), (5, 8), (5, 9)]
        game.snake.body = deque(body)
        game.snake._occupied = set(body)
        # 把尾格 (5,9) 四面围死：不增长时「能到达旧尾格」不可能成立
        game.obstacles = {(4, 9), (6, 9), (5, 10)}
        self.assertFalse(
            finder.tail_reachable(game, (5, 4), will_grow=False),
            "尾格被围死时，不增长判定应失败",
        )
        self.assertTrue(
            finder.tail_reachable(game, (5, 4), will_grow=True),
            "增长判定应改看可达空间面积，而非旧尾格",
        )

    def test_growing_uses_space_instead_of_tail_target(self):
        """增长时不再要求到达旧尾格，开阔区域应允许吃食物。"""
        game, _ = make_game(seed=5)
        finder = S.PathFinder(game.config)
        body = [(5, 5), (5, 6), (6, 6), (6, 5)]
        game.snake.body = deque(body)
        game.snake._occupied = set(body)
        reachable_no_grow = finder.tail_reachable(game, (5, 5), will_grow=False)
        reachable_grow = finder.tail_reachable(game, (5, 5), will_grow=True)
        self.assertTrue(reachable_no_grow, "不增长时尾格应可达")
        self.assertTrue(reachable_grow, "开阔区域增长应安全，不能因到不了尾格而拒绝吃食物")

    def test_growing_into_tiny_pocket_is_unsafe(self):
        """增长后空间不足以容纳蛇身时仍应拒绝。"""
        game, _ = make_game(seed=5)
        finder = S.PathFinder(game.config)
        game.obstacles = {(4, 5), (6, 5), (5, 4), (5, 6)}
        game.snake.body = deque([(5, 5), (1, 1), (1, 2)])
        game.snake._occupied = set(game.snake.body)
        self.assertFalse(finder.tail_reachable(game, (5, 5), will_grow=True))


class AiPathCacheTests(unittest.TestCase):
    """AI：目标不变时缓存路径生效，不应每步都重新搜索。"""

    def test_cache_reuses_path(self):
        game, cfg = make_game(seed=42)
        cfg.ai_strategy = 1
        cfg.ai_difficulty = 0
        ai = S.AiController(cfg)
        calls = {"n": 0}
        original = ai.finder.bfs

        def counted(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        ai.finder.bfs = counted
        # 固定一个远处食物，让蛇沿路前进若干步（尚未吃到）
        game.food = S.Food((2, 2), S.FoodKind.NORMAL, 10)
        game._free_cells.discard((2, 2))
        steps = 0
        for _ in range(8):
            if game.is_over() or game.food is None:
                break
            if game.snake.head == game.food.cell:
                break
            d = ai.decide(game)
            if d:
                game.queue_turn(d)
            game.step()
            steps += 1
        # 8 步内只应搜索 1 次（首次），后续跟随缓存
        self.assertLessEqual(
            calls["n"], 2,
            f"目标未变时 8 步内搜索了 {calls['n']} 次，路径缓存未生效",
        )


class ReplayVersionTests(unittest.TestCase):
    """录像：版本不兼容应被拒绝；截断应被标记。"""

    def test_record_truncation_flag(self):
        rec = S.ReplayRecorder()
        game, cfg = make_game()
        rec.start(game, 7, cfg, "TEST", "player")
        rec.MAX_ACTIONS = 3
        for i in range(5):
            rec.record(i, "UP")
        self.assertTrue(rec.truncated, "超过 MAX_ACTIONS 后应标记 truncated")
        self.assertEqual(
            len(rec.entry.actions), 3, "超出上限后不应继续追加动作"
        )
        entry = rec.finish(game)
        self.assertTrue(entry.truncated, "finish 应把截断标记写入录像条目")

    def test_replay_version_guard(self):
        """构造一条版本不匹配的录像，回放器应给出不兼容标记。"""
        game, cfg = make_game()
        entry = S.ReplayEntry(
            seed=7, mode="classic", difficulty=1, speed_bonus=0,
            rule_version="0.0", player_name="TEST", control_mode="player",
            actions=[],
        )
        player = S.ReplayPlayer(entry, cfg)
        self.assertTrue(
            getattr(player, "incompatible", False),
            "版本不兼容的录像应标记 incompatible",
        )


class ShieldTests(unittest.TestCase):
    """护盾：抵挡碰撞后应改变运动状态（短暂无敌/转向），而非原地等死。"""

    def test_shield_grants_invulnerability(self):
        game, _ = make_game()
        game.effects.activate(S.PowerUpKind.SHIELD)
        # 强制撞左墙：蛇头在 (0,5) 朝左，下一步越界
        game.snake.body = deque([(0, 5), (1, 5), (2, 5)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.LEFT
        game.snake.clear_turns()
        result = game.step()
        self.assertTrue(result.shield_blocked)
        self.assertTrue(
            getattr(game, "invulnerable_steps", 0) > 0,
            "护盾抵挡后应获得无敌步数",
        )
        self.assertEqual(
            game.effects.shields, 0, "护盾抵挡后应消耗一层护盾"
        )


class AchievementTests(unittest.TestCase):
    """成就：combo_10 应基于真实连续吃食物，而非累计。"""

    def test_combo_increments_on_consecutive_food(self):
        """连续吃食物必须真正累加连击，并同步分数与最高连击。"""
        game, _ = make_game(seed=5)
        game.snake.body = deque([(5, 5), (5, 6), (5, 7)])
        game.snake._occupied = set(game.snake.body)
        game.snake.direction = S.Direction.UP
        game.snake.clear_turns()
        for expected_combo in (1, 2):
            head = game.snake.head
            target = (head[0], head[1] - 1)
            game.food = S.Food(target, S.FoodKind.NORMAL, 10)
            game._free_cells.discard(target)
            result = game.step()
            self.assertTrue(result.ate_food, "应吃到正前方的食物")
            self.assertEqual(game.combo, expected_combo, "连击应逐步累加")
        self.assertEqual(game.score, 22, "两次普通食物按连击倍率应累计 22 分")
        self.assertEqual(game.last_gain, 12, "第 2 次应享受 1.25 倍")
        self.assertAlmostEqual(game.combo_multiplier(), 1.25)
        self.assertGreaterEqual(game.max_combo, 2, "最高连击应被记录")

    def test_combo_resets_after_window_expires(self):
        """超过连击窗口仍未吃到食物时，连击清零。"""
        game, _ = make_game()
        game.combo = 5
        game.combo_steps = S.COMBO_WINDOW_STEPS
        # 强制食物不在下一步位置
        game.food = S.Food((0, 0), S.FoodKind.NORMAL, 10)
        game.step()
        self.assertEqual(game.combo, 0, "超过窗口后连击应清零")


class LeaderboardModeTests(unittest.TestCase):
    """排行榜：应能区分玩家与 AI 成绩。"""

    def test_submit_isolates_control_modes(self):
        """control_mode 必须真正隔离榜单，而不只是函数多一个形参。"""
        with tempfile.TemporaryDirectory() as d:
            store = S.SqliteStore(Path(d) / "t.db")
            try:
                lb = S.Leaderboard(store)
                lb.submit(S.GameMode.CLASSIC, 100, 10.0, "HUMAN", "player")
                lb.submit(S.GameMode.CLASSIC, 900, 10.0, "BOT", "ai")
                players = lb.records(S.GameMode.CLASSIC, "player")
                bots = lb.records(S.GameMode.CLASSIC, "ai")
                self.assertEqual([r["player_name"] for r in players], ["HUMAN"])
                self.assertEqual([r["player_name"] for r in bots], ["BOT"])
                self.assertEqual(lb.best(S.GameMode.CLASSIC, "player"), 100)
                self.assertEqual(lb.best(S.GameMode.CLASSIC, "ai"), 900)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
