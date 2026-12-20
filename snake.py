"""NEON SNAKE —— 从单屏 demo 升级为完整流程的 pygame 贪吃蛇。

对照四张改进截图实现：
1. 完整游戏界面：主菜单 / 模式选择 / 暂停 / 结算 / 设置 / 排行榜，霓虹发光风格。
2. 完整状态机：MENU / READY / PLAYING / PAUSED / SETTINGS / LEADERBOARD / GAME_OVER / WON。
3. 四种游戏模式：经典、障碍、限时、生存。
4. 食物与道具系统：普通食物、限时黄金食物、减速/加速/护盾道具，
   由独立的 Food / PowerUp / EffectManager 管理，不塞进 step() 的分支里。
5. 画面与操作细节：蛇身插值与弹性、对象池粒子、动态环境光、六套皮肤、
   转向/死亡反馈、可调速度、分辨率档位与减弱动效选项。
6. SQLite 排行榜与成就系统：player_records / achievements / stats 三张表，
   支持旧 JSON 成绩迁移，六项成就与累计统计持久化。
7. AI 自动寻路与录像回放：BFS / A* / 哈密顿回路三种策略，确定性重放存 SQLite。
   游戏中按 F1 或 Tab 可随时关闭 AI 并接管，再按一次恢复上次的 AI 类型。

分层结构（规则层不依赖 pygame，可在无窗口环境下直接做逻辑测试）::

    配置层   Config                      全部可调参数集中在一处
    规则层   Direction / Snake / GameState / SnakeGame / Food / PowerUp / EffectManager
    数据层   SqliteStore / Leaderboard / AchievementSystem / SettingsStore
    音频层   Sfx                         程序化合成、统一总线音量与触发节流
    渲染层   Renderer + UI               布局、霓虹视觉、菜单与交互反馈
    驱动层   main                        单一「事件 → 更新 → 绘制」循环 + 固定步长

兼容 Python 3.9+（仅使用 typing.Optional/Dict/List 等旧式泛型，不依赖 3.10 语法）。
"""

from __future__ import annotations

import argparse
import array
import heapq
import json
import logging
import math
import os
import random
import sqlite3
import sys
import time
from collections import deque
from functools import lru_cache
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Sequence, Set, Tuple

try:  # 规则层不依赖 pygame；未安装时仍可 import 本模块运行无头逻辑测试
    import pygame
except ImportError:  # pragma: no cover - 仅在缺少 pygame 的环境触发
    pygame = None

LOG = logging.getLogger("neon_snake")

Cell = Tuple[int, int]
Color = Tuple[int, int, int]

# 录像重放时校验规则版本；规则或随机生成方式变动时递增，避免旧录像错位。
# 2.3：护盾逃生统一结算食物/道具、AI 尾格评估改为空间面积、四档策略权重评分。
# 2.4：难度曲线改平滑渐近（move_interval 随之变化），连击倍率计入得分。
# 注意：move_interval 同时驱动限时倒计时、道具/黄金食物 TTL 与效果计时，
# 因此速度公式变化会让旧录像重放过程错位，必须递增版本号、拒绝回放旧录像。
RULE_VERSION = "2.4"

# 连击计分：窗口内连续吃食物时倍率逐档 +0.25，2.0 倍封顶，避免分数无界膨胀。
COMBO_MULTIPLIER_STEP = 0.25
COMBO_MULTIPLIER_CAP = 2.0
# 连击窗口：吃到食物后允许间隔的逻辑步数。旧语义要求「相邻两步都吃到食物」，
# 实战几乎不可达，倍率与 combo_10 成就形同虚设；改为步数窗口让连击可经营。
COMBO_WINDOW_STEPS = 14

# ========== 视觉常量：深蓝黑底 + 青绿主色 + 品红/青蓝霓虹点缀 ==========
# 只把最亮的霓虹色留给标题、选中项与拾取物，其余靠明度分层，避免满屏高饱和。
COLOR_WINDOW = (9, 11, 19)
COLOR_PANEL = (16, 20, 33)
COLOR_PANEL_LIGHT = (24, 30, 48)
COLOR_BOARD = (8, 10, 18)
COLOR_BOARD_EDGE = (48, 62, 92)
COLOR_GRID = (19, 25, 39)
COLOR_OBSTACLE = (58, 70, 100)
COLOR_OBSTACLE_EDGE = (86, 104, 148)
COLOR_DANGER = (220, 62, 96)
COLOR_TEXT = (235, 242, 255)
COLOR_TEXT_DIM = (140, 156, 184)
COLOR_TEXT_FAINT = (82, 96, 122)
COLOR_ACCENT = (52, 232, 200)
COLOR_ACCENT_DIM = (34, 136, 120)
COLOR_ACCENT_TRACK = (28, 42, 56)
COLOR_HEAD = (198, 255, 232)
COLOR_BODY = (62, 190, 154)
COLOR_BODY_ALT = (42, 148, 122)
COLOR_FOOD = (244, 92, 108)
COLOR_FOOD_HILIGHT = (255, 198, 190)
COLOR_GOLD = (255, 198, 66)
COLOR_GOLD_HILIGHT = (255, 240, 176)
COLOR_ICE = (104, 196, 255)
COLOR_PURPLE = (178, 106, 255)
COLOR_EYE = (12, 24, 28)
COLOR_NEON_PINK = (255, 68, 162)
COLOR_NEON_CYAN = (64, 226, 255)
COLOR_WIN = (52, 232, 200)
COLOR_LOSE = (255, 82, 112)

# 常见中文字体文件名（按优先级）；只做文件存在性检查，不扫描系统注册表
FONT_FILENAMES = (
    "msyh.ttc", "msyhbd.ttc",            # Windows：微软雅黑
    "simhei.ttf", "simsun.ttc",          # Windows：黑体 / 宋体
    "PingFang.ttc", "Heiti.ttc",         # macOS
    "NotoSansCJK-Regular.ttc", "NotoSansSC-Regular.otf",
    "SourceHanSansSC-Regular.otf", "WenQuanYiMicroHei.ttc",
    "arialuni.ttf",                      # Arial Unicode
)


def _font_directories() -> List[str]:
    """跨平台字体目录候选：用环境变量与常见目录，不硬编码盘符。"""
    directories: List[str] = []
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    if windir:
        directories.append(os.path.join(windir, "Fonts"))
    if sys.platform == "darwin":
        directories += [
            "/System/Library/Fonts",
            "/System/Library/Fonts/Supplemental",
            "/Library/Fonts",
            os.path.join(os.path.expanduser("~"), "Library", "Fonts"),
        ]
    elif sys.platform.startswith("linux"):
        root = "/usr/share/fonts"
        directories += [root, "/usr/local/share/fonts"]
        for sub in ("truetype", "truetype/noto", "opentype/noto", "truetype/wqy"):
            directories.append(os.path.join(root, sub))
        directories += [
            os.path.join(os.path.expanduser("~"), ".fonts"),
            os.path.join(os.path.expanduser("~"), ".local", "share", "fonts"),
        ]
    return directories


@dataclass
class Config:
    """一局游戏的全部可调参数；改这里而不是散落在各处的魔法数字。

    设置界面会就地修改本对象的字段，因此不再使用 frozen。
    """

    cell_size: int = 24
    grid_width: int = 28
    grid_height: int = 20
    initial_speed: int = 8           # 每秒移动的格数（步/秒）
    max_speed: int = 20              # 难度上限
    speed_up_every: int = 50         # 每累计多少分提速 1 步/秒
    score_per_food: int = 10
    golden_score: int = 30           # 黄金食物得分
    golden_chance: float = 0.14      # 每次生成食物为黄金的概率
    golden_ttl: float = 6.0          # 黄金食物存在秒数
    powerup_ttl: float = 12.0        # 道具存在秒数
    shield_invulnerable_steps: int = 3  # 护盾抵挡后获得的无敌步数
    powerup_spawn_every: int = 3     # 每吃 N 个食物尝试生成一个道具
    effect_duration: float = 6.0     # 减速 / 加速效果秒数
    slow_factor: float = 0.60
    fast_factor: float = 1.45
    time_attack_seconds: float = 60.0
    time_bonus_golden: float = 5.0   # 限时模式吃黄金食物奖励秒数
    survival_shrink_every: int = 4   # 生存模式每吃 N 个食物缩小一圈危险区
    ready_seconds: float = 3.0       # READY 倒计时
    render_fps: int = 60             # 渲染与事件帧率，与逻辑步长解耦
    max_frame_dt: float = 0.05       # 钳制卡顿，避免一次补跑多步
    max_catchup_steps: int = 3       # 单帧最多补跑的逻辑步，防「死亡螺旋」
    max_buffered_turns: int = 2      # 转向缓冲长度，防止连按导致 180° 掉头
    # UI 布局：棋盘之外独立出顶栏与底栏，信息不再压在游戏区上
    hud_height: int = 72
    footer_height: int = 34
    padding: int = 16
    speed_segments: int = 10
    # 音频总线（0..1 滑块，内部按平方映射为线性增益）
    master_volume: float = 0.80
    sfx_volume: float = 0.85
    # 设置项
    show_grid: bool = True
    show_glow: bool = True
    key_scheme: int = 0              # 0=方向键/WASD 1=仅WASD 2=IJKL
    difficulty: int = 1              # 索引 DIFFICULTIES
    skin: str = "neon"               # SKINS 中的 code
    speed_bonus: int = 0             # 初始速度微调：-2 慢 / 0 标准 / +2 快 / +4 极速
    resolution_index: int = 1        # 索引 RESOLUTIONS
    show_particles: bool = True      # 可关闭粒子特效
    reduce_motion: bool = False      # 减少动态效果（关插值/抖动/环境光）
    show_hints: bool = True          # 危险预警与开局引导（纯渲染，不影响规则）
    # AI 与录像
    control_mode: str = "player"     # player / ai / demo（demo = AI + 搜索可视化）
    ai_difficulty: int = 0           # 寻路算法索引 AI_ALGORITHMS：BFS / A* / 哈密顿
    ai_strategy: int = 1             # AI 策略难度：0 保守 / 1 均衡 / 2 激进 / 3 长期规划
    ai_show_search: bool = False     # 演示模式显示搜索过程
    auto_record: bool = True         # 每局自动录制输入序列
    replay_speed: int = 1            # 回放速度倍率 1 / 2 / 4

    @property
    def cell_size_for_resolution(self) -> int:
        return RESOLUTIONS[self.resolution_index][0] if 0 <= self.resolution_index \
            < len(RESOLUTIONS) else 24

    @property
    def board_size(self) -> Tuple[int, int]:
        return self.cell_size * self.grid_width, self.cell_size * self.grid_height

    @property
    def board_origin(self) -> Tuple[int, int]:
        return self.padding, self.hud_height + self.padding

    @property
    def screen_width(self) -> int:
        return self.padding * 2 + self.cell_size * self.grid_width

    @property
    def screen_height(self) -> int:
        return (
            self.hud_height + self.padding * 2
            + self.cell_size * self.grid_height + self.footer_height
        )

    @property
    def screen_size(self) -> Tuple[int, int]:
        return self.screen_width, self.screen_height

    @property
    def footer_y(self) -> int:
        return self.screen_height - self.footer_height


# ========== 规则层 ==========

class Direction(Enum):
    """四个移动方向；用枚举代替裸元组，反向判断与调试输出都更安全。"""

    UP = (0, -1)
    DOWN = (0, 1)
    LEFT = (-1, 0)
    RIGHT = (1, 0)

    def __init__(self, dx: int, dy: int) -> None:
        self.dx = dx
        self.dy = dy

    @property
    def opposite(self) -> "Direction":
        return _OPPOSITE[self]

    def apply(self, cell: Cell) -> Cell:
        return cell[0] + self.dx, cell[1] + self.dy


_OPPOSITE: Dict[Direction, Direction] = {
    Direction.UP: Direction.DOWN,
    Direction.DOWN: Direction.UP,
    Direction.LEFT: Direction.RIGHT,
    Direction.RIGHT: Direction.LEFT,
}


class GameState(Enum):
    """完整游戏流程状态机（截图 2）。

    MENU / SETTINGS / LEADERBOARD 属于菜单态；READY 是开局倒计时；
    PLAYING ↔ PAUSED 是游戏态；GAME_OVER / WON 是结算态。
    """

    MENU = auto()
    READY = auto()
    PLAYING = auto()
    PAUSED = auto()
    SETTINGS = auto()
    LEADERBOARD = auto()
    ACHIEVEMENTS = auto()
    SKINS = auto()
    GAME_OVER = auto()
    WON = auto()
    REPLAY = auto()          # 录像列表（回放播放时复用 PLAYING 状态）


class ControlMode(Enum):
    """蛇的控制来源；作为设置项存在，不改变既有四种游戏玩法。"""

    PLAYER = "player"
    AI = "ai"
    DEMO = "demo"           # AI 自动寻路 + 显示搜索过程

    @property
    def is_ai(self) -> bool:
        return self is not ControlMode.PLAYER


class GameMode(Enum):
    """截图 3：四种玩法。经典与障碍为初期重点，限时与生存同样已实现。"""

    CLASSIC = auto()
    CHALLENGE = auto()
    TIME_ATTACK = auto()
    SURVIVAL = auto()


@dataclass(frozen=True)
class ModeInfo:
    label: str
    english: str
    description: str
    color: Tuple[int, int, int]


MODE_INFO: Dict[GameMode, ModeInfo] = {
    GameMode.CLASSIC: ModeInfo(
        "经典模式", "CLASSIC", "保留核心规则，随分数加速，挑战最高分", COLOR_ACCENT
    ),
    GameMode.CHALLENGE: ModeInfo(
        "障碍模式", "CHALLENGE", "地图随机生成墙壁，需要规划移动路线", COLOR_GOLD
    ),
    GameMode.TIME_ATTACK: ModeInfo(
        "限时模式", "TIME ATTACK", "60 秒内尽量得分，黄金食物奖励时间", COLOR_NEON_PINK
    ),
    GameMode.SURVIVAL: ModeInfo(
        "生存模式", "SURVIVAL", "持续加速、地图逐步缩小，考验生存能力", COLOR_NEON_CYAN
    ),
}

# 开局引导文案：按当前键位方案与玩法组合，纯展示，不参与任何规则判定。
KEY_HINTS: Dict[int, str] = {
    0: "方向键 / WASD 转向",
    1: "WASD 转向",
    2: "IJKL 转向",
}
MODE_HINTS: Dict[GameMode, str] = {
    GameMode.CLASSIC: "吃发光果实得分 · ESC 暂停",
    GameMode.CHALLENGE: "避开晶体障碍 · ESC 暂停",
    GameMode.TIME_ATTACK: "黄金果实奖励时间 · ESC 暂停",
    GameMode.SURVIVAL: "危险区会逐步收缩 · ESC 暂停",
}


@dataclass(frozen=True)
class Skin:
    """一套完整配色：蛇身 / 食物 / 棋盘主题一起切换。"""

    code: str
    name: str
    english: str
    head: Color
    body: Color
    body_alt: Color
    food: Color
    food_hi: Color
    board: Color
    grid: Color


SKINS: Tuple[Skin, ...] = (
    Skin("neon", "霓虹青绿", "NEON", COLOR_HEAD, COLOR_BODY, COLOR_BODY_ALT,
         COLOR_FOOD, COLOR_FOOD_HILIGHT, COLOR_BOARD, COLOR_GRID),
    Skin("glacier", "冰川蓝", "GLACIER", (226, 250, 255), (86, 181, 232),
         (54, 134, 190), (255, 196, 92), (255, 236, 178), (8, 14, 28),
         (24, 38, 58)),
    Skin("ember", "熔岩橙", "EMBER", (255, 226, 178), (238, 126, 62),
         (186, 78, 42), (255, 96, 158), (255, 190, 220), (22, 10, 12),
         (52, 28, 30)),
    Skin("toxic", "剧毒绿", "TOXIC", (226, 255, 186), (150, 214, 70),
         (100, 158, 44), (255, 92, 92), (255, 188, 172), (10, 18, 10),
         (28, 48, 28)),
    Skin("candy", "糖果粉", "CANDY", (255, 226, 244), (244, 126, 190),
         (196, 82, 146), (255, 212, 86), (255, 240, 176), (20, 10, 24),
         (48, 28, 56)),
    Skin("aurum", "黄金甲", "AURUM", (255, 244, 204), (226, 184, 72),
         (172, 132, 42), (108, 220, 255), (190, 240, 255), (20, 16, 8),
         (52, 44, 24)),
)


@dataclass(frozen=True)
class DifficultyLevel:
    label: str
    initial_speed: int
    speed_up_every: int
    max_speed: int


DIFFICULTIES: Tuple[DifficultyLevel, ...] = (
    DifficultyLevel("轻松", 5, 8, 16),
    DifficultyLevel("标准", 8, 5, 20),
    DifficultyLevel("硬核", 12, 3, 26),
)

# 分辨率档位只改变格子像素尺寸，棋盘格数不变，玩法完全一致。
RESOLUTIONS: Tuple[Tuple[int, str], ...] = (
    (20, "紧凑 20px"), (24, "标准 24px"), (30, "放大 30px"),
)

# 速度微调直接叠加到难度档的初速上，避免改动分数加速规则。
SPEED_BONUSES: Tuple[Tuple[int, str], ...] = (
    (-2, "慢速 -2"), (0, "标准"), (2, "快速 +2"), (4, "极速 +4"),
)

# 寻路算法（与策略难度解耦）：只决定「怎么算路径」，不决定「AI 有多强」。
AI_ALGORITHMS: Tuple[Tuple[str, str], ...] = (
    ("BFS", "广度优先"), ("AStar", "A* 启发式"), ("Hamilton", "哈密顿回路"),
)

# AI 策略难度：真正体现 AI 强弱的梯度。
# 0 保守：优先保证生存，绕行时留更大安全边际；
# 1 均衡：跟随最短路，做基本安全检查；
# 2 激进：容忍更低安全边际，优先抢分；
# 3 长期：优先哈密顿安全回路，追求长局稳定。
AI_STRATEGIES: Tuple[Tuple[str, str], ...] = (
    ("conservative", "保守-求生"), ("balanced", "均衡"),
    ("aggressive", "激进-抢分"), ("longterm", "长期规划"),
)

REPLAY_SPEEDS: Tuple[int, ...] = (1, 2, 4)


class Snake:
    """蛇身与转向缓冲；用 deque 做 O(1) 头尾更新，维护空闲格集合。"""

    def __init__(self, spawn: Cell, direction: Direction, max_buffered_turns: int) -> None:
        self.body: Deque[Cell] = deque([spawn])
        self.direction = direction
        self._max_buffered_turns = max_buffered_turns
        self._turns: Deque[Direction] = deque()
        self._occupied: Set[Cell] = {spawn}

    @property
    def head(self) -> Cell:
        return self.body[0]

    @property
    def occupied(self) -> Set[Cell]:
        return self._occupied

    @property
    def tail(self) -> Cell:
        return self.body[-1]

    def queue_turn(self, new_direction: Direction) -> bool:
        """缓冲转向：拒绝掉头与过长队列，以队尾方向判断避免连按 180° 自杀。"""
        if not self._turns:
            last = self.direction
        else:
            last = self._turns[-1]
        if new_direction is last.opposite or new_direction is last:
            return False
        if len(self._turns) >= self.max_buffered_turns:
            return False
        self._turns.append(new_direction)
        return True

    @property
    def max_buffered_turns(self) -> int:
        return self._max_buffered_turns

    def consume_turn(self) -> None:
        if self._turns:
            self.direction = self._turns.popleft()

    def clear_turns(self) -> None:
        self._turns.clear()

    def next_head(self) -> Cell:
        return self.direction.apply(self.head)

    def body_collides(self, cell: Cell, will_grow: bool) -> bool:
        """不增长时尾巴会在同一步移开，进入原尾格合法；增长时必须检查全部蛇身。"""
        if cell not in self._occupied:
            return False
        return will_grow or cell != self.tail

    def move(self, new_head: Cell, grow: bool) -> Optional[Cell]:
        """前进一步；返回被释放的尾格（增长时返回 None）。"""
        tail = None if grow else self.body[-1]
        if not grow:
            self._occupied.discard(tail)
            self.body.pop()
        self.body.appendleft(new_head)
        self._occupied.add(new_head)
        return tail


class FoodKind(Enum):
    NORMAL = auto()
    GOLDEN = auto()


@dataclass(frozen=True)
class Food:
    """一块食物。TTL 为 None 表示常驻；黄金食物有倒计时。"""

    cell: Cell
    kind: FoodKind
    score: int
    ttl: Optional[float] = None


class PowerUpKind(Enum):
    SLOW = auto()    # 冰晶：减速
    SPEED = auto()   # 闪电：加速
    SHIELD = auto()  # 护盾：抵消一次死亡


@dataclass(frozen=True)
class PowerUp:
    cell: Cell
    kind: PowerUpKind
    ttl: float


class EffectManager:
    """独立管理临时效果，避免把道具分支堆进 SnakeGame.step。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._timers: Dict[PowerUpKind, float] = {}
        self._shields = 0

    def activate(self, kind: PowerUpKind) -> None:
        if kind is PowerUpKind.SHIELD:
            self._shields = min(3, self._shields + 1)
        else:
            self._timers[kind] = self.config.effect_duration

    def advance(self, seconds: float) -> None:
        """按逻辑时间推进；用列表复制键，避免遍历中改字典。"""
        for kind in list(self._timers):
            remaining = self._timers[kind] - seconds
            if remaining <= 0.0:
                del self._timers[kind]
            else:
                self._timers[kind] = remaining

    def remaining(self, kind: PowerUpKind) -> float:
        return self._timers.get(kind, 0.0)

    def speed_multiplier(self) -> float:
        if self._timers.get(PowerUpKind.SLOW, 0.0) > 0.0:
            return self.config.slow_factor
        if self._timers.get(PowerUpKind.SPEED, 0.0) > 0.0:
            return self.config.fast_factor
        return 1.0

    def consume_shield(self) -> bool:
        if self._shields <= 0:
            return False
        self._shields -= 1
        return True

    @property
    def shields(self) -> int:
        return self._shields

    def active(self) -> List[Tuple[PowerUpKind, float]]:
        """按剩余时间降序返回，供 HUD 稳定绘制。"""
        items = [(kind, time_left) for kind, time_left in self._timers.items() if time_left > 0]
        items.sort(key=lambda item: item[1], reverse=True)
        return items

    def clear(self) -> None:
        self._timers.clear()
        self._shields = 0


@dataclass(frozen=True)
class StepResult:
    """一个逻辑步的可观察结果，供反馈层使用，也便于断言测试。"""

    state: GameState = GameState.PLAYING
    ate_food: bool = False
    food_kind: Optional[FoodKind] = None
    got_powerup: Optional[PowerUpKind] = None
    shield_blocked: bool = False
    food_expired: bool = False
    time_up: bool = False
    reason: str = ""


class SnakeGame:
    """规则层：不接触 pygame，可用固定输入序列做无头测试。

    用 _free_cells 维护「全部格子 - 蛇身 - 食物 - 道具 - 障碍 - 危险区」，
    生成时一次随机选择即可，不会在棋盘接近填满时退化成死循环。
    """

    def __init__(self, config: Config, rng: Optional[random.Random] = None,
                 seed: Optional[int] = None) -> None:
        self.config = config
        self.seed = seed
        self.rng = rng if rng is not None else (
            random.Random(seed) if seed is not None else random.Random()
        )
        self.mode = GameMode.CLASSIC
        self.difficulty = config.difficulty
        self.state = GameState.MENU
        self.ready_remaining = config.ready_seconds
        self.high_score = 0
        self._reset_round()

    # ---- 状态流转（截图 2） ----

    def show_menu(self) -> None:
        self.state = GameState.MENU

    def open_settings(self) -> None:
        self.state = GameState.SETTINGS

    def close_settings(self) -> None:
        self.state = GameState.MENU

    def open_leaderboard(self) -> None:
        self.state = GameState.LEADERBOARD

    def close_leaderboard(self) -> None:
        self.state = GameState.MENU

    def open_achievements(self) -> None:
        self.state = GameState.ACHIEVEMENTS

    def close_achievements(self) -> None:
        self.state = GameState.MENU

    def open_skins(self) -> None:
        self.state = GameState.SKINS

    def close_skins(self) -> None:
        self.state = GameState.MENU

    def open_replays(self) -> None:
        self.state = GameState.REPLAY

    def close_replays(self) -> None:
        self.state = GameState.MENU

    def start(self, mode: GameMode, difficulty: Optional[int] = None,
              seed: Optional[int] = None) -> None:
        """开新局；seed 非空时重置随机源，保证录像可确定性重放。"""
        self.mode = mode
        if difficulty is not None:
            self.difficulty = difficulty
        if seed is not None:
            self.seed = seed
            self.rng = random.Random(seed)
        self._reset_round()
        self.state = GameState.READY
        self.ready_remaining = self.config.ready_seconds

    def begin(self) -> None:
        if self.state is GameState.READY:
            self.state = GameState.PLAYING

    def pause(self) -> None:
        if self.state is GameState.PLAYING:
            self.state = GameState.PAUSED

    def resume(self) -> None:
        if self.state is GameState.PAUSED:
            # 经 READY 短暂缓冲再开动，给玩家重新就位的时间，避免松手瞬间撞死
            self.ready_remaining = min(1.2, self.config.ready_seconds)
            self.state = GameState.READY

    def restart(self) -> None:
        """保留当前模式与难度重开一局。"""
        self.start(self.mode, self.difficulty)

    def to_menu(self) -> None:
        self.state = GameState.MENU

    def is_playing(self) -> bool:
        return self.state is GameState.PLAYING

    def is_over(self) -> bool:
        return self.state in (GameState.GAME_OVER, GameState.WON)

    def is_ui_state(self) -> bool:
        return self.state in (
            GameState.MENU, GameState.SETTINGS, GameState.LEADERBOARD,
            GameState.ACHIEVEMENTS, GameState.SKINS, GameState.REPLAY,
            GameState.PAUSED, GameState.GAME_OVER, GameState.WON,
        )

    # ---- 回合初始化 ----

    def _reset_round(self) -> None:
        level = DIFFICULTIES[max(0, min(self.difficulty, len(DIFFICULTIES) - 1))]
        self._initial_speed = level.initial_speed
        self._speed_up_every = level.speed_up_every
        self._max_speed = level.max_speed

        spawn = (self.config.grid_width // 2, self.config.grid_height // 2)
        self.snake = Snake(
            spawn, Direction.RIGHT, self.config.max_buffered_turns
        )
        self._free_cells: Set[Cell] = {
            (x, y)
            for x in range(self.config.grid_width)
            for y in range(self.config.grid_height)
        } - set(self.snake.body)

        self.obstacles: Set[Cell] = set()
        if self.mode is GameMode.CHALLENGE:
            self._generate_obstacles()

        self.danger_margin = 0
        self.score = 0
        self.step_count = 0       # 录像按逻辑步编号，而非渲染帧
        self.elapsed = 0.0
        self.food_eaten = 0
        self.combo = 0             # 连击数（窗口内吃食物+1，超时清零）
        self.max_combo = 0         # 本局最高连击
        self.combo_steps = 0       # 距上次吃到食物已走过的逻辑步数
        self.last_gain = 0         # 最近一次吃食物的实际得分（含连击倍率）
        self.shield_blocks = 0     # 本局护盾抵挡次数（成就判定用）
        self.invulnerable_steps = 0  # 护盾抵挡后的短暂保护步数
        self.death_reason = ""
        self.effects = EffectManager(self.config)
        self.time_left: Optional[float] = (
            self.config.time_attack_seconds if self.mode is GameMode.TIME_ATTACK else None
        )
        self._next_powerup_at = self.config.powerup_spawn_every
        self.food = self._spawn_food()
        self.powerup: Optional[PowerUp] = None
        self._sync_danger_cells()

    def _reachable_free_count(self, start: Cell,
                              free: Set[Cell]) -> int:
        """从 start 做 BFS，返回可到达的空闲格数量。"""
        width, height = self.config.grid_width, self.config.grid_height
        seen = {start}
        queue: Deque[Cell] = deque([start])
        while queue:
            cell = queue.popleft()
            for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                neighbor = (cell[0] + dx, cell[1] + dy)
                if not (0 <= neighbor[0] < width and 0 <= neighbor[1] < height):
                    continue
                if neighbor in seen or neighbor not in free:
                    continue
                seen.add(neighbor)
                queue.append(neighbor)
        return len(seen)

    def _generate_obstacles(self) -> None:
        """障碍避开出生点附近，并做 BFS 连通性检测，避免把地图切碎。"""
        width, height = self.config.grid_width, self.config.grid_height
        sx, sy = width // 2, height // 2
        spawn = (sx, sy)
        candidates = sorted(
            cell for cell in self._free_cells
            if abs(cell[0] - sx) + abs(cell[1] - sy) > 5
            and 1 <= cell[0] < width - 1 and 1 <= cell[1] < height - 1
        )
        count = min(22, len(candidates) // 5)
        if count <= 0:
            return
        base_free = set(self._free_cells)
        best: Optional[Set[Cell]] = None
        for _ in range(12):
            chosen = set(self.rng.sample(candidates, count))
            trial_free = base_free - chosen
            reachable = self._reachable_free_count(spawn, trial_free)
            # 要求至少 85% 的空闲格与出生点连通，保证有合理的生存空间
            if reachable >= len(trial_free) * 0.85:
                best = chosen
                break
            # 记录连通性最好的一组作为兜底
            if best is None or reachable > self._reachable_free_count(
                spawn, base_free - best
            ):
                best = chosen
        if best is None:
            best = set()
        self.obstacles = set(best)
        self._free_cells = base_free - best

    def _spawn_food(self, kind: Optional[FoodKind] = None) -> Optional[Food]:
        if not self._free_cells:
            return None
        cell = self.rng.choice(sorted(self._free_cells))
        self._free_cells.discard(cell)
        if kind is None:
            kind = (
                FoodKind.GOLDEN
                if self.rng.random() < self.config.golden_chance
                else FoodKind.NORMAL
            )
        if kind is FoodKind.GOLDEN:
            return Food(cell, kind, self.config.golden_score, self.config.golden_ttl)
        return Food(cell, kind, self.config.score_per_food)

    def _spawn_powerup(self) -> None:
        if self.powerup is not None or not self._free_cells:
            return
        cell = self.rng.choice(sorted(self._free_cells))
        self._free_cells.discard(cell)
        kind = self.rng.choice(list(PowerUpKind))
        self.powerup = PowerUp(cell, kind, self.config.powerup_ttl)

    def _in_danger(self, cell: Cell) -> bool:
        margin = self.danger_margin
        if margin <= 0:
            return False
        x, y = cell
        return (
            x < margin or y < margin
            or x >= self.config.grid_width - margin
            or y >= self.config.grid_height - margin
        )

    def _sync_danger_cells(self) -> None:
        """把危险区格子从空闲集合中移除；用 list 复制避免遍历中修改。"""
        if self.danger_margin <= 0:
            return
        for cell in list(self._free_cells):
            if self._in_danger(cell):
                self._free_cells.discard(cell)

    def _release_cell(self, cell: Cell) -> None:
        """归还格子到空闲集合；危险区格子永不归还，避免在其上生成食物。"""
        if not self._in_danger(cell):
            self._free_cells.add(cell)

    def _shrink(self) -> None:
        """生存模式：危险区向内收缩一格。

        职责单一：只扩大危险区并同步空闲格，顺带清除落入危险区的道具。
        食物不在本方法内重新生成——上一版在这里 spawn 临时食物后又被
        step() 末尾的 spawn 覆盖，导致临时食物格子永久泄漏、并可能把
        刚被吃掉的蛇头格当作空闲格放回。食物统一由 step() 末尾生成。
        """
        max_margin = min(self.config.grid_width, self.config.grid_height) // 2 - 3
        if self.danger_margin >= max_margin:
            return
        self.danger_margin += 1
        self._sync_danger_cells()
        # 道具落入危险区后无法再被拾取，直接清除（不归还危险区格子）
        if self.powerup is not None and self._in_danger(self.powerup.cell):
            self.powerup = None

    # ---- 规则推进 ----

    @property
    def move_fps(self) -> float:
        """每秒移动格数：分数平滑渐近逼近难度上限 + 生存收缩 - 道具修正。

        旧实现为 score // speed_up_every 的线性阶梯并封顶，标准档吃 6 块食物
        （60 分）即达上限，此后速度永久不变，成长感消失。改为渐近曲线
        start + (ceiling - start) * (1 - exp(-score / K))；K 由难度档的
        speed_up_every 推导，越硬核逼近上限越快，三档差异保留且不再早封顶。
        """
        start = self._initial_speed + self.config.speed_bonus
        ceiling = max(self._max_speed, start)
        scale = max(1.0, self._speed_up_every * 30.0)
        progress = 1.0 - math.exp(-self.score / scale)
        base = start + (ceiling - start) * progress
        speed = base * self.effects.speed_multiplier()
        if self.mode is GameMode.SURVIVAL:
            speed += self.danger_margin * 0.35
        return round(max(2.0, min(speed, self._max_speed * 1.6)), 2)

    def combo_multiplier(self) -> float:
        """当前连击倍率：1.0 起，每多一连 +0.25，2.0 封顶。"""
        return min(
            COMBO_MULTIPLIER_CAP,
            1.0 + max(0, self.combo - 1) * COMBO_MULTIPLIER_STEP,
        )

    @property
    def move_interval(self) -> float:
        return 1.0 / self.move_fps

    def queue_turn(self, direction: Direction) -> bool:
        if self.state is not GameState.PLAYING:
            return False
        return self.snake.queue_turn(direction)

    def _safe_escape_direction(self) -> Optional[Direction]:
        """护盾触发后，找一个当前可安全落子的方向（非反向）。"""
        head = self.snake.head
        best: Optional[Tuple[int, Direction]] = None
        for direction in Direction:
            if direction is self.snake.direction.opposite:
                continue
            cell = direction.apply(head)
            if self._out_of_bounds(cell) or cell in self.obstacles \
                    or self._in_danger(cell) or self.snake.body_collides(cell, False):
                continue
            freedom = sum(
                1 for d in Direction
                if not (
                    self._out_of_bounds(d.apply(cell))
                    or d.apply(cell) in self.obstacles
                    or self._in_danger(d.apply(cell))
                    or self.snake.body_collides(d.apply(cell), False)
                )
            )
            if best is None or freedom > best[0]:
                best = (freedom, direction)
        return best[1] if best is not None else None

    def _death_reason(self, cell: Cell, will_grow: bool) -> str:
        x, y = cell
        if not (0 <= x < self.config.grid_width and 0 <= y < self.config.grid_height):
            return "撞上边界"
        if self._in_danger(cell):
            return "进入危险区"
        if cell in self.obstacles:
            return "撞上障碍"
        if cell in self.snake.occupied:
            return "咬到自己"
        return "游戏结束"

    def _apply_food(self, result: StepResult) -> StepResult:
        """统一的食物结算：普通移动 / 护盾改向 / 无敌逃生共用同一套效果。

         Previously the shield branches only added score, so golden-food time
        bonus, survival shrink, power-up thresholds and win detection were
        skipped. Keeping the settlement here prevents future food effects
        from being forgotten by special movement branches.
        """
        if not result.ate_food or self.food is None:
            return result
        kind = self.food.kind
        gain = int(self.food.score * self.combo_multiplier())
        self.score += gain
        self.last_gain = gain
        self.food_eaten += 1
        result = replace(result, food_kind=kind)
        if kind is FoodKind.GOLDEN and self.time_left is not None:
            self.time_left = min(
                self.config.time_attack_seconds + 20.0,
                self.time_left + self.config.time_bonus_golden,
            )
        if (
            self.mode is GameMode.SURVIVAL
            and self.food_eaten % self.config.survival_shrink_every == 0
        ):
            self._shrink()
        if self.food_eaten >= self._next_powerup_at:
            self._spawn_powerup()
            self._next_powerup_at += self.config.powerup_spawn_every
        self.food = self._spawn_food()
        if self.food is None:
            self.state = GameState.WON
            self.snake.clear_turns()
            result = replace(result, state=self.state)
        return result

    def _advance_to(self, new_head: Cell, will_grow: bool,
                    result: StepResult) -> StepResult:
        """唯一的一步推进入口：移动、空闲格同步、连击与拾取结算。"""
        tail = self.snake.move(new_head, will_grow)
        if tail is not None:
            self._release_cell(tail)
        self._free_cells.discard(new_head)
        self._sync_danger_cells()
        # 连击按最终落点判定：护盾改向后食物可能换了一格。
        # 允许在 COMBO_WINDOW_STEPS 步内绕路再吃下一块，超时才断连击。
        if will_grow:
            self.combo += 1
            self.max_combo = max(self.max_combo, self.combo)
            self.combo_steps = 0
        else:
            self.combo_steps += 1
            if self.combo_steps > COMBO_WINDOW_STEPS:
                self.combo = 0
                self.combo_steps = 0
        result = replace(result, ate_food=will_grow)
        result = self._apply_food(result)
        if self.powerup is not None and new_head == self.powerup.cell:
            kind = self.powerup.kind
            self.effects.activate(kind)
            self.powerup = None
            result = replace(result, got_powerup=kind)
        return result

    def step(self) -> StepResult:
        """推进一个逻辑步（一格移动）。非 PLAYING 时为空操作。"""
        if self.state is not GameState.PLAYING:
            return StepResult(state=self.state)

        interval = self.move_interval
        self.step_count += 1
        self.elapsed += interval
        self.effects.advance(interval)
        if self.invulnerable_steps > 0:
            self.invulnerable_steps -= 1

        # 限时模式：时间到立即结算，本步不再移动
        if self.time_left is not None:
            self.time_left = max(0.0, self.time_left - interval)
            if self.time_left <= 0.0:
                self.state = GameState.GAME_OVER
                self.death_reason = "时间到"
                self.snake.clear_turns()
                return StepResult(state=self.state, time_up=True, reason="时间到")

        # 黄金食物限时：过期后换成普通食物
        expired = False
        if self.food is not None and self.food.ttl is not None:
            remaining = self.food.ttl - interval
            if remaining <= 0.0:
                self._release_cell(self.food.cell)
                self.food = self._spawn_food(FoodKind.NORMAL)
                expired = True
            else:
                self.food = replace(self.food, ttl=remaining)

        # 道具过期归还空闲格
        if self.powerup is not None:
            remaining = self.powerup.ttl - interval
            if remaining <= 0.0:
                self._release_cell(self.powerup.cell)
                self.powerup = None
            else:
                self.powerup = replace(self.powerup, ttl=remaining)

        self.snake.consume_turn()
        new_head = self.snake.next_head()
        will_grow = self.food is not None and new_head == self.food.cell

        hit = (
            self._out_of_bounds(new_head)
            or new_head in self.obstacles
            or self._in_danger(new_head)
            or self.snake.body_collides(new_head, will_grow)
        )
        if hit:
            if self.invulnerable_steps <= 0 and self.effects.consume_shield():
                # 护盾不只是「延迟一次死亡」：立即改向到安全格继续移动，
                # 并给几步无敌容错，让玩家有机会重新规划方向。
                self.shield_blocks += 1
                self.invulnerable_steps = self.config.shield_invulnerable_steps
                self.snake.clear_turns()
                escape = self._safe_escape_direction()
                if escape is not None:
                    self.snake.direction = escape
                    new_head = self.snake.next_head()
                    will_grow = self.food is not None and new_head == self.food.cell
                    hit = (
                        self._out_of_bounds(new_head)
                        or new_head in self.obstacles
                        or self._in_danger(new_head)
                        or self.snake.body_collides(new_head, will_grow)
                    )
                if not hit:
                    # 走统一入口：逃生方向若踩到食物，正常拾取并触发全部效果
                    return self._advance_to(
                        new_head, will_grow,
                        StepResult(
                            shield_blocked=True, reason="护盾抵挡",
                            food_expired=expired,
                        ),
                    )
            if self.invulnerable_steps > 0:
                # 无敌窗口内撞到障碍：强制改向并跳过本步伤害，但不穿墙。
                self.snake.clear_turns()
                escape = self._safe_escape_direction()
                if escape is not None:
                    self.snake.direction = escape
                    new_head = self.snake.next_head()
                    will_grow = self.food is not None and new_head == self.food.cell
                    hit = (
                        self._out_of_bounds(new_head)
                        or new_head in self.obstacles
                        or self._in_danger(new_head)
                        or self.snake.body_collides(new_head, will_grow)
                    )
                    if not hit:
                        # 与护盾分支共用结算，避免食物留在蛇头下面
                        return self._advance_to(
                            new_head, will_grow,
                            StepResult(
                                shield_blocked=True, reason="护盾无敌",
                                food_expired=expired,
                            ),
                        )
            self.state = GameState.GAME_OVER
            self.death_reason = self._death_reason(new_head, will_grow)
            self.snake.clear_turns()
            return StepResult(state=self.state, reason=self.death_reason)

        # 普通移动同样走统一入口，保证三种移动路径的拾取规则完全一致
        return self._advance_to(
            new_head, will_grow, StepResult(food_expired=expired)
        )

    def _out_of_bounds(self, cell: Cell) -> bool:
        x, y = cell
        return not (0 <= x < self.config.grid_width and 0 <= y < self.config.grid_height)


# ========== AI 层：寻路 / 安全评估（不依赖 pygame，可无头验证） ==========

@dataclass
class AiStatus:
    """AI 的可观察状态，供 HUD、演示模式与测试断言共用。"""

    algorithm: str = "BFS"
    status: str = "待机"       # 待机 / 跟随路径 / 重新规划 / 受阻-绕行 / 无目标
    target: Optional[Cell] = None
    path_length: int = 0
    nodes_explored: int = 0
    replans: int = 0
    path: Tuple[Cell, ...] = ()
    explored: Tuple[Cell, ...] = ()


class PathFinder:
    """规则层寻路器：BFS / A* / 哈密顿安全回路，目标默认当前食物。"""

    OFFSETS: Tuple[Tuple[int, int, Direction], ...] = (
        (0, -1, Direction.UP), (0, 1, Direction.DOWN),
        (-1, 0, Direction.LEFT), (1, 0, Direction.RIGHT),
    )

    def __init__(self, config: Config) -> None:
        self.config = config
        self._cycle: Optional[List[Cell]] = None
        self._cycle_valid = False

    def passable(self, game: SnakeGame, cell: Cell) -> bool:
        """边界 / 障碍 / 危险区 / 蛇身都视为不可走；保守地把尾格也挡住。"""
        return not (
            game._out_of_bounds(cell)
            or cell in game.obstacles
            or game._in_danger(cell)
            or cell in game.snake.occupied
        )

    def neighbors(self, cell: Cell):
        for dx, dy, direction in self.OFFSETS:
            yield direction, (cell[0] + dx, cell[1] + dy)

    @staticmethod
    def _reconstruct(came: Dict[Cell, Optional[Cell]], target: Cell) -> List[Cell]:
        path = [target]
        while came[path[-1]] is not None:
            path.append(came[path[-1]])  # type: ignore[arg-type]
        path.reverse()
        return path

    def bfs(self, game: SnakeGame, start: Cell,
            target: Cell) -> Tuple[List[Cell], Set[Cell]]:
        queue: Deque[Cell] = deque([start])
        came: Dict[Cell, Optional[Cell]] = {start: None}
        while queue:
            cell = queue.popleft()
            if cell == target:
                return self._reconstruct(came, target), set(came)
            for _, neighbor in self.neighbors(cell):
                if neighbor in came or not self.passable(game, neighbor):
                    continue
                came[neighbor] = cell
                queue.append(neighbor)
        return [], set(came)

    def astar(self, game: SnakeGame, start: Cell,
              target: Cell) -> Tuple[List[Cell], Set[Cell]]:
        counter = 0
        heap: List[Tuple[int, int, Cell]] = []
        came: Dict[Cell, Optional[Cell]] = {start: None}
        g_score: Dict[Cell, int] = {start: 0}
        heapq.heappush(heap, (self._heuristic(start, target), counter, start))
        while heap:
            _, _, cell = heapq.heappop(heap)
            if cell == target:
                return self._reconstruct(came, target), set(g_score)
            for _, neighbor in self.neighbors(cell):
                if not self.passable(game, neighbor):
                    continue
                tentative = g_score[cell] + 1
                if tentative >= g_score.get(neighbor, 1 << 30):
                    continue
                came[neighbor] = cell
                g_score[neighbor] = tentative
                counter += 1
                heapq.heappush(
                    heap, (tentative + self._heuristic(neighbor, target),
                           counter, neighbor)
                )
        return [], set(g_score)

    @staticmethod
    def _heuristic(cell: Cell, target: Cell) -> int:
        return abs(cell[0] - target[0]) + abs(cell[1] - target[1])

    def _build_cycle(self) -> bool:
        """构造覆盖整盘的安全回路（高度需为偶数，否则退回 A*）。"""
        width, height = self.config.grid_width, self.config.grid_height
        if height < 2 or height % 2 != 0 or width < 2:
            self._cycle, self._cycle_valid = None, False
            return False
        cycle: List[Cell] = [(0, 0)]
        cycle.extend((x, 0) for x in range(1, width))
        for y in range(1, height):
            xs = range(width - 1, 0, -1) if y % 2 else range(1, width)
            cycle.extend((x, y) for x in xs)
        cycle.extend((0, y) for y in range(height - 1, 0, -1))
        # 校验闭合性与覆盖度，避免配置变化时产生非法回路
        ordered = cycle + [cycle[0]]
        valid = len(cycle) == width * height and all(
            self._heuristic(ordered[i], ordered[i + 1]) == 1
            for i in range(len(cycle))
        )
        self._cycle, self._cycle_valid = cycle, valid
        return valid

    def hamilton(self, game: SnakeGame, start: Cell,
                 target: Cell) -> Tuple[List[Cell], Set[Cell]]:
        if self._cycle is None and not self._build_cycle():
            return [], set()
        if not self._cycle_valid or self._cycle is None:
            return [], set()
        cycle = self._cycle
        index = {cell: i for i, cell in enumerate(cycle)}
        if start not in index or target not in index:
            return [], set()
        total = len(cycle)
        current = index[start]
        goal = index[target]
        distance = (goal - current) % total
        # 回路上只要有阻断点就放弃该策略，交给上层改用 A* 重新规划
        for offset in range(1, distance + 1):
            cell = cycle[(current + offset) % total]
            if not self.passable(game, cell):
                return [], set(cycle)
        path = [cycle[(current + offset) % total] for offset in range(distance + 1)]
        return path, set(cycle)

    def tail_reachable(self, game: SnakeGame, new_head: Cell,
                       will_grow: bool = False) -> bool:
        """一步之后是否仍有足够空间，防止把自己困死在封闭区域里。

        分两种情形，不能混为一谈：

        * 不增长：尾格在同一步腾空，能到达旧尾格就说明存在逃生通道。
        * 增长：尾格仍被占用，「到达尾格」这个目标本身就不成立；
          此时改为用 BFS 统计移动后的可达自由格面积，只有当面积足以
          容纳增长后的蛇身（另留少量机动余量）时才判定安全。

        旧实现在增长时仍要求到达尾格，导致蛇长 > 2 时任何吃食物的方向
        都会被判为不安全，AI 因此绕开食物——这是需要避免的回归。
        """
        body = list(game.snake.body)
        if len(body) <= 2:
            return True
        tail = body[-1]
        growing = bool(will_grow)
        blocked = set(body) if growing else set(body[:-1])
        blocked.discard(new_head)
        # 增长后蛇身长度 = 当前长度 + 1，再留 2 格作为转向余量
        required_space = len(body) + 3
        queue: Deque[Cell] = deque([new_head])
        seen = {new_head}
        while queue:
            cell = queue.popleft()
            if not growing and cell == tail:
                return True
            for _, neighbor in self.neighbors(cell):
                if neighbor in seen or neighbor in blocked:
                    continue
                if not growing and neighbor == tail:
                    # 尾格即将腾空，是合法的逃生目标
                    pass
                elif not self.passable(game, neighbor):
                    continue
                seen.add(neighbor)
                queue.append(neighbor)
            if growing and len(seen) >= required_space:
                return True
        return growing and len(seen) >= required_space

    def direction_to(self, start: Cell, target: Cell) -> Optional[Direction]:
        for dx, dy, direction in self.OFFSETS:
            if (start[0] + dx, start[1] + dy) == target:
                return direction
        return None

    def safe_direction(self, game: SnakeGame, path: Sequence[Cell]) -> Optional[Direction]:
        """沿路径选取第一步；若安全评估不通过则尝试其余安全邻居。"""
        head = game.snake.head
        candidates: List[Cell] = []
        if path and len(path) > 1:
            candidates.append(path[1])
        for _, neighbor in self.neighbors(head):
            if neighbor not in candidates:
                candidates.append(neighbor)
        for cell in candidates:
            direction = self.direction_to(head, cell)
            # 规则层的转向缓冲一律拒绝反向，与蛇长无关；AI 必须提前绕行
            if direction is game.snake.direction.opposite:
                continue
            growing = game.food is not None and cell == game.food.cell
            if not self.passable(game, cell) and not (
                cell in game.snake.occupied and cell == game.snake.tail
                and not growing
            ):
                continue
            if not self.tail_reachable(game, cell, growing):
                continue
            return direction
        return None

    def fallback(self, game: SnakeGame) -> Optional[Direction]:
        """无可达路径时的兜底：选安全且周围空位最多的方向拖延并等待重规划。"""
        head = game.snake.head
        best: Optional[Tuple[int, int, Direction]] = None
        for direction, neighbor in self.neighbors(head):
            if direction is game.snake.direction.opposite:
                continue
            growing = game.food is not None and neighbor == game.food.cell
            if not self.passable(game, neighbor) and not (
                neighbor in game.snake.occupied and neighbor == game.snake.tail
                and not growing
            ):
                continue
            if not self.tail_reachable(game, neighbor, growing):
                continue
            freedom = sum(
                1 for _, cell in self.neighbors(neighbor)
                if self.passable(game, cell)
            )
            score = -freedom
            if best is None or score < best[0]:
                best = (score, neighbor[0] + neighbor[1], direction)
        return best[2] if best is not None else None


class AiController:
    """寻路算法与策略难度解耦；缓存路径，仅在必要时重规划。

    - 寻路算法（config.ai_difficulty）：BFS / A* / Hamilton，只决定怎么算路径。
    - 策略难度（config.ai_strategy）：保守 / 均衡 / 激进 / 长期，决定如何取舍风险与收益。
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.finder = PathFinder(config)
        self.status = AiStatus()
        self._target: Optional[Cell] = None
        self._path: Tuple[Cell, ...] = ()
        self._path_explored: Tuple[Cell, ...] = ()

    def reset(self) -> None:
        self.status = AiStatus()
        self._target = None
        self._path = ()
        self._path_explored = ()

    # (食物收益, 可用空间, 碰撞风险惩罚, 路径一致性) 权重；索引对应四种策略
    STRATEGY_WEIGHTS: Tuple[Tuple[float, float, float, float], ...] = (
        (1.0, 6.0, 8.0, 2.0),    # 保守求生：空间与安全优先
        (4.0, 2.0, 3.0, 3.0),    # 均衡：得分与生存兼顾
        (10.0, 0.5, 1.0, 2.0),   # 激进抢分：食物权重最高
        (2.0, 4.0, 5.0, 4.0),    # 长期规划：跟随安全回路、保持大空间
    )

    def _algorithm_for(self) -> str:
        """只由寻路算法设置决定；策略通过评分权重影响决策，不再覆盖算法。"""
        index = max(0, min(len(AI_ALGORITHMS) - 1, int(self.config.ai_difficulty)))
        return AI_ALGORITHMS[index][0]

    def _risk_score(self, game: SnakeGame, cell: Cell) -> int:
        """落点周围被边界/障碍/危险区/蛇身堵住的方向数，越多越危险。"""
        blocked = 0
        for _, neighbor in self.finder.neighbors(cell):
            if (
                game._out_of_bounds(neighbor)
                or neighbor in game.obstacles
                or game._in_danger(neighbor)
                or neighbor in game.snake.occupied
            ):
                blocked += 1
        return blocked

    def _candidates(self, game: SnakeGame):
        """枚举所有安全落点；候选顺序固定（Direction 枚举），保证回放确定性。"""
        head = game.snake.head
        for direction in Direction:
            if direction is game.snake.direction.opposite:
                continue
            cell = direction.apply(head)
            growing = game.food is not None and cell == game.food.cell
            if not self.finder.passable(game, cell) and not (
                cell in game.snake.occupied and cell == game.snake.tail
                and not growing
            ):
                continue
            if not self.finder.tail_reachable(game, cell, growing):
                continue
            yield direction, cell, growing

    def _score_candidate(self, game: SnakeGame, cell: Cell, growing: bool,
                         target: Cell, path_direction: Optional[Direction],
                         weights: Tuple[float, float, float, float]) -> float:
        """候选落点的风险-收益评分，不同策略使用不同权重。"""
        food_w, space_w, risk_w, path_w = weights
        if growing:
            food_reward = 20.0
        else:
            distance = abs(cell[0] - target[0]) + abs(cell[1] - target[1])
            food_reward = max(0.0, 8.0 - distance)
        space = self._space_score(game, cell)
        risk = self._risk_score(game, cell)
        path_bonus = 4.0 if path_direction is not None and \
            cell == path_direction.apply(game.snake.head) else 0.0
        return (
            food_w * food_reward
            + space_w * space
            - risk_w * risk
            + path_w * path_bonus
        )

    def _search(self, game: SnakeGame, target: Cell,
                algorithm: str) -> Tuple[List[Cell], Set[Cell]]:
        if algorithm == "Hamilton":
            path, explored = self.finder.hamilton(game, game.snake.head, target)
            if path:
                return path, explored
            # 回路被障碍/蛇身阻断时回退 A*
            return self.finder.astar(game, game.snake.head, target)
        if algorithm == "AStar":
            return self.finder.astar(game, game.snake.head, target)
        return self.finder.bfs(game, game.snake.head, target)

    def _sync_path(self, game: SnakeGame) -> None:
        """把缓存路径的头对齐到当前蛇头（蛇已沿路径前进时推进索引）。"""
        head = game.snake.head
        if not self._path:
            return
        if self._path[0] == head:
            return
        try:
            idx = self._path.index(head)
        except ValueError:
            self._path = ()  # 蛇头脱离路径，触发重规划
            return
        self._path = self._path[idx:]

    def _path_still_valid(self, game: SnakeGame) -> bool:
        """缓存路径是否仍可用：至少还有一步，且下一格可走、可达尾。"""
        if len(self._path) < 2:
            return False
        first = self._path[1]  # path[0] 是蛇头当前位置
        growing = game.food is not None and first == game.food.cell
        if not self.finder.passable(game, first) and not (
            first in game.snake.occupied and first == game.snake.tail and not growing
        ):
            return False
        return self.finder.tail_reachable(game, first, growing)

    def _space_score(self, game: SnakeGame, cell: Cell) -> int:
        """一步后可达的自由格数量，供保守/激进策略调节安全边际。"""
        return sum(
            1 for _, neighbor in self.finder.neighbors(cell)
            if self.finder.passable(game, neighbor)
        )

    def decide(self, game: SnakeGame) -> Optional[Direction]:
        if game.state is not GameState.PLAYING:
            return None
        target = game.food.cell if game.food is not None else None
        if target is None:
            self.status = AiStatus(status="无目标", replans=self.status.replans)
            return None

        strategy = max(0, min(len(AI_STRATEGIES) - 1, int(self.config.ai_strategy)))
        algorithm = self._algorithm_for()

        # 先把缓存路径的头对齐到当前蛇头（蛇已沿路径前进）
        self._sync_path(game)

        # 只有目标变化、缓存失效或上次受阻时才重新搜索
        replan = (
            self._target != target
            or not self._path_still_valid(game)
            or self.status.status.startswith("受阻")
        )
        self._target = target

        if replan:
            path, explored = self._search(game, target, algorithm)
            self._path = tuple(path)
            self._path_explored = tuple(sorted(explored))
        else:
            path = list(self._path)
            explored = set(self._path_explored)

        # 缓存路径指向的下一格；safe_direction 会做最终安全校验
        direction = self.finder.safe_direction(game, path) if path else None

        # 算法只生成候选路径，四档策略用不同权重在安全候选之间取舍。
        # 这样均衡/激进不会再产生完全相同的决策，长期规划也不再覆盖算法设置。
        path_direction = direction
        weights = self.STRATEGY_WEIGHTS[strategy]
        best_score = float("-inf")
        best_direction: Optional[Direction] = direction
        for candidate, cell, growing in self._candidates(game):
            score = self._score_candidate(
                game, cell, growing, target, path_direction, weights
            )
            if score > best_score:
                best_score = score
                best_direction = candidate
        if best_direction is not None:
            direction = best_direction

        if direction is None:
            direction = self.finder.fallback(game)
            label = "受阻-绕行"
        elif path_direction is not None and direction is not path_direction:
            label = "策略绕行"
        else:
            label = "重新规划" if replan else "跟随路径"

        self.status = AiStatus(
            algorithm=algorithm,
            status=label,
            target=target,
            path_length=max(0, len(self._path) - 1),
            nodes_explored=len(explored),
            replans=self.status.replans + (1 if replan else 0),
            path=self._path,
            explored=tuple(sorted(explored)) if self.config.ai_show_search else (),
        )
        return direction


# ========== 数据层：设置与排行榜（JSON，路径相对脚本，不硬编码盘符） ==========

class JsonStore:
    """单文件 JSON 存储：读写失败时降级为空字典/无操作，不抛出到 UI 层。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Dict[str, object]:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: Dict[str, object]) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            return True
        except OSError as exc:
            LOG.warning("存档写入失败 %s: %s", self.path, exc, exc_info=True)
            return False


class SqliteStore:
    """SQLite 持久化：成绩、成就、统计共用同一个数据库文件。

    连接失败时降级为只读空库（conn=None），上层逻辑仍能正常游玩，
    不会把数据库异常抛到 UI 层。
    """

    SCHEMA = (
        """CREATE TABLE IF NOT EXISTS player_records (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               player_name TEXT NOT NULL DEFAULT 'PLAYER',
               score INTEGER NOT NULL,
               duration REAL NOT NULL,
               game_mode TEXT NOT NULL,
               created_at TEXT NOT NULL
           )""",
        "CREATE INDEX IF NOT EXISTS idx_records_mode_score "
        "ON player_records(game_mode, score DESC, id ASC)",
        """CREATE TABLE IF NOT EXISTS achievements (
               code TEXT PRIMARY KEY,
               name TEXT NOT NULL,
               description TEXT NOT NULL,
               unlocked_at TEXT
           )""",
        "CREATE TABLE IF NOT EXISTS stats (key TEXT PRIMARY KEY, value REAL NOT NULL)",
        """CREATE TABLE IF NOT EXISTS replays (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               seed INTEGER,
               score INTEGER NOT NULL,
               duration REAL NOT NULL,
               steps INTEGER NOT NULL,
               actions TEXT NOT NULL,
               mode TEXT NOT NULL,
               difficulty INTEGER NOT NULL,
               speed_bonus INTEGER NOT NULL,
               rule_version TEXT NOT NULL,
               player_name TEXT NOT NULL,
               control_mode TEXT NOT NULL,
               won INTEGER NOT NULL,
               created_at TEXT NOT NULL
           )""",
        "CREATE INDEX IF NOT EXISTS idx_replays_created ON replays(id DESC)",
    )

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn: Optional[sqlite3.Connection] = None
        self.error = ""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(path), timeout=3.0)
            with self.conn:
                for statement in self.SCHEMA:
                    self.conn.execute(statement)
                self._migrate()
        except (sqlite3.Error, OSError) as exc:
            self.error = str(exc)
            LOG.error("数据库无法打开: %s", exc, exc_info=True)
            self.conn = None

    def _migrate(self) -> None:
        """向旧库补列：新增字段均以默认值回填，不破坏既有成绩/录像。"""
        assert self.conn is not None
        migrations = (
            ("player_records", "control_mode", "TEXT NOT NULL DEFAULT 'player'"),
            ("replays", "truncated", "INTEGER NOT NULL DEFAULT 0"),
        )
        for table, column, ddl in migrations:
            cols = {
                str(row[1]) for row in self.conn.execute(f"PRAGMA table_info({table})")
            }
            if column not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def query(self, sql: str, params: Sequence[object] = ()) -> List[Tuple[object, ...]]:
        if self.conn is None:
            return []
        try:
            return self.conn.execute(sql, tuple(params)).fetchall()
        except sqlite3.Error as exc:
            LOG.warning("数据库查询失败: %s | SQL=%s", exc, sql, exc_info=True)
            return []

    def execute(self, sql: str, params: Sequence[object] = ()) -> bool:
        if self.conn is None:
            return False
        try:
            with self.conn:
                self.conn.execute(sql, tuple(params))
            return True
        except sqlite3.Error as exc:
            LOG.error("数据库写入失败: %s | SQL=%s", exc, sql, exc_info=True)
            return False

    def insert(self, sql: str, params: Sequence[object] = ()) -> int:
        """写入并返回自增主键；失败返回 0。"""
        if self.conn is None:
            return 0
        try:
            with self.conn:
                cursor = self.conn.execute(sql, tuple(params))
            return int(cursor.lastrowid or 0)
        except sqlite3.Error as exc:
            LOG.error("数据库插入失败: %s | SQL=%s", exc, sql, exc_info=True)
            return 0

    def integrity_ok(self) -> bool:
        """执行 SQLite 完整性检查；连接不可用时返回 False。"""
        if self.conn is None:
            return False
        try:
            rows = self.conn.execute("PRAGMA integrity_check").fetchall()
            return bool(rows) and str(rows[0][0]).lower() == "ok"
        except sqlite3.Error:
            return False

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None


@dataclass(frozen=True)
class AchievementDef:
    code: str
    name: str
    description: str


ACHIEVEMENTS: Tuple[AchievementDef, ...] = (
    AchievementDef("first_food", "初次品尝", "吃到第一块食物"),
    AchievementDef("score_100", "百分达人", "单局首次达到 100 分"),
    AchievementDef("length_50", "长蛇入阵", "蛇身长度达到 50 节"),
    AchievementDef("classic_500", "经典五百", "经典模式单局达到 500 分"),
    AchievementDef("combo_10", "十连不辍", "单局连续吃到 10 块食物"),
    AchievementDef("no_death", "无伤挑战", "限时模式零死亡完成挑战"),
)


class AchievementSystem:
    """成就判定与统计；规则层只提供可观察数据，不接触数据库。"""

    def __init__(self, store: SqliteStore) -> None:
        self.store = store
        self.unlocked: Dict[str, str] = {}
        self.newly_unlocked: List[AchievementDef] = []
        for code, unlocked_at in store.query(
            "SELECT code, unlocked_at FROM achievements "
            "WHERE unlocked_at IS NOT NULL"
        ):
            self.unlocked[str(code)] = str(unlocked_at)

    @staticmethod
    def definition(code: str) -> Optional[AchievementDef]:
        return next((item for item in ACHIEVEMENTS if item.code == code), None)

    def has(self, code: str) -> bool:
        return code in self.unlocked

    def unlock(self, code: str) -> Optional[AchievementDef]:
        """写入成就；已在库里则返回 None。"""
        if code in self.unlocked:
            return None
        definition = self.definition(code)
        if definition is None:
            return None
        unlocked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ok = self.store.execute(
            "INSERT OR REPLACE INTO achievements(code, name, description, unlocked_at) "
            "VALUES (?, ?, ?, ?)",
            (code, definition.name, definition.description, unlocked_at),
        )
        if not ok:
            return None
        self.unlocked[code] = unlocked_at
        self.newly_unlocked.append(definition)
        return definition

    def check(self, game: SnakeGame, at_end: bool = False) -> List[AchievementDef]:
        """一局中被反复调用；返回本次新解锁的成就列表。"""
        before = len(self.newly_unlocked)
        if game.food_eaten >= 1:
            self.unlock("first_food")
        if game.score >= 100:
            self.unlock("score_100")
        if len(game.snake.body) >= 50:
            self.unlock("length_50")
        if game.mode is GameMode.CLASSIC and game.score >= 500:
            self.unlock("classic_500")
        if getattr(game, "max_combo", 0) >= 10:
            self.unlock("combo_10")
        if (
            at_end and game.mode is GameMode.TIME_ATTACK
            and game.death_reason == "时间到" and game.shield_blocks == 0
        ):
            self.unlock("no_death")
        return self.newly_unlocked[before:]

    def record_end(self, game: SnakeGame) -> None:
        """累计统计：总局数、累计食物、最佳分数、最佳生存时间。"""
        self.store.execute(
            "INSERT INTO stats(key, value) VALUES ('games_played', 1) "
            "ON CONFLICT(key) DO UPDATE SET value = value + 1"
        )
        self.store.execute(
            "INSERT INTO stats(key, value) VALUES ('total_score', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = value + excluded.value",
            (float(game.score),),
        )
        self.store.execute(
            "INSERT INTO stats(key, value) VALUES ('total_foods', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = value + excluded.value",
            (int(game.food_eaten),),
        )
        for key, value in (
            ("best_score", float(game.score)),
            ("best_survival", float(game.elapsed)),
        ):
            self.store.execute(
                "INSERT INTO stats(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = MAX(value, excluded.value)",
                (key, value),
            )

    def summary(self) -> Dict[str, float]:
        rows = self.store.query("SELECT key, value FROM stats")
        data = {str(key): float(value) for key, value in rows}
        for key in ("games_played", "total_foods", "best_score", "best_survival"):
            data.setdefault(key, 0.0)
        if data["games_played"] > 0:
            # 平均得分由累计分数推导；stats 中单独维护 total_score
            data["avg_score"] = data.get("total_score", 0.0) / data["games_played"]
        else:
            data["avg_score"] = 0.0
        return data

    def clear_new(self) -> None:
        self.newly_unlocked.clear()


class Leaderboard:
    """每种模式保留前 5 名；SQLite 持久化，兼容旧 JSON 存储与数据迁移。"""

    MAX_RECORDS = 5

    def __init__(self, store) -> None:
        self.store = store
        self._sqlite = isinstance(store, SqliteStore) and store.conn is not None
        self.data: Dict[str, object] = {}
        if not self._sqlite and isinstance(store, JsonStore):
            self.data = store.load()

    @staticmethod
    def _key(mode: GameMode) -> str:
        return mode.name.lower()

    @staticmethod
    def _date(value: object) -> str:
        text = str(value or "")
        return text[:16]

    def records(self, mode: GameMode,
                control_mode: str = "player") -> List[Dict[str, object]]:
        """读取榜单；默认只返回玩家控制成绩，AI/演示成绩按 control_mode 隔离。"""
        key = self._key(mode)
        if self._sqlite:
            rows = self.store.query(
                "SELECT player_name, score, duration, created_at FROM player_records "
                "WHERE game_mode = ? AND control_mode = ? "
                "ORDER BY score DESC, duration ASC, id ASC LIMIT ?",
                (key, control_mode, self.MAX_RECORDS),
            )
            return [
                {
                    "player_name": str(row[0]),
                    "score": int(row[1]),
                    "duration": float(row[2]),
                    "date": self._date(row[3]),
                }
                for row in rows
            ]
        raw = self.data.get(key, [])
        if not isinstance(raw, list):
            return []
        items = [
            item for item in raw
            if isinstance(item, dict) and str(item.get("control_mode", "player")) == control_mode
        ]
        items.sort(key=lambda item: int(item.get("score", 0)), reverse=True)
        return items[:self.MAX_RECORDS]

    def best(self, mode: GameMode, control_mode: str = "player") -> int:
        if self._sqlite:
            rows = self.store.query(
                "SELECT MAX(score) FROM player_records "
                "WHERE game_mode = ? AND control_mode = ?",
                (self._key(mode), control_mode),
            )
            return int(rows[0][0] or 0) if rows else 0
        records = self.records(mode, control_mode)
        return int(records[0].get("score", 0)) if records else 0

    def submit(self, mode: GameMode, score: int, duration: float,
               player_name: str = "PLAYER",
               control_mode: str = "player") -> Tuple[bool, int]:
        """写入一条成绩；返回 (是否刷新最高纪录, 本次排名)。

        成绩按 control_mode 隔离：AI/演示成绩不会污染玩家排行榜。
        """
        key = self._key(mode)
        if control_mode not in ("player", "ai", "demo", "mixed"):
            control_mode = "player"
        previous_best = self.best(mode, control_mode)
        duration = round(float(duration), 1)
        if self._sqlite:
            self.store.execute(
                "INSERT INTO player_records(player_name, score, duration, game_mode, "
                "control_mode, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (player_name or "PLAYER", int(score), duration, key, control_mode,
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            rows = self.store.query(
                "SELECT id, score FROM player_records "
                "WHERE game_mode = ? AND control_mode = ? "
                "ORDER BY score DESC, duration ASC, id ASC",
                (key, control_mode),
            )
            for row in rows[self.MAX_RECORDS:]:
                self.store.execute("DELETE FROM player_records WHERE id = ?", (row[0],))
            rank = 0
            for index, row in enumerate(rows[:self.MAX_RECORDS]):
                if int(row[1]) == int(score):
                    rank = index + 1
                    break
            return score > previous_best, rank

        raw = self.data.get(key)
        items: List[Dict[str, object]] = []
        if isinstance(raw, list):
            items = [item for item in raw if isinstance(item, dict)]
        record: Dict[str, object] = {
            "score": score,
            "duration": duration,
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "player_name": player_name or "PLAYER",
            "control_mode": control_mode,
        }
        items.append(record)
        items.sort(key=lambda item: int(item.get("score", 0)), reverse=True)
        del items[self.MAX_RECORDS:]
        self.data[key] = items
        if isinstance(self.store, JsonStore):
            self.store.save(self.data)
        rank = 0
        for index, item in enumerate(items):
            if item is record:
                rank = index + 1
                break
        return score > previous_best, rank

    def migrate_from_json(self, path: Path) -> int:
        """首次启动时把旧 snake_data.json 的成绩导入 SQLite，不删除原文件。"""
        if not self._sqlite or not path.is_file():
            return 0
        if self.store.query("SELECT COUNT(*) FROM player_records")[0][0]:
            return 0
        try:
            with path.open("r", encoding="utf-8") as handle:
                legacy = json.load(handle)
        except (OSError, ValueError):
            return 0
        if not isinstance(legacy, dict):
            return 0
        migrated = 0
        for mode in GameMode:
            raw = legacy.get(self._key(mode), [])
            if not isinstance(raw, list):
                continue
            for item in raw[:self.MAX_RECORDS]:
                if not isinstance(item, dict):
                    continue
                ok = self.store.execute(
                    "INSERT INTO player_records(player_name, score, duration, "
                    "game_mode, created_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        "PLAYER", int(item.get("score", 0)),
                        round(float(item.get("duration", 0.0)), 1),
                        self._key(mode),
                        f"{self._date(item.get('date'))}:00",
                    ),
                )
                migrated += 1 if ok else 0
        return migrated


class SettingsStore:
    """设置持久化；通过 apply_to 把数值写回 Config。"""

    DEFAULTS: Dict[str, object] = {
        "master_volume": 0.80,
        "sfx_volume": 0.85,
        "show_glow": True,
        "show_grid": True,
        "key_scheme": 0,
        "difficulty": 1,
        "speed_bonus": 0,
        "resolution_index": 1,
        "show_particles": True,
        "reduce_motion": False,
        "show_hints": True,
        "skin": "neon",
        "player_name": "PLAYER",
        "control_mode": "player",
        "ai_difficulty": 0,
        "ai_strategy": 1,
        "ai_show_search": False,
        "auto_record": True,
        "replay_speed": 1,
    }

    def __init__(self, store: JsonStore) -> None:
        self.store = store
        self.data: Dict[str, object] = dict(self.DEFAULTS)
        loaded = store.load()
        changed = False
        # 逐字段做类型与范围校验：损坏的 JSON / 手工修改都不能把非法值带到 UI 索引里
        for key, default in self.DEFAULTS.items():
            if key not in loaded:
                continue
            value = loaded[key]
            if isinstance(default, bool):
                if isinstance(value, bool):
                    self.data[key] = value
                else:
                    changed = True
            elif isinstance(default, (int, float)) and not isinstance(default, bool):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.data[key] = (
                        float(value) if isinstance(default, float) else int(value)
                    )
                else:
                    changed = True
            elif isinstance(value, str):
                self.data[key] = value[:12] if key == "player_name" else value
            else:
                changed = True

        def fix_index(key: str, limit: int) -> None:
            nonlocal changed
            raw = int(self.data[key])
            fixed = max(0, min(limit - 1, raw))
            if fixed != raw:
                changed = True
            self.data[key] = fixed

        for key in ("master_volume", "sfx_volume"):
            raw_volume = float(self.data[key])
            fixed_volume = max(0.0, min(1.0, raw_volume))
            if fixed_volume != raw_volume:
                changed = True
            self.data[key] = fixed_volume
        fix_index("difficulty", len(DIFFICULTIES))
        fix_index("key_scheme", 3)
        fix_index("resolution_index", len(RESOLUTIONS))
        fix_index("ai_difficulty", len(AI_ALGORITHMS))
        fix_index("ai_strategy", len(AI_STRATEGIES))
        bonus_choices = [item[0] for item in SPEED_BONUSES]
        raw_bonus = int(self.data["speed_bonus"])
        fixed_bonus = self._closest(raw_bonus, bonus_choices, 0)
        if fixed_bonus != raw_bonus:
            changed = True
        self.data["speed_bonus"] = fixed_bonus
        if not any(skin.code == self.data["skin"] for skin in SKINS):
            self.data["skin"] = "neon"
            changed = True
        if str(self.data["control_mode"]) not in ("player", "ai", "demo"):
            self.data["control_mode"] = "player"
            changed = True
        if int(self.data["replay_speed"]) not in REPLAY_SPEEDS:
            self.data["replay_speed"] = 1
            changed = True
        # 修复后的配置写回文件，避免每次启动都重复告警
        if changed:
            store.save(self.data)

    @staticmethod
    def _closest(value: int, choices: List[int], fallback: int) -> int:
        return min(choices, key=lambda item: abs(item - value)) if choices else fallback

    def apply_to(self, config: Config) -> None:
        config.master_volume = float(self.data["master_volume"])
        config.sfx_volume = float(self.data["sfx_volume"])
        config.show_glow = bool(self.data["show_glow"])
        config.show_grid = bool(self.data["show_grid"])
        config.key_scheme = int(self.data["key_scheme"]) % 3
        config.difficulty = max(0, min(len(DIFFICULTIES) - 1, int(self.data["difficulty"])))
        config.speed_bonus = int(self.data["speed_bonus"])
        config.resolution_index = int(self.data["resolution_index"])
        config.show_particles = bool(self.data["show_particles"])
        config.reduce_motion = bool(self.data["reduce_motion"])
        config.show_hints = bool(self.data["show_hints"])
        config.skin = str(self.data["skin"])
        config.cell_size = config.cell_size_for_resolution
        config.control_mode = str(self.data["control_mode"])
        config.ai_difficulty = int(self.data["ai_difficulty"])
        config.ai_strategy = int(self.data["ai_strategy"])
        config.ai_show_search = bool(self.data["ai_show_search"])
        config.auto_record = bool(self.data["auto_record"])
        config.replay_speed = int(self.data["replay_speed"])

    def persist(self) -> None:
        self.store.save(self.data)


# ========== 录像层：输入录制 / SQLite 存档 / 确定性回放 ==========

@dataclass
class ReplayEntry:
    """一局录像：随机种子 + 规则版本 + 按逻辑步编号的动作序列。"""

    id: int = 0
    seed: Optional[int] = None
    score: int = 0
    duration: float = 0.0
    steps: int = 0
    actions: List[Dict[str, object]] = field(default_factory=list)
    mode: str = "classic"
    difficulty: int = 1
    speed_bonus: int = 0
    rule_version: str = RULE_VERSION
    player_name: str = "PLAYER"
    control_mode: str = "player"
    won: bool = False
    truncated: bool = False
    created_at: str = ""


class ReplayRecorder:
    """只记录「第几步 → 什么方向」，不记录画面，体积与帧率无关。"""

    MAX_ACTIONS = 20000

    def __init__(self) -> None:
        self.entry = ReplayEntry()
        self.active = False
        self.truncated = False
        self.used_modes: Set[str] = set()

    def reset(self) -> None:
        self.entry = ReplayEntry()
        self.active = False
        self.truncated = False
        self.used_modes = set()

    def start(self, game: SnakeGame, seed: int, config: Config,
              player_name: str, control_mode: str) -> None:
        mode = control_mode if control_mode in ("player", "ai", "demo") else "player"
        self.entry = ReplayEntry(
            seed=int(seed),
            mode=game.mode.name.lower(),
            difficulty=game.difficulty,
            speed_bonus=config.speed_bonus,
            player_name=player_name or "PLAYER",
            control_mode=mode,
            rule_version=RULE_VERSION,
            truncated=False,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.active = True
        self.truncated = False
        self.used_modes = {mode}

    def mark_control_mode(self, control_mode: str) -> None:
        """记录本局实际用过的控制方式；中途 F1/Tab 切换时调用。"""
        if not self.active:
            return
        mode = control_mode if control_mode in ("player", "ai", "demo") else "player"
        self.used_modes.add(mode)

    def record(self, frame: int, action: str) -> None:
        if not self.active:
            return
        if len(self.entry.actions) >= self.MAX_ACTIONS:
            # 超出上限：明确标记录像不完整，避免被当成有效录像保存。
            self.truncated = True
            return
        self.entry.actions.append({"frame": int(frame), "action": str(action)})

    def finish(self, game: SnakeGame) -> Optional[ReplayEntry]:
        if not self.active:
            return None
        entry = self.entry
        entry.score = game.score
        entry.duration = round(game.elapsed, 1)
        entry.steps = game.step_count
        entry.won = game.state is GameState.WON
        entry.truncated = self.truncated
        # 两种控制方式都用过时标记为 mixed，单独存储，避免污染纯玩家/纯 AI 榜
        if len(self.used_modes) > 1:
            entry.control_mode = "mixed"
        elif self.used_modes:
            entry.control_mode = next(iter(self.used_modes))
        self.active = False
        return entry


class ReplayStore:
    """录像持久化到 SQLite；连接不可用时全部操作安全降级。"""

    COLUMNS = (
        "seed, score, duration, steps, actions, mode, difficulty, "
        "speed_bonus, rule_version, player_name, control_mode, won, truncated, "
        "created_at"
    )

    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    @staticmethod
    def _row_to_entry(row: Tuple[object, ...]) -> ReplayEntry:
        return ReplayEntry(
            id=int(row[0]), seed=int(row[1]) if row[1] is not None else None,
            score=int(row[2]), duration=float(row[3]), steps=int(row[4]),
            actions=json.loads(str(row[5])) if str(row[5]).startswith("[") else [],
            mode=str(row[6]), difficulty=int(row[7]), speed_bonus=int(row[8]),
            rule_version=str(row[9]), player_name=str(row[10]),
            control_mode=str(row[11]), won=bool(row[12]),
            # 迁移后固定为 15 列；保留长度判断以兼容任何未迁移的极端情况。
            truncated=bool(row[13]) if len(row) >= 15 else False,
            created_at=str(row[14]) if len(row) >= 15 else str(row[13]),
        )

    def save(self, entry: ReplayEntry) -> int:
        return self.store.insert(
            "INSERT INTO replays (" + self.COLUMNS + ") VALUES (?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.seed, entry.score, entry.duration, entry.steps,
                json.dumps(entry.actions, ensure_ascii=False), entry.mode,
                entry.difficulty, entry.speed_bonus, entry.rule_version,
                entry.player_name, entry.control_mode, int(entry.won),
                int(entry.truncated), entry.created_at,
            ),
        )

    def all(self, limit: int = 12) -> List[ReplayEntry]:
        rows = self.store.query(
            "SELECT id, " + self.COLUMNS + " FROM replays ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [self._row_to_entry(row) for row in rows]

    def get(self, replay_id: int) -> Optional[ReplayEntry]:
        rows = self.store.query(
            "SELECT id, " + self.COLUMNS + " FROM replays WHERE id = ?",
            (replay_id,),
        )
        return self._row_to_entry(rows[0]) if rows else None

    def delete(self, replay_id: int) -> bool:
        return self.store.execute("DELETE FROM replays WHERE id = ?", (replay_id,))


class ReplayPlayer:
    """用相同 seed / 模式 / 难度 / 速度配置重建游戏，按记录的动作重放。"""

    def __init__(self, entry: ReplayEntry, config: Config) -> None:
        self.entry = entry
        # 规则版本不一致的录像禁止回放：随机生成/规则可能已改变，重放会错位。
        self.incompatible: bool = entry.rule_version != RULE_VERSION
        self.config = replace(
            config,
            difficulty=max(0, min(len(DIFFICULTIES) - 1, entry.difficulty)),
            speed_bonus=entry.speed_bonus,
        )
        modes = {mode.name.lower(): mode for mode in GameMode}
        self.mode = modes.get(entry.mode, GameMode.CLASSIC)
        self.game = SnakeGame(self.config, seed=entry.seed)
        self.game.start(self.mode, self.config.difficulty, seed=entry.seed)
        self.game.state = GameState.PLAYING   # 回放跳过倒计时
        self.actions = sorted(
            entry.actions, key=lambda item: int(item.get("frame", 0))
        )
        self.index = 0
        self.speed = config.replay_speed if config.replay_speed in REPLAY_SPEEDS else 1
        self.done = False
        self.paused = False
        self.verified = False

    def _finalize(self) -> None:
        """回放结束后与原局结果比对，让录像的可信度可验证。"""
        self.done = True
        self.verified = (
            self.game.score == self.entry.score
            and self.game.step_count == self.entry.steps
            and self.game.is_over()
        )

    def advance(self) -> Optional[StepResult]:
        if self.done or self.game.is_over():
            self._finalize()
            return None
        frame = self.game.step_count + 1
        while self.index < len(self.actions) \
                and int(self.actions[self.index].get("frame", 0)) < frame:
            self.index += 1
        while self.index < len(self.actions) \
                and int(self.actions[self.index].get("frame", 0)) == frame:
            name = str(self.actions[self.index].get("action", ""))
            if name in Direction.__members__:
                self.game.queue_turn(Direction[name])
            self.index += 1
        result = self.game.step()
        if self.game.is_over() or self.game.step_count >= self.entry.steps:
            self._finalize()
        return result

    @property
    def progress(self) -> float:
        total = max(1, self.entry.steps)
        return min(1.0, self.game.step_count / total)


# ========== 音频层 ==========
# 不引入外部音频文件：用同一个合成器生成全部音效，保证音色与调式一致。
# 所有音高取自 C 大调五声音阶，任意组合都和声协调。

AUDIO_RATE = 22050

NOTE = {
    "C4": 261.63, "D4": 293.66, "E4": 329.63, "G4": 392.00,
    "A4": 440.00, "C5": 523.25, "D5": 587.33, "E5": 659.25,
    "G5": 783.99,
}

SOUND_RECIPES = {
    "turn":       ((("A4", 0.00, 1.00),), 0.050, 0.10),
    "eat_a":      ((("C5", 0.00, 0.55), ("E5", 0.45, 0.55)), 0.160, 0.62),
    "eat_b":      ((("D5", 0.00, 0.55), ("G5", 0.45, 0.55)), 0.160, 0.62),
    "golden":     ((("E5", 0.00, 0.30), ("G5", 0.30, 0.30),
                    ("C5", 0.62, 0.45)), 0.300, 0.66),
    "powerup":    ((("G4", 0.00, 0.30), ("C5", 0.28, 0.30),
                    ("E5", 0.56, 0.44)), 0.260, 0.52),
    "shield":     ((("A4", 0.00, 0.50), ("D5", 0.40, 0.60)), 0.220, 0.46),
    "speed_up":   ((("A4", 0.00, 0.45), ("C5", 0.50, 0.55)), 0.160, 0.34),
    "game_over":  ((("E4", 0.00, 0.50), ("C4", 0.45, 0.60)), 0.380, 0.60),
    "win":        ((("C5", 0.00, 0.32), ("E5", 0.33, 0.32),
                    ("G5", 0.66, 0.40)), 0.520, 0.58),
    "restart":    ((("G4", 0.00, 0.50), ("C5", 0.45, 0.60)), 0.180, 0.36),
    "toggle":     ((("C5", 0.00, 1.00),), 0.060, 0.20),
    "click":      ((("D5", 0.00, 1.00),), 0.045, 0.16),
    "confirm":    ((("C5", 0.00, 0.45), ("G5", 0.40, 0.60)), 0.180, 0.40),
    "countdown":  ((("E4", 0.00, 1.00),), 0.080, 0.24),
    "go":         ((("G4", 0.00, 0.40), ("C5", 0.35, 0.65)), 0.200, 0.44),
    "time_up":    ((("A4", 0.00, 0.35), ("E4", 0.35, 0.35),
                    ("C4", 0.70, 0.40)), 0.360, 0.56),
}


def _gain(slider01: float) -> float:
    value = max(0.0, min(1.0, slider01))
    return value * value


def _envelope(t: float, duration: float, attack: float, release: float) -> float:
    if t < attack:
        return t / attack
    if t > duration - release:
        return max(0.0, (duration - t) / release)
    return 1.0 - 0.30 * (t / duration)


def _synth(notes, duration: float) -> bytes:
    """合成 16-bit 单声道 PCM：正弦基频 + 二次谐波。"""
    total = max(1, int(AUDIO_RATE * duration))
    samples = array.array("h", [0]) * total
    for name, start, length in notes:
        freq = NOTE[name]
        begin = int(total * start)
        end = min(total, int(total * (start + length)))
        seg = end - begin
        seg_seconds = seg / AUDIO_RATE
        attack = min(0.012, seg_seconds * 0.25)
        release = min(0.070, seg_seconds * 0.50)
        for i in range(seg):
            t = i / AUDIO_RATE
            env = _envelope(t, seg_seconds, attack, release)
            wave = math.sin(2 * math.pi * freq * t) + 0.22 * math.sin(4 * math.pi * freq * t)
            value = samples[begin + i] + int(26000 * env * wave / 1.22)
            samples[begin + i] = max(-32768, min(32767, value))
    return samples.tobytes()


class Sfx:
    """音效总线：统一音量、变体轮换、触发节流；无音频设备时静默降级。"""

    EAT_VARIANTS = ("eat_a", "eat_b")

    def __init__(self, config: Config) -> None:
        self._config = config
        self._muted = False
        self._last: Dict[str, float] = {}
        self._last_variant: Optional[str] = None
        self.sounds: Dict[str, object] = {}
        self.levels: Dict[str, float] = {}
        self.enabled = False
        self.refresh_volume()
        if pygame is None or pygame.mixer.get_init() is None:
            return
        for name, (notes, duration, gain) in SOUND_RECIPES.items():
            try:
                self.sounds[name] = pygame.mixer.Sound(buffer=_synth(notes, duration))
                self.levels[name] = gain
            except (pygame.error, ValueError):
                continue
        self.enabled = bool(self.sounds)

    def refresh_volume(self) -> None:
        self._bus_gain = self._config.master_volume * _gain(self._config.sfx_volume)

    @property
    def muted(self) -> bool:
        return self._muted

    def toggle_mute(self) -> bool:
        self._muted = not self._muted
        if not self._muted:
            self.play("toggle")
        return self._muted

    def play(self, name: str, cooldown: float = 0.0) -> None:
        if not self.enabled or self._muted:
            return
        now = time.monotonic()
        if now - self._last.get(name, -1e9) < cooldown:
            return
        sound = self.sounds.get(name)
        if sound is None:
            return
        self._last[name] = now
        sound.set_volume(self._bus_gain * self.levels[name])
        sound.play()

    def play_eat(self, cooldown: float) -> None:
        if not self.enabled or self._muted:
            return
        choices = [
            variant for variant in self.EAT_VARIANTS
            if variant in self.sounds and variant != self._last_variant
        ]
        if not choices:
            return
        name = random.choice(choices)
        self._last_variant = name
        self.play(name, cooldown)


# ========== 渲染层：字体与霓虹工具 ==========

@lru_cache(maxsize=64)
def load_font(size: int):
    """加载可显示中文的字体；按文件路径加载，绕开 SysFont 的注册表缺陷。

    加缓存：UI 每帧为按钮调用本函数，不缓存会每帧重复扫描字体目录。
    """
    for directory in _font_directories():
        for filename in FONT_FILENAMES:
            path = os.path.join(directory, filename)
            if not os.path.isfile(path):
                continue
            try:
                return pygame.font.Font(path, size)
            except (pygame.error, OSError, UnicodeError):
                continue
    return pygame.font.Font(None, size)


_GLOW_CACHE: Dict[Tuple[int, str, Tuple[int, int, int]], object] = {}


def _mix(a: Color, b: Color, t: float) -> Color:
    """两色线性插值；t 钳制在 0..1，用于蛇身渐变与发光过渡。"""
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _shade(color: Color, factor: float) -> Color:
    """按系数调亮/调暗，结果钳制在 0..255。"""
    return tuple(max(0, min(255, int(channel * factor))) for channel in color)


def glow_text(font, text: str, color, glow_color, strength: int = 4):
    """生成静态霓虹发光文字；带缓存，不在每帧重新合成。"""
    key = (id(font), text, tuple(glow_color))
    cached = _GLOW_CACHE.get(key)
    if cached is not None:
        return cached
    base = font.render(text, True, color)
    pad = strength * 2
    surface = pygame.Surface(
        (base.get_width() + pad * 2, base.get_height() + pad * 2), pygame.SRCALPHA
    )
    halo = font.render(text, True, glow_color)
    halo.set_alpha(96)
    for dx in (-strength, 0, strength):
        for dy in (-strength, 0, strength):
            if dx == 0 and dy == 0:
                continue
            surface.blit(halo, (pad + dx, pad + dy))
    surface.blit(base, (pad, pad))
    _GLOW_CACHE[key] = surface
    return surface


def draw_neon_button(surface, rect, label: str, font, color, selected: bool,
                     subtitle: str = "") -> None:
    """统一的霓虹按钮：选中项左侧亮条 + 更亮的边框，不靠闪烁吸引注意。"""
    x, y, width, height = rect
    base = (16, 21, 35)
    fill = _mix(base, color, 0.12) if selected else base
    if selected:
        # 外层淡描边做「辉光」轮廓，选中态不靠闪烁也能一眼识别
        pygame.draw.rect(surface, _shade(color, 0.35),
                         (x - 2, y - 2, width + 4, height + 4),
                         width=1, border_radius=12)
    pygame.draw.rect(surface, fill, rect, border_radius=10)
    pygame.draw.rect(
        surface, color if selected else COLOR_BOARD_EDGE,
        rect, width=2 if selected else 1, border_radius=10,
    )
    if selected:
        pygame.draw.rect(surface, color, (x, y + 8, 4, height - 16), border_radius=2)
        pygame.draw.circle(surface, color, (x + width - 16, y + height // 2), 3)
    text = font.render(label, True, color if selected else COLOR_TEXT)
    if subtitle:
        # 主标题与英文副标题分列上下，固定位置避免重叠
        surface.blit(text, (x + 18, y + 7))
        sub = load_font(12).render(subtitle, True, COLOR_TEXT_DIM)
        surface.blit(sub, (x + 18, y + height - 18))
    else:
        offset = 6 if selected else 0   # 给右侧指示点留出视觉平衡
        surface.blit(text, (x + (width - text.get_width()) // 2 - offset,
                            y + (height - text.get_height()) // 2))


@dataclass
class Particle:
    """一枚粒子；life <= 0 表示在对象池中空闲。"""

    x: float = 0.0
    y: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    life: float = 0.0
    ttl: float = 1.0
    color: Color = (255, 255, 255)
    size: int = 3


class ParticlePool:
    """固定容量对象池：粒子只复用，不在游戏循环中频繁创建/销毁对象。"""

    def __init__(self, capacity: int = 240) -> None:
        self.items: List[Particle] = [Particle() for _ in range(capacity)]
        self._cursor = 0

    def emit(self, x: float, y: float, color: Color, count: int = 16,
             speed: float = 90.0, ttl: float = 0.6) -> None:
        total = len(self.items)
        for offset in range(min(count, total)):
            particle = self.items[(self._cursor + offset) % total]
            angle = random.random() * math.tau
            magnitude = speed * (0.35 + random.random() * 0.9)
            particle.x, particle.y = x, y
            particle.vx = math.cos(angle) * magnitude
            particle.vy = math.sin(angle) * magnitude
            particle.life = particle.ttl = ttl * (0.7 + random.random() * 0.6)
            particle.color = color
            particle.size = random.choice((2, 3, 3, 4))
        self._cursor = (self._cursor + count) % total

    def update(self, dt: float) -> None:
        for particle in self.items:
            if particle.life <= 0.0:
                continue
            particle.x += particle.vx * dt
            particle.y += particle.vy * dt
            particle.vx *= 0.94
            particle.vy *= 0.94
            particle.life -= dt
            if particle.life <= 0.0:
                particle.life = 0.0

    def clear(self) -> None:
        for particle in self.items:
            particle.life = 0.0

    def draw(self, surface, cache: Dict[Color, object]) -> None:
        for particle in self.items:
            if particle.life <= 0.0:
                continue
            sprite = cache.get(particle.color)
            if sprite is None:
                sprite = _build_particle_sprite(particle.color)
                cache[particle.color] = sprite
            alpha = max(0, min(255, int(255 * particle.life / particle.ttl)))
            sprite.set_alpha(alpha)
            size = particle.size
            surface.blit(sprite, (int(particle.x) - size, int(particle.y) - size),
                         (0, 0, size * 2, size * 2))


def _build_particle_sprite(color: Color):
    """粒子贴图：预渲染一次软边光点，后续只改 alpha 与缩放。"""
    size = 12
    sprite = pygame.Surface((size, size), pygame.SRCALPHA)
    center = size // 2
    for radius in range(center, 0, -1):
        alpha = int(200 * (1.0 - radius / center) ** 1.4)
        pygame.draw.circle(sprite, (*color, alpha), (center, center), radius)
    return sprite


class Renderer:
    """游戏画面渲染：静态预渲染 + 动态元素 + 状态绑定的一次性反馈。"""

    POP_TIME = 0.28
    PULSE_TIME = 0.35
    SPEED_FLASH_TIME = 0.40
    FADE_TIME = 0.28
    SHAKE_TIME = 0.22

    TOAST_TIME = 2.6
    TUTORIAL_STEPS = 48      # 开局引导最多显示的逻辑步数（或吃到第一颗食物即止）
    THREAT_LOOKAHEAD = 3     # 沿当前方向向前探测的格数

    def __init__(self, config: Config, screen) -> None:
        self.config = config
        self.screen = screen
        self._real_screen = screen
        self.skin = next((item for item in SKINS if item.code == config.skin), SKINS[0])
        self.font_number = load_font(34)
        self.font_title = load_font(38)
        self.font_ui = load_font(19)
        self.font_label = load_font(14)
        self.font_tip = load_font(16)
        self.font_overlay = load_font(30)

        self._background = self._build_background()
        self._glow_food = self._build_glow(self.skin.food)
        self._glow_gold = self._build_glow(COLOR_GOLD)
        self._ambient = self._build_ambient()
        self._veil = pygame.Surface(config.screen_size, pygame.SRCALPHA)
        self._frame = pygame.Surface(config.screen_size)
        self._danger_overlay = self._build_danger_overlay()
        self._search_overlay = self._build_search_overlay()
        self._threat_overlay = self._build_threat_overlay()
        self._tutorial_panel = self._build_tutorial_panel()
        self._tutorial_cache: Dict[Tuple[int, GameMode], object] = {}
        self._particle_cache: Dict[Color, object] = {}
        self._ring_cache: Dict[Tuple[Color, int], object] = {}
        self._text = self._build_text()
        self._score_surface: Optional[object] = None
        self._score_value: Optional[int] = None

        self._muted = False
        self._pop = 0.0
        self._pulse = 0.0
        self._pulse_cell: Optional[Cell] = None
        self._flash = 0.0
        self._flash_color = COLOR_ACCENT
        self._fade = 0.0
        self._ending = False
        self._shake = 0.0
        self._phase = 0.0
        self._turn_pulse = 0.0
        self._particles = ParticlePool()
        self._prev_body: List[Cell] = []
        self._curr_body: List[Cell] = []
        self._step_t = 1.0
        self._step_interval = 0.125
        self._toast: Optional[str] = None
        self._toast_timer = 0.0

    # ---- 预渲染 ----

    def _build_background(self):
        cfg = self.config
        width, height = cfg.screen_size
        surface = pygame.Surface(cfg.screen_size)
        surface.fill(COLOR_WINDOW)
        # 垂直明度渐变：中部略亮、上下收暗，避免纯色平板
        for y in range(height):
            t = abs(y - height * 0.45) / max(1.0, height * 0.55)
            lift = max(0, int(10 * (1.0 - t)))
            pygame.draw.line(surface, (9 + lift, 11 + lift, 19 + lift // 2),
                             (0, y), (width, y))
        # 预渲染静态星点：动态光晕每帧移动，星点保持不动，形成层次
        rng = random.Random(2048)
        for _ in range(70):
            px = rng.randrange(width)
            py = rng.randrange(cfg.hud_height, cfg.footer_y)
            brightness = rng.randrange(24, 70)
            pygame.draw.circle(surface, (brightness, brightness + 10, brightness + 24),
                               (px, py), 1 if rng.random() < 0.85 else 2)
        # 顶栏 / 底栏：底色 + 分隔线 + 一段霓虹高光
        pygame.draw.rect(surface, COLOR_PANEL, (0, 0, width, cfg.hud_height))
        pygame.draw.line(surface, COLOR_BOARD_EDGE, (0, cfg.hud_height),
                         (width, cfg.hud_height))
        pygame.draw.line(surface, _shade(COLOR_ACCENT, 0.28),
                         (0, cfg.hud_height - 2), (width // 5, cfg.hud_height - 2), 1)
        pygame.draw.rect(surface, COLOR_PANEL,
                         (0, cfg.footer_y, width, cfg.footer_height))
        pygame.draw.line(surface, COLOR_BOARD_EDGE, (0, cfg.footer_y),
                         (width, cfg.footer_y))
        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        frame = (bx - 1, by - 1, bw + 2, bh + 2)
        # 棋盘外发光：三层递减 alpha 的描边，营造霓虹灯管质感
        for layer, alpha in ((4, 12), (3, 20), (2, 34)):
            halo = pygame.Surface((bw + layer * 2 + 2, bh + layer * 2 + 2),
                                  pygame.SRCALPHA)
            pygame.draw.rect(halo, (*COLOR_ACCENT, alpha),
                             (0, 0, halo.get_width(), halo.get_height()),
                             width=2, border_radius=8)
            surface.blit(halo, (bx - layer, by - layer))
        pygame.draw.rect(surface, self.skin.board, frame, border_radius=6)
        # 棋盘内暗角：越靠边越暗，把视线收拢到中央
        vignette = pygame.Surface((bw, bh), pygame.SRCALPHA)
        for y in range(0, bh, 2):
            edge = abs(y - bh / 2) / max(1.0, bh / 2)
            pygame.draw.line(vignette, (0, 0, 0, int(18 * edge)),
                             (0, y), (bw, y))
        surface.blit(vignette, (bx, by))
        pygame.draw.rect(surface, COLOR_BOARD_EDGE, frame, width=1, border_radius=6)
        if cfg.show_grid:
            for x in range(bx + cfg.cell_size, bx + bw, cfg.cell_size):
                pygame.draw.line(surface, self.skin.grid, (x, by), (x, by + bh))
            for y in range(by + cfg.cell_size, by + bh, cfg.cell_size):
                pygame.draw.line(surface, self.skin.grid, (bx, y), (bx + bw, y))
            # 网格交叉点微光，增强赛博棋盘质感又不干扰视线
            dot = _mix(self.skin.grid, COLOR_BOARD_EDGE, 0.55)
            for x in range(bx + cfg.cell_size, bx + bw, cfg.cell_size):
                for y in range(by + cfg.cell_size, by + bh, cfg.cell_size):
                    surface.set_at((x, y), dot)
        # 四角 L 形装饰角标
        accent = _shade(COLOR_ACCENT, 0.65)
        for cx, cy, sx, sy in (
            (bx - 5, by - 5, 1, 1), (bx + bw + 5, by - 5, -1, 1),
            (bx - 5, by + bh + 5, 1, -1), (bx + bw + 5, by + bh + 5, -1, -1),
        ):
            pygame.draw.line(surface, accent, (cx, cy), (cx + sx * 12, cy), 2)
            pygame.draw.line(surface, accent, (cx, cy), (cx, cy + sy * 12), 2)
        return surface

    def _build_ambient(self):
        """一张缓存的径向环境光；每帧只移动/改 alpha，不重建 Surface。"""
        size = 360
        glow = pygame.Surface((size, size), pygame.SRCALPHA)
        center = size // 2
        for radius in range(center, 0, -4):
            alpha = int(26 * (1.0 - radius / center) ** 1.3)
            pygame.draw.circle(
                glow, (*self.skin.body_alt, alpha), (center, center), radius
            )
        return glow

    def _build_danger_overlay(self):
        size = self.config.cell_size
        overlay = pygame.Surface((size - 2, size - 2), pygame.SRCALPHA)
        overlay.fill((*COLOR_DANGER, 30))
        # 斜向警示条纹：用形状编码危险，而非依赖闪烁
        stripe = (*COLOR_DANGER, 76)
        step = max(7, size // 3)
        for offset in range(-size, size, step):
            pygame.draw.line(overlay, stripe, (offset, 0), (offset + size, size), 2)
        return overlay

    def _build_search_overlay(self):
        size = self.config.cell_size
        overlay = pygame.Surface((size - 2, size - 2), pygame.SRCALPHA)
        overlay.fill((*COLOR_NEON_CYAN, 28))
        pygame.draw.rect(overlay, (*COLOR_NEON_CYAN, 90),
                         (0, 0, size - 2, size - 2), width=1)
        return overlay

    def _build_threat_overlay(self):
        """前方致命格的警示贴片：亮红描边 + 角标，与危险区斜纹区分。"""
        size = self.config.cell_size
        overlay = pygame.Surface((size - 2, size - 2), pygame.SRCALPHA)
        overlay.fill((*COLOR_LOSE, 34))
        pygame.draw.rect(overlay, (*COLOR_LOSE, 220),
                         (0, 0, size - 2, size - 2), width=2, border_radius=3)
        corner = max(4, size // 5)
        for cx, cy, sx, sy in (
            (1, 1, 1, 1), (size - 3, 1, -1, 1),
            (1, size - 3, 1, -1), (size - 3, size - 3, -1, -1),
        ):
            pygame.draw.line(overlay, (*COLOR_TEXT, 210),
                             (cx, cy), (cx + sx * corner, cy), 2)
            pygame.draw.line(overlay, (*COLOR_TEXT, 210),
                             (cx, cy), (cx, cy + sy * corner), 2)
        return overlay

    def _build_tutorial_panel(self):
        """开局引导条的半透明底板，随分辨率/格子尺寸缓存。"""
        width = min(self.config.board_size[0] - 24, 560)
        panel = pygame.Surface((max(120, width), 30), pygame.SRCALPHA)
        panel.fill((*COLOR_PANEL, 214))
        pygame.draw.rect(panel, (*COLOR_ACCENT, 120),
                         (0, 0, panel.get_width(), panel.get_height()),
                         width=1, border_radius=6)
        pygame.draw.rect(panel, (*COLOR_ACCENT, 170), (7, 12, 3, 6),
                         border_radius=1)
        return panel

    def _build_glow(self, color):
        size = self.config.cell_size * 3
        center = size // 2
        glow = pygame.Surface((size, size), pygame.SRCALPHA)
        for radius in range(center, 0, -2):
            alpha = int(24 * (1 - radius / center))
            pygame.draw.circle(glow, (*color, alpha), (center, center), radius)
        return glow

    def _build_text(self):
        return {
            "brand": glow_text(self.font_ui, "NEON SNAKE", COLOR_TEXT, COLOR_ACCENT, 2),
            "score": self.font_label.render("分数", True, COLOR_TEXT_DIM),
            "best": self.font_label.render("最高", True, COLOR_TEXT_DIM),
            "speed": self.font_label.render("速度", True, COLOR_TEXT_DIM),
            "time": self.font_label.render("剩余时间", True, COLOR_TEXT_DIM),
            # 底栏提示随键位方案变化，避免「仅 WASD / IJKL」下仍显示方向键
            "hints": {
                scheme: self.font_tip.render(
                    f"{hint}   ·   F1 切换 AI   ·   ESC 暂停   ·   M 静音",
                    True, COLOR_TEXT_DIM,
                )
                for scheme, hint in KEY_HINTS.items()
            },
            "sound_on": self.font_tip.render("音效 开 [M]", True, COLOR_ACCENT),
            "sound_off": self.font_tip.render("音效 关 [M]", True, COLOR_TEXT_DIM),
        }

    # ---- 反馈事件 ----

    def update(self, dt: float) -> None:
        self._pop = max(0.0, self._pop - dt / self.POP_TIME)
        self._pulse = max(0.0, self._pulse - dt / self.PULSE_TIME)
        self._flash = max(0.0, self._flash - dt / self.SPEED_FLASH_TIME)
        self._shake = max(0.0, self._shake - dt / self.SHAKE_TIME)
        self._turn_pulse = max(0.0, self._turn_pulse - dt / 0.22)
        self._phase += dt
        self._toast_timer = max(0.0, self._toast_timer - dt)
        if self._toast_timer <= 0.0:
            self._toast = None
        if self.config.reduce_motion:
            self._step_t = 1.0
        else:
            self._step_t = min(1.0, self._step_t + dt / self._step_interval)
        self._particles.update(dt)
        if self._ending and self._fade < 1.0:
            self._fade = min(1.0, self._fade + dt / self.FADE_TIME)

    def on_eat(self, cell: Cell, golden: bool) -> None:
        self._pop = 1.0
        self._pulse = 1.0
        self._pulse_cell = cell
        self._flash = 0.6
        self._flash_color = COLOR_GOLD if golden else COLOR_ACCENT
        cx, cy = self._cell_center(cell)
        if self.config.show_particles and not self.config.reduce_motion:
            self._particles.emit(
                cx, cy, COLOR_GOLD if golden else self.skin.food,
                count=22 if golden else 16, speed=110 if golden else 80,
                ttl=0.75 if golden else 0.55,
            )
        if not self.config.reduce_motion:
            self._shake = max(self._shake, 0.45)

    def on_powerup(self, cell: Cell, color) -> None:
        self._pulse = 1.0
        self._pulse_cell = cell
        self._flash = 1.0
        self._flash_color = color
        cx, cy = self._cell_center(cell)
        if self.config.show_particles and not self.config.reduce_motion:
            self._particles.emit(cx, cy, color, count=20, speed=100, ttl=0.7)

    def on_shield(self) -> None:
        self._flash = 1.0
        self._flash_color = COLOR_ICE
        if not self.config.reduce_motion:
            self._shake = 1.0

    def on_speed_up(self) -> None:
        self._flash = 1.0
        self._flash_color = COLOR_GOLD

    def on_turn(self) -> None:
        """蛇头转向时的一次性反馈：轻微高亮，不依赖闪烁。"""
        self._turn_pulse = 1.0

    def on_step(self, previous: Sequence[Cell], current: Sequence[Cell],
                interval: float) -> None:
        """记录前后两帧蛇身，供插值绘制使用；只在逻辑步推进时调用。"""
        self._prev_body = list(previous)
        self._curr_body = list(current)
        self._step_interval = max(0.04, interval)
        self._step_t = 0.0

    def on_end(self, cell: Optional[Cell] = None) -> None:
        self._ending = True
        self._fade = 0.0
        if cell is not None and self.config.show_particles \
                and not self.config.reduce_motion:
            cx, cy = self._cell_center(cell)
            self._particles.emit(cx, cy, COLOR_LOSE, count=34, speed=150, ttl=0.9)
        if not self.config.reduce_motion:
            self._shake = 1.0

    def on_notice(self, text: str) -> None:
        """普通状态提示：只显示横幅，不触发成就闪光与粒子。"""
        self._toast = text
        self._toast_timer = self.TOAST_TIME

    def on_achievement(self, name: str) -> None:
        self._toast = f"★ 成就解锁：{name}"
        self._toast_timer = self.TOAST_TIME
        self._flash = 0.8
        self._flash_color = COLOR_GOLD
        cx, cy = self._cell_center(
            (self.config.grid_width // 2, self.config.grid_height // 2)
        )
        if self.config.show_particles and not self.config.reduce_motion:
            self._particles.emit(cx, cy, COLOR_GOLD, count=26, speed=130, ttl=0.8)

    def on_restart(self) -> None:
        self._ending = False
        self._fade = 0.0
        self._pop = 0.0
        self._pulse = 0.0
        self._flash = 0.0
        self._shake = 0.0
        self._turn_pulse = 0.0
        self._step_t = 1.0
        self._prev_body = []
        self._curr_body = []
        self._toast = None
        self._toast_timer = 0.0
        self._particles.clear()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    def refresh_settings(self) -> None:
        """设置变化后重建依赖配置项的预渲染资源。"""
        self.skin = next((item for item in SKINS if item.code == self.config.skin), SKINS[0])
        self._background = self._build_background()
        self._glow_food = self._build_glow(self.skin.food)
        self._glow_gold = self._build_glow(COLOR_GOLD)
        self._ambient = self._build_ambient()
        self._danger_overlay = self._build_danger_overlay()
        self._search_overlay = self._build_search_overlay()
        self._threat_overlay = self._build_threat_overlay()
        self._tutorial_panel = self._build_tutorial_panel()
        self._tutorial_cache.clear()

    def set_screen(self, screen) -> None:
        """分辨率切换后替换显示面，并重建所有与尺寸相关的缓存。"""
        self._real_screen = screen
        self.screen = screen
        self._veil = pygame.Surface(self.config.screen_size, pygame.SRCALPHA)
        self._frame = pygame.Surface(self.config.screen_size)
        self._ring_cache.clear()
        self.refresh_settings()

    # ---- 游戏内元素 ----

    def _cell_center(self, cell: Cell) -> Tuple[int, int]:
        ox, oy = self.config.board_origin
        size = self.config.cell_size
        return ox + cell[0] * size + size // 2, oy + cell[1] * size + size // 2

    def _draw_obstacles(self, game: SnakeGame) -> None:
        ox, oy = self.config.board_origin
        size = self.config.cell_size
        inset = 2
        for x, y in game.obstacles:
            left = ox + x * size + inset
            top = oy + y * size + inset
            side = size - inset * 2 - 1
            rect = (left, top, side, side)
            pygame.draw.rect(self.screen, COLOR_OBSTACLE, rect, border_radius=4)
            # 顶部受光面 + 斜切高光，让墙块像有体积的晶体而非纯色方块
            pygame.draw.rect(self.screen, _shade(COLOR_OBSTACLE, 1.35),
                             (left + 2, top + 2, side - 4, max(3, side // 4)),
                             border_radius=3)
            pygame.draw.line(self.screen, _shade(COLOR_OBSTACLE_EDGE, 1.15),
                             (left + 3, top + side - 5),
                             (left + side - 4, top + 3), 2)
            pygame.draw.rect(self.screen, COLOR_OBSTACLE_EDGE, rect, width=1,
                             border_radius=4)

    def _draw_danger(self, game: SnakeGame) -> None:
        """生存模式：外圈危险区用半透明红格标识，形状编码危险而非闪烁。"""
        margin = game.danger_margin
        if margin <= 0:
            return
        ox, oy = self.config.board_origin
        size = self.config.cell_size
        overlay = self._danger_overlay
        for x in range(game.config.grid_width):
            for y in range(game.config.grid_height):
                if x < margin or y < margin or \
                        x >= game.config.grid_width - margin or \
                        y >= game.config.grid_height - margin:
                    self.screen.blit(overlay, (ox + x * size + 1, oy + y * size + 1))
        edge = (
            ox + margin * size, oy + margin * size,
            self.config.board_size[0] - margin * size * 2,
            self.config.board_size[1] - margin * size * 2,
        )
        pygame.draw.rect(self.screen, COLOR_DANGER, edge, width=2, border_radius=3)
        inner = (edge[0] + 3, edge[1] + 3, edge[2] - 6, edge[3] - 6)
        if inner[2] > 0 and inner[3] > 0:
            pygame.draw.rect(self.screen, _shade(COLOR_DANGER, 0.6), inner,
                             width=1, border_radius=3)

    # ---- 危险预警与开局引导（纯渲染层，不读写规则状态） ----

    def _pulse_level(self, fast: float = 8.0) -> float:
        """预警脉冲强度 0.72~1.0；减少动态效果时恒定，不闪烁。"""
        if self.config.reduce_motion:
            return 1.0
        return 0.72 + 0.28 * (0.5 + 0.5 * math.sin(self._phase * fast))

    def _threat_cell(self, game: SnakeGame) -> Optional[Tuple[Cell, int]]:
        """沿当前方向找最近的致命格及其距离（只读探测）。

        用 snake.occupied 做保守估计：尾格本步可能释放，宁可提前一格预警，
        也不能调用规则层方法或改变任何状态——本方法只服务渲染。
        """
        direction = game.snake.direction
        head = game.snake.head
        for dist in range(1, self.THREAT_LOOKAHEAD + 1):
            cell = (head[0] + direction.dx * dist,
                    head[1] + direction.dy * dist)
            if (game._out_of_bounds(cell) or cell in game.obstacles
                    or game._in_danger(cell) or cell in game.snake.occupied):
                return cell, dist
        return None

    def _draw_threat(self, game: SnakeGame) -> None:
        """前方 1–2 步内即将撞上的格子/边界高亮，让死亡不再突然。"""
        if not self.config.show_hints or game.state is not GameState.PLAYING:
            return
        found = self._threat_cell(game)
        if found is None or found[1] > 2:
            return
        cell, dist = found
        cfg = self.config
        ox, oy = cfg.board_origin
        size = cfg.cell_size
        level = (self._pulse_level(9.0) if dist == 1
                 else self._pulse_level(6.0) * 0.72)
        if game._out_of_bounds(cell):
            # 越界格没有可贴的棋盘格，改为在对应边缘画一段警示条
            bw, bh = cfg.board_size
            cx = max(0, min(cfg.grid_width - 1, cell[0]))
            cy = max(0, min(cfg.grid_height - 1, cell[1]))
            if cell[0] < 0 or cell[0] >= cfg.grid_width:
                rect = (ox + 2 if cell[0] < 0 else ox + bw - 5,
                        oy + cy * size + 3, 3, size - 6)
            else:
                rect = (ox + cx * size + 3,
                        oy + 2 if cell[1] < 0 else oy + bh - 5,
                        size - 6, 3)
            pygame.draw.rect(self.screen, _shade(COLOR_LOSE, level), rect,
                             border_radius=2)
        else:
            self._threat_overlay.set_alpha(int(255 * level))
            self.screen.blit(self._threat_overlay,
                             (ox + cell[0] * size + 1, oy + cell[1] * size + 1))

    def _draw_shrink_warning(self, game: SnakeGame) -> None:
        """生存模式：预告下一次收缩后危险区将推进到的内边界（金色虚线）。"""
        if (not self.config.show_hints or game.mode is not GameMode.SURVIVAL
                or game.state not in (GameState.PLAYING, GameState.READY)):
            return
        cfg = self.config
        max_margin = min(cfg.grid_width, cfg.grid_height) // 2 - 3
        next_margin = game.danger_margin + 1
        if next_margin > max_margin:
            return
        ox, oy = cfg.board_origin
        bw, bh = cfg.board_size
        size = cfg.cell_size
        x, y = ox + next_margin * size, oy + next_margin * size
        w, h = bw - next_margin * size * 2, bh - next_margin * size * 2
        if w <= 0 or h <= 0:
            return
        every = max(1, cfg.survival_shrink_every)
        imminent = game.food_eaten % every == every - 1
        level = self._pulse_level(5.0)
        color = (_shade(COLOR_GOLD, 0.55 + 0.45 * level) if imminent
                 else _mix(COLOR_GOLD, COLOR_PANEL_LIGHT, 0.6))
        dash, gap = max(4, size // 3), max(3, size // 4)
        for a, b, horizontal in ((x, y, True), (x, y + h, True),
                                 (x, y, False), (x + w, y, False)):
            length = w if horizontal else h
            pos = 0
            while pos < length:
                end = min(length, pos + dash)
                if horizontal:
                    pygame.draw.line(self.screen, color,
                                     (a + pos, b), (a + end, b), 2)
                else:
                    pygame.draw.line(self.screen, color,
                                     (a, b + pos), (a, b + end), 2)
                pos += dash + gap
        if imminent:
            label = load_font(12).render("即将收缩", True, color)
            self.screen.blit(label, (x + (w - label.get_width()) // 2, y - 16))

    def _tutorial_text(self, scheme: int, mode: GameMode):
        key = (scheme, mode)
        cached = self._tutorial_cache.get(key)
        if cached is None:
            text = f"{KEY_HINTS.get(scheme, KEY_HINTS[0])}   ·   " \
                   f"{MODE_HINTS.get(mode, '')}"
            cached = load_font(14).render(text, True, COLOR_TEXT)
            self._tutorial_cache[key] = cached
        return cached

    def _draw_tutorial(self, game: SnakeGame) -> None:
        """开局引导：按当前键位方案与玩法给一句话，吃到食物或若干步后自动消失。"""
        cfg = self.config
        if (not cfg.show_hints or game.state is not GameState.PLAYING
                or cfg.control_mode != "player" or game.score > 0
                or game.step_count > self.TUTORIAL_STEPS):
            return
        panel = self._tutorial_panel
        text = self._tutorial_text(cfg.key_scheme, game.mode)
        if text.get_width() + 20 > panel.get_width():
            # 紧凑分辨率下把文案缩到面板内，保证不溢出棋盘
            scale = (panel.get_width() - 20) / text.get_width()
            text = pygame.transform.smoothscale(
                text, (max(1, int(text.get_width() * scale)),
                       max(1, int(text.get_height() * scale))))
        bx, by = cfg.board_origin
        bw, bh = cfg.board_size
        x = bx + (bw - panel.get_width()) // 2
        y = by + bh - panel.get_height() - 10
        self.screen.blit(panel, (x, y))
        self.screen.blit(
            text,
            (x + (panel.get_width() - text.get_width()) // 2,
             y + (panel.get_height() - text.get_height()) // 2),
        )

    def _draw_food(self, game: SnakeGame) -> None:
        food = game.food
        if food is None:
            return
        cx, cy = self._cell_center(food.cell)
        golden = food.kind is FoodKind.GOLDEN
        glow = self._glow_gold if golden else self._glow_food
        half = glow.get_width() // 2
        if self.config.show_glow:
            # 黄金食物临近过期时收缩 + 呼吸，用形状提示剩余时间
            scale = 1.0
            if golden:
                remain = max(0.0, min(1.0, (food.ttl or 1.0) / 2.0))
                scale = (0.65 + 0.35 * remain) * (0.94 + 0.06 * math.sin(self._phase * 6))
            if scale < 0.999:
                glow = pygame.transform.smoothscale(
                    glow, (max(1, int(glow.get_width() * scale)),
                           max(1, int(glow.get_height() * scale)))
                )
                half = glow.get_width() // 2
            self.screen.blit(glow, (cx - half, cy - half))
        radius = max(3, self.config.cell_size // 2 - 4)
        color = COLOR_GOLD if golden else self.skin.food
        highlight = COLOR_GOLD_HILIGHT if golden else self.skin.food_hi
        # 底部柔光环，把拾取物从棋盘上「托」起来
        pygame.draw.circle(self.screen, _shade(color, 0.5), (cx, cy),
                           radius + 3, width=1)
        if golden:
            # 四角星：缓慢旋转的金光，与普通果实形成明显区分
            spin = self._phase * 1.5
            points = []
            for i in range(8):
                angle = spin + i * math.pi / 4
                r = radius + 4 if i % 2 == 0 else radius * 0.34
                points.append((int(cx + math.cos(angle) * r),
                               int(cy + math.sin(angle) * r)))
            pygame.draw.polygon(self.screen, color, points)
            pygame.draw.polygon(self.screen, COLOR_GOLD_HILIGHT, points, width=1)
            core = max(2, radius // 2)
            pygame.draw.circle(self.screen, highlight, (cx, cy), core)
            pygame.draw.circle(self.screen, (255, 255, 240),
                               (cx - 1, cy - 1), max(1, core // 3))
        else:
            # 能量果实：同心圆做径向渐变，中心亮、边缘沉
            for r in range(radius, 0, -1):
                pygame.draw.circle(self.screen,
                                   _mix(highlight, color, r / radius), (cx, cy), r)
            pygame.draw.circle(self.screen, _shade(color, 0.7), (cx, cy),
                               radius, width=1)
            pygame.draw.circle(self.screen, (255, 255, 255),
                               (cx - radius // 3, cy - radius // 3),
                               max(1, radius // 4))
            # 叶片：一点生物感，避免所有拾取物都是「圆球」
            leaf = _mix(self.skin.head, COLOR_ACCENT, 0.35)
            pygame.draw.ellipse(
                self.screen, leaf,
                (cx + radius // 4, cy - radius - 1,
                 max(3, radius // 2), max(2, radius // 3)),
            )

    def _draw_powerup(self, game: SnakeGame) -> None:
        power = game.powerup
        if power is None:
            return
        cx, cy = self._cell_center(power.cell)
        size = self.config.cell_size
        color = _powerup_color(power.kind)
        # 深色圆角底座 + 同色描边，让道具一眼区别于食物
        plate = (cx - size // 2 + 2, cy - size // 2 + 2, size - 4, size - 4)
        pygame.draw.rect(self.screen, _shade(color, 0.24), plate, border_radius=7)
        fade = max(0.35, min(1.0, (power.ttl or 1.0) / 3.0))
        pygame.draw.rect(self.screen, _shade(color, 0.55 + 0.45 * fade),
                         plate, width=1, border_radius=7)
        if self.config.show_glow:
            pulse = 0.5 + 0.5 * math.sin(self._phase * 4.0)
            pygame.draw.circle(self.screen,
                               _mix(color, COLOR_TEXT, 0.18 + 0.22 * pulse),
                               (cx, cy), max(2, size // 2 - 3), width=1)
        arm = max(4, size // 3)
        if power.kind is PowerUpKind.SLOW:
            # 雪花：六向主枝 + 分枝
            for i in range(6):
                angle = i * math.pi / 3
                ex = int(cx + math.cos(angle) * arm)
                ey = int(cy + math.sin(angle) * arm)
                pygame.draw.line(self.screen, color, (cx, cy), (ex, ey), 2)
                bx = int(cx + math.cos(angle) * arm * 0.62)
                by = int(cy + math.sin(angle) * arm * 0.62)
                for side in (-1, 1):
                    a2 = angle + side * 0.75
                    pygame.draw.line(
                        self.screen, color, (bx, by),
                        (int(bx + math.cos(a2) * arm * 0.3),
                         int(by + math.sin(a2) * arm * 0.3)), 1,
                    )
            pygame.draw.circle(self.screen, (235, 248, 255), (cx, cy), 2)
        elif power.kind is PowerUpKind.SPEED:
            points = [(cx + 2, cy - size // 2 + 3), (cx - arm, cy + 1),
                      (cx - 1, cy + 1), (cx - 2, cy + size // 2 - 3),
                      (cx + arm, cy - 1), (cx + 1, cy - 1)]
            pygame.draw.polygon(self.screen, color, points)
            pygame.draw.polygon(self.screen, (240, 228, 255), points, width=1)
        else:
            # 护盾：盾牌轮廓 + 中央竖脊
            pts = [(cx, cy - arm), (cx + arm, cy - arm // 2),
                   (cx + arm, cy + arm // 4), (cx, cy + arm),
                   (cx - arm, cy + arm // 4), (cx - arm, cy - arm // 2)]
            pygame.draw.polygon(self.screen, _shade(color, 0.42), pts)
            pygame.draw.polygon(self.screen, color, pts, width=2)
            pygame.draw.line(self.screen, (235, 255, 248),
                             (cx, cy - arm // 2), (cx, cy + arm // 2), 1)

    def _draw_pulse(self) -> None:
        """拾取扩散环：按半径桶缓存 Surface，不再每帧新建临时表面。"""
        if self._pulse <= 0.0 or self._pulse_cell is None:
            return
        cx, cy = self._cell_center(self._pulse_cell)
        cell = self.config.cell_size
        progress = 1.0 - self._pulse
        radius = int(cell // 2 + progress * cell * 1.1) // 2 * 2
        color = tuple(self._flash_color)
        key = (color, radius)
        ring = self._ring_cache.get(key)
        if ring is None:
            ring = pygame.Surface((radius * 2 + 2, radius * 2 + 2), pygame.SRCALPHA)
            pygame.draw.circle(ring, (*color, 150), (radius + 1, radius + 1),
                               radius, width=2)
            self._ring_cache[key] = ring
        ring.set_alpha(int(150 * self._pulse))
        self.screen.blit(ring, (cx - radius - 1, cy - radius - 1))

    def _draw_snake(self, game: SnakeGame) -> None:
        """蛇身平滑插值 + 渐变鳞节 + 连接段；头部带眼白/瞳孔与朝向高光。"""
        cfg = self.config
        cell, (ox, oy) = cfg.cell_size, cfg.board_origin
        skin = self.skin
        interpolate = (
            not cfg.reduce_motion and bool(self._curr_body)
            and len(self._prev_body) == len(self._curr_body)
        )
        t = min(1.0, max(0.0, self._step_t))
        eased = 1.0 - (1.0 - t) ** 2
        positions: List[Tuple[float, float]] = []
        if interpolate:
            for index, current in enumerate(self._curr_body):
                previous = self._prev_body[index]
                positions.append((
                    previous[0] + (current[0] - previous[0]) * eased,
                    previous[1] + (current[1] - previous[1]) * eased,
                ))
        else:
            positions = [(float(x), float(y)) for x, y in game.snake.body]
        count = len(positions)
        if count == 0:
            return

        def body_color(index: int) -> Color:
            if index == 0:
                return skin.head
            return _mix(skin.body, skin.body_alt, index / max(1, count - 1))

        # 连接段先画在鳞节下层，填补圆角之间的缝隙，让蛇身看起来连续
        for index in range(count - 1):
            ax, ay = positions[index]
            bx, by = positions[index + 1]
            if abs(ax - bx) + abs(ay - by) > 1.6:
                continue
            cx = ox + (ax + bx) / 2 * cell + cell / 2
            cy = oy + (ay + by) / 2 * cell + cell / 2
            w = abs(ax - bx) * cell + cell * 0.56
            h = abs(ay - by) * cell + cell * 0.56
            pygame.draw.rect(
                self.screen, _mix(body_color(index), body_color(index + 1), 0.5),
                (cx - w / 2, cy - h / 2, w, h),
                border_radius=max(2, int(cell * 0.22)),
            )

        for index, (gx, gy) in enumerate(positions):
            color = body_color(index)
            wobble = 0.0
            if interpolate and t < 1.0:
                wobble = math.sin(self._phase * 7.0 - index * 0.55) * 0.8 * (1.0 - t)
            shrink = 0.82 if index == count - 1 and count > 2 else 1.0
            head_boost = 1 if index == 0 else 0   # 蛇头略大，方向感更清晰
            size = (cell - 2 + head_boost + wobble) * shrink
            left = ox + gx * cell + (cell - size) / 2
            top = oy + gy * cell + (cell - size) / 2
            radius = max(3, int(cell * 0.26))
            pygame.draw.rect(self.screen, color, (left, top, size, size),
                             border_radius=radius)
            # 上缘高光 + 暗描边，做出「鳞节」的体积感
            inner = max(2, int(cell * 0.14))
            pygame.draw.rect(
                self.screen, _shade(color, 1.35),
                (left + inner, top + inner, max(1, size - inner * 2),
                 max(2, size * 0.24)), border_radius=max(1, radius // 2),
            )
            pygame.draw.rect(self.screen, _shade(color, 0.6),
                             (left, top, size, size), width=1, border_radius=radius)
            if index == 0 and self._turn_pulse > 0.0:
                # 转向瞬间描一圈亮边；用描边而非闪烁面板，避免刺眼
                inset = 2 - int(2 * self._turn_pulse)
                pygame.draw.rect(
                    self.screen, skin.head,
                    (left + inset, top + inset, size - inset * 2,
                     size - inset * 2), width=1, border_radius=radius,
                )

        # 头部：沿朝向的前缘高光 + 眼白/瞳孔，方向感更明确
        hx, hy = positions[0]
        direction = game.snake.direction
        cx = int(ox + hx * cell + cell / 2)
        cy = int(oy + hy * cell + cell / 2)
        px, py = -direction.dy, direction.dx
        eye_shift = max(3, cell // 6)
        spacing = max(3, cell // 5)
        nose = cell // 2 - 3
        pygame.draw.line(
            self.screen, _shade(skin.head, 1.12),
            (cx + direction.dx * nose - px * 3, cy + direction.dy * nose - py * 3),
            (cx + direction.dx * nose + px * 3, cy + direction.dy * nose + py * 3), 2,
        )
        for side in (-1, 1):
            ex = int(cx + direction.dx * eye_shift + px * side * spacing)
            ey = int(cy + direction.dy * eye_shift + py * side * spacing)
            pygame.draw.circle(self.screen, (245, 255, 252), (ex, ey),
                               max(2, cell // 10))
            pygame.draw.circle(self.screen, COLOR_EYE,
                               (ex + direction.dx, ey + direction.dy),
                               max(1, cell // 18))

    def _draw_hud(self, game: SnakeGame) -> None:
        """顶栏：按屏幕宽度比例分配各区块，紧凑分辨率下也不会互相压盖。"""
        cfg = self.config
        width, pad = cfg.screen_width, cfg.padding
        brand_w = 152
        self.screen.blit(self._text["brand"], (pad - 4, 8))
        info = MODE_INFO[game.mode]
        mode_text = self.font_label.render(info.label, True, info.color)
        self.screen.blit(mode_text, (pad + 2, 42))
        divider = pad + brand_w
        pygame.draw.line(self.screen, COLOR_BOARD_EDGE, (divider, 12),
                         (divider, cfg.hud_height - 12))

        usable = max(240, width - pad * 2 - brand_w)
        x = divider + 16
        x_best = x + int(usable * 0.22)
        x_speed = x_best + int(usable * 0.20)
        score_y = 34
        # 分数区淡色胶囊，强调本局核心数值
        pygame.draw.rect(self.screen, (20, 28, 44),
                         (x - 8, score_y - 2, x_best - x - 10,
                          cfg.hud_height - score_y - 4), border_radius=8)
        self.screen.blit(self._text["score"], (x, 8))
        if self._score_value != game.score:
            self._score_value = game.score
            self._score_surface = self.font_number.render(
                str(game.score), True, COLOR_ACCENT
            )
        score_surf = self._score_surface
        if self._pop > 0.0:
            scale = 1.0 + 0.25 * self._pop * self._pop
            grown = pygame.transform.smoothscale(
                score_surf, (int(score_surf.get_width() * scale),
                             int(score_surf.get_height() * scale))
            )
            self.screen.blit(grown, (x, score_y + score_surf.get_height()
                                     - grown.get_height()))
        else:
            self.screen.blit(score_surf, (x, score_y))

        self.screen.blit(self._text["best"], (x_best, 8))
        best = max(game.high_score, game.score)
        self.screen.blit(
            self.font_ui.render(str(best), True, COLOR_TEXT_DIM), (x_best, 42)
        )
        pygame.draw.line(self.screen, COLOR_BOARD_EDGE, (x_speed - 12, 12),
                         (x_speed - 12, cfg.hud_height - 12))

        self.screen.blit(self._text["speed"], (x_speed, 8))
        self.screen.blit(
            self.font_ui.render(f"{game.move_fps:.1f} 格/秒", True, COLOR_TEXT),
            (x_speed + 44, 6),
        )
        span = max(
            1, game._max_speed - (game._initial_speed + self.config.speed_bonus)
        )
        lit = 1 + round(
            (game.move_fps - (game._initial_speed + cfg.speed_bonus))
            / span * (cfg.speed_segments - 1)
        )
        lit = max(0, min(cfg.speed_segments, lit))
        for i in range(cfg.speed_segments):
            color = COLOR_ACCENT_TRACK
            if i < lit:
                # 青绿 → 金：越快越「热」，无需读数字也能感知难度
                color = _mix(COLOR_ACCENT, COLOR_GOLD,
                             i / max(1, cfg.speed_segments - 1))
                if self._flash > 0:
                    color = _mix(color, self._flash_color, 0.5 * self._flash)
            pygame.draw.rect(self.screen, color,
                             (x_speed + i * 13, 44, 10, 8), border_radius=2)
        speed_end = x_speed + cfg.speed_segments * 13

        # 右侧：限时倒计时 / 状态效果，从右往左排并在速度条前收住
        rx = width - pad
        if game.time_left is not None:
            label = self.font_label.render("剩余时间", True, COLOR_TEXT_DIM)
            rx -= label.get_width()
            self.screen.blit(label, (rx, 8))
            urgency = game.time_left <= 10.0
            value_color = COLOR_LOSE if urgency else COLOR_NEON_PINK
            if urgency and not self.config.reduce_motion \
                    and int(self._phase * 4) % 2 == 0:
                value_color = COLOR_TEXT
            value = self.font_ui.render(f"{math.ceil(game.time_left)}s", True,
                                        value_color)
            self.screen.blit(value, (rx + label.get_width() - value.get_width(), 34))
            rx -= 16
        effects = game.effects.active()
        if game.effects.shields:
            effects = [(PowerUpKind.SHIELD, float(game.effects.shields))] + effects
        tags = {
            PowerUpKind.SLOW: ("冰", COLOR_ICE),
            PowerUpKind.SPEED: ("雷", COLOR_PURPLE),
            PowerUpKind.SHIELD: ("盾", COLOR_ACCENT),
        }
        for kind, amount in effects[:3]:
            tag, color = tags[kind]
            text = self.font_label.render(f"{tag} {amount:.0f}s", True, color)
            next_rx = rx - text.get_width() - 6
            if next_rx < speed_end + 6:
                break
            self.screen.blit(text, (next_rx, 50))
            rx = next_rx

    def _draw_footer(self, ai_status: Optional["AiStatus"] = None,
                     show_hint: bool = True) -> None:
        cfg = self.config
        y = cfg.footer_y + (cfg.footer_height - self.font_tip.get_height()) // 2
        if show_hint:
            if ai_status is not None and cfg.control_mode in ("ai", "demo"):
                label = (
                    f"AI {ai_status.algorithm} · {ai_status.status} · "
                    f"路径 {ai_status.path_length} · 探索 {ai_status.nodes_explored} · "
                    f"重规划 {ai_status.replans} · [F1] 玩家接管"
                )
                tip = load_font(13).render(label, True, COLOR_NEON_CYAN)
                self.screen.blit(tip, (cfg.padding, y))
            else:
                self.screen.blit(
                    self._text["hints"].get(cfg.key_scheme, self._text["hints"][0]),
                    (cfg.padding, y),
                )
        sound = self._text["sound_off"] if self._muted else self._text["sound_on"]
        self.screen.blit(sound,
                         (cfg.screen_width - cfg.padding - sound.get_width(), y))

    def _draw_ai(self, ai_status: Optional["AiStatus"], game: SnakeGame) -> None:
        """演示模式：搜索过的格子 + 当前规划路径 + 目标高亮。"""
        if ai_status is None or self.config.control_mode not in ("ai", "demo"):
            return
        cfg = self.config
        ox, oy = cfg.board_origin
        size = cfg.cell_size
        if self.config.ai_show_search:
            for x, y in ai_status.explored:
                if 0 <= x < cfg.grid_width and 0 <= y < cfg.grid_height:
                    self.screen.blit(self._search_overlay,
                                     (ox + x * size + 1, oy + y * size + 1))
        if len(ai_status.path) > 1:
            points = [self._cell_center(cell) for cell in ai_status.path]
            # 路径线压暗压细，只作辅助信息，不与蛇身争夺视觉焦点
            pygame.draw.lines(self.screen, _shade(COLOR_NEON_CYAN, 0.55),
                              False, points, 1)
        if game.food is not None:
            cx, cy = self._cell_center(game.food.cell)
            pygame.draw.circle(self.screen, COLOR_GOLD, (cx, cy),
                               size // 2 - 1, width=1)

    def _draw_replay_badge(self, replay_player: Optional["ReplayPlayer"]) -> None:
        if replay_player is None:
            return
        cfg = self.config
        text = load_font(16).render("REPLAY 回放中", True, COLOR_GOLD)
        box = ((cfg.screen_width - text.get_width() - 24) // 2,
               cfg.hud_height + 6, text.get_width() + 24, 26)
        pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, box, border_radius=7)
        pygame.draw.rect(self.screen, COLOR_GOLD, box, width=1, border_radius=7)
        self.screen.blit(text, (box[0] + 12, box[1] + 5))
        progress = replay_player.progress
        bar = (box[0], box[1] + box[3] + 4, box[2], 4)
        pygame.draw.rect(self.screen, COLOR_ACCENT_TRACK, bar, border_radius=2)
        pygame.draw.rect(self.screen, COLOR_GOLD,
                         (bar[0], bar[1], int(bar[2] * progress), bar[3]),
                         border_radius=2)

    def _draw_ambient(self) -> None:
        """动态环境光：移动缓存光斑，不重建表面；减弱动效时直接跳过。"""
        if self.config.reduce_motion or not self.config.show_glow:
            return
        width, height = self.config.screen_size
        cx = int(width * 0.38 + math.sin(self._phase * 0.33) * width * 0.16)
        cy = int(height * 0.42 + math.cos(self._phase * 0.27) * height * 0.14)
        half = self._ambient.get_width() // 2
        self._ambient.set_alpha(42)
        self.screen.blit(self._ambient, (cx - half, cy - half))
        # 第二处更弱的光斑，让环境光有前后层次而不抢主体
        cx2 = int(width * 0.74 + math.cos(self._phase * 0.21) * width * 0.10)
        cy2 = int(height * 0.70 + math.sin(self._phase * 0.19) * height * 0.10)
        self._ambient.set_alpha(20)
        self.screen.blit(self._ambient, (cx2 - half, cy2 - half))

    def _draw_particles(self) -> None:
        if self.config.show_particles and not self.config.reduce_motion:
            self._particles.draw(self.screen, self._particle_cache)

    def _draw_toast(self) -> None:
        if not self._toast:
            return
        text = load_font(17).render(self._toast, True, COLOR_GOLD)
        width = self.config.screen_width
        box = ((width - text.get_width() - 32) // 2, 86,
               text.get_width() + 32, 34)
        pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, box, border_radius=8)
        pygame.draw.rect(self.screen, COLOR_GOLD, box, width=1, border_radius=8)
        pygame.draw.rect(self.screen, COLOR_GOLD,
                         (box[0] + 6, box[1] + 8, 3, box[3] - 16), border_radius=2)
        self.screen.blit(text, (box[0] + 16, box[1] + 7))

    def draw_game(self, game: SnakeGame,
                  ai_status: Optional["AiStatus"] = None,
                  replay_player: Optional["ReplayPlayer"] = None) -> None:
        """按 背景 → 环境光 → 障碍 → AI 搜索 → 食物 → 道具 → 特效 → 蛇 → HUD 绘制。"""
        # 抖动时把整帧画到缓存 Surface 再整体偏移，避免逐元素偏移造成错位。
        target = self._real_screen
        offset = (0, 0)
        if self._shake > 0.0 and not self.config.reduce_motion:
            magnitude = max(1, int(4 * self._shake))
            offset = (random.randint(-magnitude, magnitude),
                      random.randint(-magnitude, magnitude))
            target = self._frame
        self.screen = target
        try:
            target.fill(COLOR_WINDOW)
            target.blit(self._background, (0, 0))
            self._draw_ambient()
            self._draw_obstacles(game)
            self._draw_danger(game)
            self._draw_shrink_warning(game)
            self._draw_ai(ai_status, game)
            self._draw_food(game)
            self._draw_powerup(game)
            self._draw_pulse()
            self._draw_threat(game)
            self._draw_snake(game)
            self._draw_particles()
            self._draw_hud(game)
            self._draw_tutorial(game)
            # 暂停/结算页由 UI 层独占底栏提示，避免两行文字叠在一起
            self._draw_footer(
                ai_status,
                game.state not in (GameState.PAUSED, GameState.GAME_OVER,
                                   GameState.WON),
            )
            self._draw_replay_badge(replay_player)
            self._draw_toast()
        finally:
            self.screen = self._real_screen
        if target is self._frame:
            self._real_screen.fill(COLOR_WINDOW)
            self._real_screen.blit(self._frame, offset)

    def draw_veil(self, alpha: int = 150) -> None:
        self._veil.set_alpha(alpha)
        self.screen.blit(self._veil, (0, 0))

    def draw_ready(self, remaining: float) -> None:
        """READY 倒计时：发光数字 + 环形进度，最后 0.45 秒显示 GO。"""
        self.draw_veil(120)
        label = "GO!" if remaining <= 0.45 else str(max(1, math.ceil(remaining)))
        color = COLOR_ACCENT if label != "GO!" else COLOR_GOLD
        text = glow_text(self.font_title, label, color, color, 8)
        cx = self.config.screen_width // 2
        cy = self.config.screen_height // 2
        # 环形进度：从满到空，配合数字给出「还剩多久」的清晰反馈
        radius = 48
        center = (cx, cy - 6)
        progress = max(0.0, min(1.0, remaining / max(0.1, self.config.ready_seconds)))
        pygame.draw.circle(self.screen, COLOR_PANEL_LIGHT, center, radius)
        pygame.draw.circle(self.screen, COLOR_BOARD_EDGE, center, radius, width=1)
        if progress > 0.01:
            pygame.draw.arc(
                self.screen, color,
                (cx - radius, center[1] - radius, radius * 2, radius * 2),
                math.pi / 2, math.pi / 2 + math.tau * progress, 3,
            )
        self.screen.blit(text, (cx - text.get_width() // 2,
                                center[1] - text.get_height() // 2))
        tip = self.font_tip.render("准备开始…", True, COLOR_TEXT_DIM)
        self.screen.blit(tip, (cx - tip.get_width() // 2, center[1] + radius + 22))

    @staticmethod
    def present() -> None:
        pygame.display.flip()


# ========== UI 层：菜单 / 暂停 / 结算 / 设置 / 排行榜 ==========

@dataclass
class UiButton:
    """一个可点击、可用键盘选中的按钮。"""

    action: str
    label: str
    rect: Tuple[int, int, int, int]
    color: Tuple[int, int, int] = COLOR_ACCENT
    subtitle: str = ""
    custom_draw: bool = False


class UI:
    """绘制所有非游戏界面并维护选中项；键盘与鼠标共用同一套按钮表。

    每帧 rebuild 按钮表（只有几个按钮，开销可忽略），保证布局随窗口与
    状态变化自动同步；选中项用索引记录，跨界面切换时重置为 0。
    """

    BUTTON_W = 300
    BUTTON_H = 48

    def __init__(self, config: Config, screen, renderer: Renderer) -> None:
        self.config = config
        self.screen = screen
        self.renderer = renderer
        self.buttons: List[UiButton] = []
        self.selected = 0
        self.mode_index = 0
        self.lb_mode = GameMode.CLASSIC
        self.lb_control = 0     # 排行榜筛选：0=玩家 1=AI 2=演示 3=混合
        self.control_mode = "player"  # 结算界面按本局实际记录类型查询最高分
        self.settings_page = 0  # 0=游戏 1=控制 2=画面 3=显示
        self.name_editing = False  # 玩家名文本输入模式
        self._notice: str = ""
        self._notice_until: float = 0.0

    # ---- 交互 ----

    def set_notice(self, text: str, seconds: float = 2.6) -> None:
        """显示一条短时提示（如录像版本不兼容），无需阻塞主循环。"""
        self._notice = str(text)
        self._notice_until = time.monotonic() + seconds

    def _draw_notice(self) -> None:
        if not self._notice or time.monotonic() >= self._notice_until:
            return
        font = load_font(16)
        surface = font.render(self._notice, True, COLOR_FOOD)
        rect = surface.get_rect(
            center=(self.config.screen_width // 2, self.config.screen_height - 52)
        )
        panel = rect.inflate(28, 14)
        pygame.draw.rect(self.screen, COLOR_PANEL, panel, border_radius=8)
        pygame.draw.rect(self.screen, COLOR_FOOD, panel, width=1, border_radius=8)
        self.screen.blit(surface, rect)

    def reset_selection(self) -> None:
        self.selected = 0

    def _clamp(self) -> None:
        if not self.buttons:
            self.selected = 0
            return
        self.selected = max(0, min(self.selected, len(self.buttons) - 1))

    def move(self, delta: int) -> bool:
        if not self.buttons:
            return False
        before = self.selected
        self.selected = (self.selected + delta) % len(self.buttons)
        return self.selected != before

    def current_action(self) -> Optional[str]:
        if not self.buttons:
            return None
        return self.buttons[self.selected].action

    def action_at(self, pos: Tuple[int, int]) -> Optional[str]:
        px, py = pos
        for index, button in enumerate(self.buttons):
            x, y, width, height = button.rect
            if x <= px <= x + width and y <= py <= y + height:
                self.selected = index
                return button.action
        return None

    def hover_at(self, pos: Tuple[int, int]) -> bool:
        px, py = pos
        for index, button in enumerate(self.buttons):
            x, y, width, height = button.rect
            if x <= px <= x + width and y <= py <= y + height:
                if self.selected != index:
                    self.selected = index
                    return True
                return False
        return False

    def add_button(self, action: str, label: str, y: int, color=COLOR_ACCENT,
                   subtitle: str = "", x: Optional[int] = None,
                   width: Optional[int] = None) -> None:
        bx = x if x is not None else (self.config.screen_width - (width or self.BUTTON_W)) // 2
        self.buttons.append(UiButton(
            action, label, (bx, y, width or self.BUTTON_W, self.BUTTON_H),
            color, subtitle,
        ))

    # ---- 通用背景 ----

    def _backdrop(self, title: str, subtitle: str, accent) -> None:
        self.screen.fill(COLOR_WINDOW)
        w, h = self.config.screen_size
        for x in range(0, w, 36):
            pygame.draw.line(self.screen, (15, 19, 32), (x, 0), (x, h))
        for y in range(0, h, 36):
            pygame.draw.line(self.screen, (15, 19, 32), (0, y), (w, y))
        pygame.draw.rect(self.screen, accent, (0, 0, w, 4))
        pygame.draw.line(self.screen, _shade(accent, 0.32),
                         (0, 6), (w // 4, 6), 1)
        pygame.draw.line(self.screen, _shade(accent, 0.22),
                         (w * 3 // 4, 6), (w, 6), 1)
        # 标题与副标题分层排布，避免发光层压住副标题或首行按钮
        heading = glow_text(load_font(32), title, COLOR_TEXT, accent, 3)
        self.screen.blit(heading, ((w - heading.get_width()) // 2 - 3, 22))
        sub = load_font(14).render(subtitle, True, COLOR_TEXT_DIM)
        self.screen.blit(sub, ((w - sub.get_width()) // 2, 68))

    @staticmethod
    def font_title():
        return load_font(38)

    def _draw_buttons(self) -> None:
        for index, button in enumerate(self.buttons):
            if button.custom_draw:
                # 设置行已经画好标签，这里只补选中态高亮边框
                if index == self.selected:
                    pygame.draw.rect(
                        self.screen, button.color, button.rect, width=2,
                        border_radius=9,
                    )
                continue
            draw_neon_button(
                self.screen, button.rect, button.label, load_font(19),
                button.color, index == self.selected, button.subtitle,
            )
        self._clamp()

    def _footer(self, text: str) -> None:
        tip = load_font(14).render(text, True, COLOR_TEXT_FAINT)
        self.screen.blit(
            tip,
            (self.config.screen_width // 2 - tip.get_width() // 2,
             self.config.screen_height - 28),
        )

    def _vertical_layout(self, count: int, top: int, bottom: int) -> Tuple[int, int]:
        """按可用高度返回 (起始 y, 行距)，保证最后一个按钮不越过 bottom。

        bottom 是最后按钮「顶部」的允许上限；按钮高度 BUTTON_H 已计入留白。
        紧凑分辨率下自动压缩行距，避免固定坐标导致底部按钮被裁切。
        """
        if count <= 1:
            return top, 0
        available = max(1, bottom - top)
        step = max(34, available // (count - 1))
        return top, step

    # ---- 主菜单（截图 1：开始 / 模式 / 设置 / 排行榜 / 退出） ----

    def draw_menu(self) -> None:
        self.buttons = []
        self._backdrop("NEON SNAKE", "SELECT AN OPTION", COLOR_NEON_PINK)
        # 9 个按钮：从标题下方起，到 footer 上方止，自动压缩行距适配紧凑分辨率。
        start_y = 88
        last_top = self.config.screen_height - 28 - self.BUTTON_H - 6
        _, step = self._vertical_layout(9, start_y, last_top)
        step = min(step, 52)  # 大屏不超过原设计行距
        self.add_button("start", "开始游戏", start_y, COLOR_ACCENT, "START GAME")
        self.add_button("modes", "游戏模式", start_y + step, COLOR_NEON_CYAN,
                        "GAME MODE")
        self.add_button("ai_demo", "AI 演示", start_y + step * 2, COLOR_ICE,
                        "AI AUTO PLAY")
        self.add_button("skins", "皮肤选择", start_y + step * 3, COLOR_NEON_PINK,
                        "SKINS")
        self.add_button("settings", "设置", start_y + step * 4, COLOR_GOLD,
                        "SETTINGS")
        self.add_button("leaderboard", "排行榜", start_y + step * 5, COLOR_PURPLE,
                        "LEADERBOARD")
        self.add_button("achievements", "成就", start_y + step * 6, COLOR_GOLD,
                        "ACHIEVEMENTS")
        self.add_button("replays", "录像回放", start_y + step * 7, COLOR_NEON_CYAN,
                        "REPLAYS")
        self.add_button("quit", "退出", start_y + step * 8, COLOR_FOOD, "QUIT")
        self._draw_buttons()
        self._footer("↑↓ 选择   ENTER 确认   游戏中 F1 切换 AI")

    # ---- 模式选择（截图 3） ----

    def draw_modes(self, mode_index: int) -> None:
        self.buttons = []
        self._backdrop("GAME MODE", "选择玩法", COLOR_NEON_CYAN)
        y = 110
        for index, (mode, info) in enumerate(MODE_INFO.items()):
            self.add_button(
                f"mode:{index}", info.label, y + index * 62, info.color, info.english
            )
        self.add_button("back", "返回主菜单", y + 4 * 62 + 8, COLOR_TEXT_DIM)
        self.selected = max(0, min(self.selected, len(self.buttons) - 1))
        # 右侧展示当前模式说明
        detail = MODE_INFO[list(MODE_INFO)[mode_index]]
        box = (self.config.padding, self.config.screen_height - 92,
               self.config.screen_width - self.config.padding * 2, 56)
        pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, box, border_radius=8)
        pygame.draw.rect(self.screen, detail.color, box, width=1, border_radius=8)
        text = load_font(15).render(detail.description, True, COLOR_TEXT)
        self.screen.blit(text, (box[0] + 14, box[1] + 20))
        self._draw_buttons()

    # ---- 暂停界面（截图 1：继续 / 重开 / 返回菜单） ----

    def draw_pause(self, game: SnakeGame) -> None:
        self.buttons = []
        self.renderer.draw_game(game)
        self.renderer.draw_veil(170)
        cx = self.config.screen_width // 2
        panel = (cx - 190, 96, 380, 300)
        pygame.draw.rect(self.screen, COLOR_PANEL, panel, border_radius=14)
        pygame.draw.rect(self.screen, COLOR_NEON_CYAN, panel, width=1,
                         border_radius=14)
        pygame.draw.line(self.screen, _shade(COLOR_NEON_CYAN, 0.5),
                         (panel[0] + 24, panel[1] + 1),
                         (panel[0] + panel[2] - 24, panel[1] + 1), 2)
        title = glow_text(self.font_title(), "PAUSED", COLOR_TEXT,
                          COLOR_NEON_CYAN, 6)
        self.screen.blit(title, (cx - title.get_width() // 2, 108))
        info = load_font(19).render(
            f"{MODE_INFO[game.mode].label}  ·  分数 {game.score}", True, COLOR_TEXT_DIM
        )
        self.screen.blit(info, ((self.config.screen_width - info.get_width()) // 2, 168))
        self.add_button("resume", "继续游戏", 200, COLOR_ACCENT)
        self.add_button("restart", "重新开始", 260, COLOR_GOLD)
        self.add_button("menu", "返回菜单", 320, COLOR_TEXT_DIM)
        self._draw_buttons()
        self._footer("ESC 继续游戏   ·   R 重新开始   ·   F1 关闭/开启 AI")

    # ---- 结算界面（截图 1：最终得分 / 最高纪录 / 游戏时长 / 再战） ----

    def draw_game_over(self, game: SnakeGame, leaderboard: Leaderboard,
                       new_record: bool) -> None:
        self.buttons = []
        self.renderer.draw_game(game)
        self.renderer.draw_veil(180)
        won = game.state is GameState.WON
        accent = COLOR_WIN if won else COLOR_LOSE
        title = "YOU WIN!" if won else "GAME OVER"
        title_surf = glow_text(self.font_title(), title, COLOR_TEXT, accent, 6)
        self.screen.blit(title_surf,
                         ((self.config.screen_width - title_surf.get_width()) // 2 - 4, 76))
        # 数据卡片：局后详细统计（得分/纪录/时长/食物/连击/长度/护盾/原因）
        # 最高纪录按本局实际记录类型查询，AI 局不再显示玩家榜成绩
        record_type = getattr(self, "control_mode", "player")
        if record_type not in ("player", "ai", "demo", "mixed"):
            record_type = "player"
        best = leaderboard.best(game.mode, record_type)
        # move_fps 是当前速度；平均速度应当用总步数/总时长
        avg_speed = game.step_count / game.elapsed if game.elapsed > 0 else 0.0
        rows = [
            ("最终得分", str(game.score), COLOR_ACCENT),
            ("最高纪录", str(best), COLOR_GOLD if new_record else COLOR_TEXT),
            ("游戏时长", f"{game.elapsed:.1f} 秒", COLOR_TEXT),
            ("吃掉食物", str(game.food_eaten), COLOR_TEXT),
            ("最高连击", str(getattr(game, "max_combo", 0)), COLOR_GOLD),
            ("蛇身长度", str(len(game.snake.body)), COLOR_TEXT),
            ("平均速度", f"{avg_speed:.1f} 格/秒", COLOR_ICE),
            ("护盾抵挡", str(game.shield_blocks), COLOR_ACCENT),
            ("结束原因", game.death_reason or ("通关" if won else "—"), COLOR_TEXT_DIM),
        ]
        line_h = 22
        box_top = 136
        box_h = 22 + line_h * len(rows)
        box = (self.config.padding + 24, box_top,
               self.config.screen_width - (self.config.padding + 24) * 2, box_h)
        pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, box, border_radius=12)
        pygame.draw.rect(self.screen, accent, box, width=2, border_radius=12)
        pygame.draw.line(self.screen, _shade(accent, 0.55),
                         (box[0] + 20, box[1] + 2),
                         (box[0] + box[2] - 20, box[1] + 2), 2)
        for index in range(1, len(rows)):
            line_y = box[1] + 11 + index * line_h - 5
            pygame.draw.line(self.screen, COLOR_BOARD_EDGE,
                             (box[0] + 16, line_y),
                             (box[0] + box[2] - 16, line_y), 1)
        for index, (label, value, color) in enumerate(rows):
            y = box[1] + 11 + index * line_h
            left = load_font(14).render(label, True, COLOR_TEXT_DIM)
            right = load_font(15).render(value, True, color)
            self.screen.blit(left, (box[0] + 20, y))
            self.screen.blit(right, (box[0] + box[2] - 20 - right.get_width(), y))
        if new_record:
            badge = load_font(14).render("★ 新纪录", True, COLOR_GOLD)
            bx = (self.config.screen_width - badge.get_width()) // 2
            by = box_top + box_h + 4
            chip = (bx - 10, by - 3, badge.get_width() + 20,
                    badge.get_height() + 6)
            pygame.draw.rect(self.screen, _shade(COLOR_GOLD, 0.18), chip,
                             border_radius=8)
            pygame.draw.rect(self.screen, COLOR_GOLD, chip, width=1,
                             border_radius=8)
            self.screen.blit(badge, (bx, by))
        # 按钮随卡片高度下移，紧凑屏压缩间距，确保底部不溢出
        btn_top = min(box_top + box_h + 26, self.config.screen_height - 92 - 52)
        self.add_button("again", "再来一局", btn_top, COLOR_ACCENT)
        self.add_button("menu", "返回菜单", btn_top + 56, COLOR_TEXT_DIM)
        self._draw_buttons()
        self._footer("ENTER 再来一局   ·   R 快速重开   ·   ESC 返回菜单")

    # ---- 设置界面（截图 1：音量 / 画面效果 / 键位 / 难度） ----

    def draw_settings(self, settings: SettingsStore) -> None:
        self.buttons = []
        self._backdrop("SETTINGS", "设置", COLOR_GOLD)
        # 计算设置行的垂直布局：最多 6 行，压缩行距避免与返回按钮重叠。
        self._row_top = 148
        back_y = self.config.screen_height - 92
        usable = max(5 * 46, back_y - self._row_top - 60)
        self._row_step = min(66, usable // 5)
        self._row_height = min(52, self._row_step - 4)
        tabs = [("游戏", 0), ("控制", 1), ("画面", 2), ("显示", 3), ("AI", 4)]
        # 标签栏总宽不超过屏幕可用宽度，居中排布，避免紧凑模式首尾被裁切。
        total_w = min(640, self.config.screen_width - self.config.padding * 2)
        tab_w = total_w // len(tabs) - 8
        gap = (total_w - tab_w * len(tabs)) // max(1, len(tabs) - 1)
        left = (self.config.screen_width - total_w) // 2
        for index, (label, page) in enumerate(tabs):
            rect = (left + index * (tab_w + gap), 96, tab_w, 34)
            self.buttons.append(UiButton(
                f"tab:{page}", label, rect,
                COLOR_GOLD if self.settings_page == page else COLOR_TEXT_DIM,
            ))
        if self.settings_page == 0:
            self._setting_row(0, "主音量", f"{int(settings.data['master_volume'] * 100)}%",
                              "vol_master")
            self._setting_row(1, "音效音量", f"{int(settings.data['sfx_volume'] * 100)}%",
                              "vol_sfx")
            self._setting_row(2, "游戏难度",
                              DIFFICULTIES[int(settings.data["difficulty"])].label,
                              "difficulty")
            speed = next((label for value, label in SPEED_BONUSES
                          if value == int(settings.data["speed_bonus"])), "标准")
            self._setting_row(3, "游戏速度", speed, "speed")
        elif self.settings_page == 1:
            schemes = ["方向键 / WASD", "仅 WASD", "IJKL"]
            self._setting_row(0, "键位方案", schemes[int(settings.data["key_scheme"])],
                              "keys")
            self._setting_row(1, "玩家名称", str(settings.data["player_name"]),
                              "player_name")
            self._setting_row(2, "音效开关", "M 键随时切换", "sfx_toggle", editable=False)
        elif self.settings_page == 2:
            self._setting_row(0, "网格线", "开" if settings.data["show_grid"] else "关",
                              "grid")
            self._setting_row(1, "发光效果", "开" if settings.data["show_glow"] else "关",
                              "glow")
            self._setting_row(2, "粒子特效",
                              "开" if settings.data["show_particles"] else "关",
                              "particles")
            self._setting_row(3, "减少动态效果",
                              "开" if settings.data["reduce_motion"] else "关",
                              "reduce_motion")
            self._setting_row(4, "提示与预警",
                              "开" if settings.data["show_hints"] else "关",
                              "hints")
        elif self.settings_page == 3:
            resolution = RESOLUTIONS[int(settings.data["resolution_index"])][1]
            self._setting_row(0, "分辨率", resolution, "resolution")
            skin = next((item for item in SKINS
                         if item.code == settings.data["skin"]), SKINS[0])
            self._setting_row(1, "皮肤主题", skin.name, "skin")
        else:
            modes = {"player": "玩家控制", "ai": "AI 自动", "demo": "AI 演示"}
            self._setting_row(
                0, "控制模式", modes.get(str(settings.data["control_mode"]), "玩家控制"),
                "control_mode",
            )
            self._setting_row(
                1, "寻路算法",
                AI_ALGORITHMS[int(settings.data["ai_difficulty"])][1], "ai_difficulty",
            )
            self._setting_row(
                2, "AI 策略",
                AI_STRATEGIES[int(settings.data["ai_strategy"])][1], "ai_strategy",
            )
            self._setting_row(
                3, "显示搜索过程",
                "开" if settings.data["ai_show_search"] else "关", "ai_show_search",
            )
            self._setting_row(
                4, "自动录制",
                "开" if settings.data["auto_record"] else "关", "auto_record",
            )
            self._setting_row(
                5, "回放速度", f"{int(settings.data['replay_speed'])}x", "replay_speed",
            )
        self.add_button("back", "返回", self.config.screen_height - 92, COLOR_TEXT_DIM)
        self._draw_buttons()
        if self.settings_page == 4:
            self._footer("游戏中按 F1 / Tab 可随时关闭或开启 AI   ·   ESC 返回")
        else:
            self._footer("← → 调整数值   ENTER 切换   玩家名用 ENTER 编辑   ESC 返回")

    def _setting_row(self, row: int, label: str, value: str, action: str,
                     editable: bool = True) -> None:
        y = getattr(self, "_row_top", 160) + row * getattr(self, "_row_step", 66)
        row_h = getattr(self, "_row_height", 52)
        rect = (self.config.padding + 20, y,
                self.config.screen_width - (self.config.padding + 20) * 2, row_h)
        pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, rect, border_radius=9)
        pygame.draw.rect(self.screen, COLOR_BOARD_EDGE, rect, width=1, border_radius=9)
        left = load_font(17).render(label, True, COLOR_TEXT)
        self.screen.blit(left, (rect[0] + 16, y + 17))
        right = load_font(17).render(value, True, COLOR_GOLD)
        self.screen.blit(right, (rect[0] + rect[2] - 16 - right.get_width(), y + 17))
        if editable:
            self.buttons.append(UiButton(
                action, f"{label}  {value}", rect, COLOR_GOLD, custom_draw=True,
            ))

    # ---- 排行榜（截图 1：主菜单含排行榜） ----

    def draw_leaderboard(self, leaderboard: Leaderboard) -> None:
        self.buttons = []
        self._backdrop("HIGH SCORES", "排行榜", COLOR_PURPLE)
        modes = list(MODE_INFO)
        for index, mode in enumerate(modes):
            rect = (self.config.padding + index * 150, 88, 142, 32)
            self.buttons.append(UiButton(
                f"lb:{index}", MODE_INFO[mode].label, rect,
                MODE_INFO[mode].color if mode is self.lb_mode else COLOR_TEXT_DIM,
            ))
        # 控制方式筛选：玩家 / AI / 演示 / 混合，按键 ← → 也可切换
        control_types = ("player", "ai", "demo", "mixed")
        control_labels = ("玩家", "AI", "演示", "混合")
        self.lb_control = max(0, min(len(control_types) - 1, int(self.lb_control)))
        for index, label in enumerate(control_labels):
            rect = (self.config.padding + 12 + index * 112, 126, 106, 26)
            self.buttons.append(UiButton(
                f"lbc:{index}", label, rect,
                COLOR_ACCENT if index == self.lb_control else COLOR_TEXT_DIM,
            ))
        records = leaderboard.records(self.lb_mode,
                                      control_types[self.lb_control])
        box = (self.config.padding + 10, 160,
               self.config.screen_width - (self.config.padding + 10) * 2, 254)
        pygame.draw.rect(self.screen, COLOR_PANEL, box, border_radius=10)
        pygame.draw.rect(self.screen, COLOR_BOARD_EDGE, box, width=1, border_radius=10)
        header = load_font(15).render("名次    玩家        分数      时长      日期",
                                     True, COLOR_TEXT_DIM)
        self.screen.blit(header, (box[0] + 22, box[1] + 16))
        for index in range(leaderboard.MAX_RECORDS):
            y = box[1] + 54 + index * 40
            if index < len(records):
                record = records[index]
                color = COLOR_GOLD if index == 0 else COLOR_TEXT
                name = str(record.get("player_name", "PLAYER"))[:10]
                line = (
                    f"{index + 1:>2}    {name:<10}"
                    f"{int(record.get('score', 0)):<8}"
                    f"{float(record.get('duration', 0)):>5.1f}s   "
                    f"{record.get('date', '')}"
                )
                self.screen.blit(load_font(15).render(line, True, color),
                                 (box[0] + 22, y))
            else:
                self.screen.blit(load_font(15).render("—", True, COLOR_TEXT_FAINT),
                                 (box[0] + 22, y))
        self.add_button("back", "返回主菜单", self.config.screen_height - 78,
                        COLOR_TEXT_DIM)
        self._draw_buttons()

    # ---- 成就系统 ----

    def draw_achievements(self, achievements: Optional["AchievementSystem"]) -> None:
        self.buttons = []
        self._backdrop("ACHIEVEMENTS", "成就系统", COLOR_GOLD)
        padding = self.config.padding + 20
        width = self.config.screen_width - padding * 2
        count = len(ACHIEVEMENTS)
        row_top = 102
        stats_y = self.config.screen_height - 76
        row_step = min(62, max(44, (stats_y - 44 - row_top) // max(1, count - 1)))
        row_h = min(52, row_step - 4)
        unlocked_count = 0
        for index, definition in enumerate(ACHIEVEMENTS):
            y = row_top + index * row_step
            unlocked = achievements is not None and achievements.has(definition.code)
            if unlocked:
                unlocked_count += 1
            rect = (padding, y, width, row_h)
            accent = COLOR_GOLD if unlocked else COLOR_BOARD_EDGE
            pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, rect, border_radius=9)
            pygame.draw.rect(self.screen, accent, rect, width=1, border_radius=9)
            icon = "★" if unlocked else "☆"
            # 未解锁也显示达成条件（description），方便玩家知道如何获得
            label = load_font(15).render(
                f"{icon} {definition.name}   {definition.description}",
                True, COLOR_TEXT if unlocked else COLOR_TEXT_DIM,
            )
            self.screen.blit(label, (padding + 14, y + (row_h - label.get_height()) // 2))
            if unlocked and achievements is not None:
                date = load_font(12).render(achievements.unlocked[definition.code][:10],
                                            True, COLOR_GOLD)
                self.screen.blit(date, (padding + width - date.get_width() - 12,
                                        y + (row_h - date.get_height()) // 2))
        if achievements is not None:
            summary = achievements.summary()
            stats = load_font(12).render(
                f"已解锁 {unlocked_count}/{count} · 累计 {int(summary['games_played'])} 局 · "
                f"食物 {int(summary['total_foods'])} · 最佳 {summary['best_survival']:.1f}s",
                True, COLOR_TEXT_FAINT,
            )
            self.screen.blit(stats, (padding + 6, stats_y))
        self.add_button("back", "返回主菜单", self.config.screen_height - 52,
                        COLOR_TEXT_DIM)
        self._draw_buttons()

    # ---- 皮肤系统 ----

    def draw_skins(self, settings: SettingsStore) -> None:
        self.buttons = []
        self._backdrop("SKINS", "皮肤选择 · 蛇身 / 食物 / 棋盘", COLOR_NEON_PINK)
        current = str(settings.data["skin"])
        skin = next((item for item in SKINS if item.code == current), SKINS[0])
        cx = self.config.screen_width // 2
        # 实时预览：与游戏内同样的圆角蛇身 + 食物光点
        for index in range(6):
            shade = skin.head if index == 5 else (
                skin.body if index % 2 else skin.body_alt
            )
            pygame.draw.rect(
                self.screen, shade, (cx - 150 + index * 34, 112, 30, 30),
                border_radius=7,
            )
        pygame.draw.circle(self.screen, skin.food, (cx + 116, 127), 9)
        pygame.draw.circle(self.screen, skin.food_hi, (cx + 113, 124), 3)
        tip = load_font(12).render("当前预览", True, COLOR_TEXT_DIM)
        self.screen.blit(tip, (cx - tip.get_width() // 2, 146))

        padding = self.config.padding + 10
        gap = 12
        card_w = (self.config.screen_width - padding * 2 - gap * 2) // 3
        for index, item in enumerate(SKINS):
            column, row = index % 3, index // 3
            x = padding + column * (card_w + gap)
            y = 180 + row * 108
            rect = (x, y, card_w, 96)
            selected = item.code == current
            pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, rect, border_radius=10)
            pygame.draw.rect(
                self.screen, item.body if selected else COLOR_BOARD_EDGE,
                rect, width=2 if selected else 1, border_radius=10,
            )
            self.screen.blit(load_font(15).render(item.name, True, COLOR_TEXT),
                             (x + 10, y + 10))
            self.screen.blit(load_font(11).render(item.english, True, COLOR_TEXT_DIM),
                             (x + 10, y + 32))
            for swatch_index, color in enumerate(
                (item.head, item.body, item.food, item.board)
            ):
                pygame.draw.rect(
                    self.screen, color,
                    (x + 10 + swatch_index * 24, y + 56, 20, 20), border_radius=4,
                )
            self.buttons.append(UiButton(
                f"skin:{index}", item.name, rect, item.body, custom_draw=True,
            ))
        self.add_button("back", "返回主菜单", self.config.screen_height - 74,
                        COLOR_TEXT_DIM)
        self._draw_buttons()
        self._footer("点击卡片切换皮肤   ENTER 确认   也可在设置 → 显示 中切换")

    # ---- 录像回放列表 ----

    def draw_replays(self, replay_store: Optional["ReplayStore"]) -> None:
        self.buttons = []
        self._backdrop("REPLAYS", "录像回放 · 输入序列与随机种子存档", COLOR_NEON_CYAN)
        entries = replay_store.all(8) if replay_store is not None else []
        padding = self.config.padding + 20
        width = self.config.screen_width - padding * 2
        if not entries:
            empty = load_font(17).render("暂无录像，完成一局后自动保存", True,
                                         COLOR_TEXT_DIM)
            self.screen.blit(empty, ((self.config.screen_width - empty.get_width()) // 2,
                                     180))
        row_top = 104
        row_step = min(48, max(36, (self.config.screen_height - 150 - row_top) // 8))
        row_h = min(42, row_step - 4)
        self._replay_ids: List[int] = []
        for index, entry in enumerate(entries):
            y = row_top + index * row_step
            rect = (padding, y, width, row_h)
            incompatible = entry.rule_version != RULE_VERSION
            unusable = incompatible or bool(getattr(entry, "truncated", False))
            accent = COLOR_LOSE if unusable else (
                COLOR_GOLD if entry.won else COLOR_BOARD_EDGE
            )
            pygame.draw.rect(self.screen, COLOR_PANEL_LIGHT, rect, border_radius=8)
            pygame.draw.rect(self.screen, accent, rect, width=1, border_radius=8)
            flags = ""
            if incompatible:
                flags = "  ⚠旧规则版本"
            elif getattr(entry, "truncated", False):
                flags = "  ⚠不完整"
            control = str(getattr(entry, "control_mode", "player"))
            control_tag = f"[{control[:4]}] " if control in (
                "player", "ai", "demo", "mixed"
            ) else ""
            label = (
                f"#{entry.id:<3} {entry.created_at[5:16]}  "
                f"{MODE_INFO[self._mode_from_name(entry.mode)].label}  "
                f"{control_tag}得分 {entry.score:<4} 步 {entry.steps:<4}"
                f"{flags}"
            )
            self.screen.blit(
                load_font(13).render(label, True,
                                     COLOR_TEXT_DIM if unusable else COLOR_TEXT),
                (padding + 12, y + (row_h - 13) // 2),
            )
            self.buttons.append(UiButton(
                f"replay:{entry.id}", label, rect,
                COLOR_TEXT_DIM if unusable else COLOR_NEON_CYAN,
                custom_draw=True,
            ))
            self._replay_ids.append(entry.id)
        self.add_button("back", "返回主菜单", self.config.screen_height - 48,
                        COLOR_TEXT_DIM)
        self._draw_buttons()
        self._footer("点击回放 · Delete 删除选中录像 · 回放中 ← 单步 → 快进 · ESC 结束")

    @staticmethod
    def _mode_from_name(name: str) -> GameMode:
        return next((mode for mode in GameMode if mode.name.lower() == name),
                    GameMode.CLASSIC)

    def draw(self, state: GameState, game: SnakeGame, settings: SettingsStore,
             leaderboard: Leaderboard, new_record: bool = False,
             show_modes: bool = False,
             achievements: Optional["AchievementSystem"] = None,
             ai_status: Optional["AiStatus"] = None,
             replay_player: Optional["ReplayPlayer"] = None,
             replay_store: Optional["ReplayStore"] = None) -> None:
        """按状态分发到对应界面。"""
        if state is GameState.MENU:
            self.draw_modes(self.mode_index) if show_modes else self.draw_menu()
        elif state is GameState.SETTINGS:
            self.draw_settings(settings)
        elif state is GameState.LEADERBOARD:
            self.draw_leaderboard(leaderboard)
        elif state is GameState.ACHIEVEMENTS:
            self.draw_achievements(achievements)
        elif state is GameState.SKINS:
            self.draw_skins(settings)
        elif state is GameState.REPLAY:
            self.draw_replays(replay_store)
        elif state is GameState.PAUSED:
            self.draw_pause(game)
        elif state in (GameState.GAME_OVER, GameState.WON):
            self.draw_game_over(game, leaderboard, new_record)
        elif state is GameState.READY:
            self.renderer.draw_game(game, ai_status, replay_player)
            self.renderer.draw_ready(game.ready_remaining)
        elif state is GameState.PLAYING:
            self.renderer.draw_game(game, ai_status, replay_player)
        self._draw_notice()


# ========== 驱动层 ==========

def _powerup_color(kind: PowerUpKind):
    """道具类型到视觉色的唯一映射，供拾取反馈与 HUD 共用。"""
    return {
        PowerUpKind.SLOW: COLOR_ICE,
        PowerUpKind.SPEED: COLOR_PURPLE,
        PowerUpKind.SHIELD: COLOR_ACCENT,
    }.get(kind, COLOR_ACCENT)


def build_key_bindings(scheme: int) -> Dict[int, Direction]:
    """按键映射为「转向动作」；规则层只读动作，不认识具体按键。

    方案 0=方向键+WASD / 1=仅 WASD / 2=仅 IJKL，与设置页文案保持一致。
    """
    arrows: Dict[int, Direction] = {
        pygame.K_UP: Direction.UP,
        pygame.K_DOWN: Direction.DOWN,
        pygame.K_LEFT: Direction.LEFT,
        pygame.K_RIGHT: Direction.RIGHT,
    }
    wasd: Dict[int, Direction] = {
        pygame.K_w: Direction.UP, pygame.K_s: Direction.DOWN,
        pygame.K_a: Direction.LEFT, pygame.K_d: Direction.RIGHT,
    }
    ijkl: Dict[int, Direction] = {
        pygame.K_i: Direction.UP, pygame.K_k: Direction.DOWN,
        pygame.K_j: Direction.LEFT, pygame.K_l: Direction.RIGHT,
    }
    if scheme == 1:
        return dict(wasd)
    if scheme == 2:
        return dict(ijkl)
    bindings = dict(arrows)
    bindings.update(wasd)
    return bindings


def toggle_control_mode(config: Config, settings: SettingsStore,
                        ai: "AiController", renderer: "Renderer", sfx: "Sfx",
                        last_ai_mode: str) -> str:
    """游戏内热键：AI 自动寻路 ↔ 玩家控制，随时可切换。

    last_ai_mode 记录上次使用的 AI 类型（ai / demo），关闭后再开启会恢复原类型。
    返回切换后的控制模式字符串。
    """
    if ControlMode(config.control_mode).is_ai:
        config.control_mode = ControlMode.PLAYER.value
        message = "AI 已关闭 · 玩家接管"
    else:
        config.control_mode = last_ai_mode
        message = ("AI 自动寻路已开启" if last_ai_mode == ControlMode.AI.value
                   else "AI 演示已开启 · 显示搜索")
    settings.data["control_mode"] = config.control_mode
    ai.reset()
    renderer.on_notice(message)
    sfx.play("toggle")
    return config.control_mode


def data_directory() -> Path:
    """返回排行榜/设置文件的保存目录。

    开发时沿用脚本目录；PyInstaller 打包后 __file__ 指向临时解压目录，
    若继续用它会在退出时丢失存档，因此改用 exe 所在目录。
    目录不可写（如装在 Program Files）时回退到用户AppData目录。
    """
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    try:
        base.mkdir(parents=True, exist_ok=True)
        probe = base / ".neon_snake_write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return base
    except OSError:
        fallback = Path(
            os.environ.get("APPDATA") or os.path.expanduser("~")
        ) / "NeonSnake"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def configure_logging(base: Path) -> None:
    """将数据库与存档异常写入 logs/error.log，避免运行时错误被静默吞掉。"""
    try:
        logs = base / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(logs / "error.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"
        ))
        LOG.addHandler(handler)
        LOG.setLevel(logging.WARNING)
    except OSError:
        pass  # 日志目录不可写不应阻止游戏启动


def parse_args(argv: Optional[Sequence[str]] = None):
    parser = argparse.ArgumentParser(description="NEON SNAKE")
    parser.add_argument("--frames", type=int, default=0,
                        help="运行 N 帧后退出（0 = 持续运行）；供无头自检使用")
    parser.add_argument("--shot", help="配合 --frames 将最后一帧保存为 PNG")
    parser.add_argument("--ai", action="store_true", help="以 AI 自动寻路启动")
    parser.add_argument("--demo", action="store_true",
                        help="以 AI 演示模式启动（显示搜索过程）")
    parser.add_argument("--replay", type=int, nargs="?", const=0, default=None,
                        help="启动后直接播放录像编号，0 表示最新一局")
    parser.add_argument("--state", choices=["menu", "modes", "settings", "leaderboard",
                                            "achievements", "skins", "replay",
                                            "playing", "paused", "gameover"],
                        help="指定起始界面，供无头自检截图使用")
    args = parser.parse_args(argv)
    if args.frames < 0 or (args.shot and not args.frames):
        parser.error("--shot 需要配合正数 --frames")
    return args


def _force_state(game: SnakeGame, target: str, ui: UI,
                 leaderboard: Leaderboard) -> None:  # noqa: ARG001 - 自检签名统一
    """自检用：把游戏直接切换到指定界面，便于逐屏截图。"""
    if target == "menu":
        game.show_menu()
    elif target == "modes":
        game.show_menu()
    elif target == "settings":
        game.open_settings()
    elif target == "leaderboard":
        game.open_leaderboard()
    elif target == "achievements":
        game.open_achievements()
    elif target == "skins":
        game.open_skins()
    elif target == "replay":
        game.open_replays()
    elif target in ("playing", "paused", "gameover"):
        game.start(GameMode.CLASSIC)
        if target == "playing":
            game.begin()
        elif target == "paused":
            game.begin()
            game.pause()
        else:
            game.begin()
            game.state = GameState.GAME_OVER
            game.death_reason = "撞上边界"
            game.score = 120
            game.elapsed = 24.6
            # 自检不应污染真实排行榜数据
            game.high_score = max(leaderboard.best(GameMode.CLASSIC), game.score)
    ui.reset_selection()


def main(argv: Optional[Sequence[str]] = None) -> int:
    """单一主循环：事件 → 固定步长更新 → 绘制 → flip。"""
    if pygame is None:
        raise SystemExit("未检测到 pygame，请先运行: pip install pygame")
    args = parse_args(argv)
    config = Config()

    data_dir = data_directory()
    configure_logging(data_dir)
    settings = SettingsStore(JsonStore(data_dir / "snake_settings.json"))
    settings.apply_to(config)
    if args.ai or args.demo:
        config.control_mode = "demo" if args.demo else "ai"
        settings.data["control_mode"] = config.control_mode
    database = SqliteStore(data_dir / "snake.db")
    leaderboard = Leaderboard(database)
    migrated = leaderboard.migrate_from_json(data_dir / "snake_data.json")
    achievements = AchievementSystem(database)
    replay_store = ReplayStore(database)
    recorder = ReplayRecorder()
    ai = AiController(config)

    pygame.mixer.pre_init(AUDIO_RATE, -16, 1, 512)
    pygame.init()
    screen = pygame.display.set_mode(config.screen_size)
    pygame.display.set_caption("NEON SNAKE")
    clock = pygame.time.Clock()
    renderer = Renderer(config, screen)
    ui = UI(config, screen, renderer)
    sfx = Sfx(config)
    renderer.set_muted(sfx.muted)
    # 数据库异常不应静默：明确提示玩家，避免误以为成绩丢失。
    if database.error or not database.integrity_ok():
        ui.set_notice("存档数据库异常，本次成绩可能无法保存", seconds=5.0)
    game = SnakeGame(config)
    game.high_score = leaderboard.best(game.mode)
    bindings = build_key_bindings(config.key_scheme)
    current_scheme = config.key_scheme
    current_cell_size = config.cell_size
    last_ai_mode = (config.control_mode if ControlMode(config.control_mode).is_ai
                    else ControlMode.AI.value)
    show_modes = False
    new_record = False
    replay_mode = False
    replay_player: Optional[ReplayPlayer] = None
    if migrated:
        print(f"已从 snake_data.json 迁移 {migrated} 条成绩到 SQLite")

    if args.state:
        _force_state(game, args.state, ui, leaderboard)
        show_modes = args.state == "modes"

    main_game = game

    # 会开启一局新游戏的动作：执行前必须放弃旧录像，避免新局沿用旧种子/动作序列。
    _NEW_ROUND_ACTIONS = frozenset({
        "start", "restart", "again", "menu", "ai_demo", "back",
    })

    def abandon_round() -> None:
        """玩家主动重开/返回菜单时，丢弃尚未完成的录像。

        防止旧的 active 录像器让主循环跳过「生成新种子 + 启动新录像」，
        导致新局成绩被记进上一局的录像里。
        """
        if recorder.active:
            recorder.reset()
            ai.reset()

    def start_new_round(mode: GameMode, difficulty: Optional[int] = None,
                        seed: Optional[int] = None) -> None:
        """唯一的新局初始化入口：录像器、随机种子、AI 状态一次性对齐。"""
        recorder.reset()
        if seed is None:
            seed = random.randrange(1, 2 ** 31 - 1)
        game.start(mode, difficulty if difficulty is not None else config.difficulty,
                   seed=seed)
        recorder.start(
            game, seed, config, str(settings.data["player_name"]),
            config.control_mode,
        )
        ai.reset()

    def handle_action(action: Optional[str]) -> None:
        nonlocal show_modes, game, replay_mode, replay_player
        if not action:
            return
        if action.startswith("replay:"):
            entry = replay_store.get(int(action.split(":")[1]))
            if entry is None:
                return
            player = ReplayPlayer(entry, config)
            if player.incompatible:
                # 录像规则版本与当前不一致，拒绝加载，避免错位重放。
                ui.set_notice("旧规则版本录像，无法回放（数据仍保留）")
                return
            if entry.truncated:
                # 动作序列被截断的录像无法还原原局，不能当作有效回放。
                ui.set_notice("录像不完整，无法播放")
                return
            replay_player = player
            game = replay_player.game
            replay_mode = True
            recorder.reset()
            ai.reset()
            ui.reset_selection()
            return
        # 任何会切换到新局/菜单的动作都先放弃旧录像；mode: 前缀也包含在内。
        if action in _NEW_ROUND_ACTIONS or action.startswith("mode:"):
            abandon_round()
        show_modes = _dispatch(
            action, game, ui, config, settings, sfx,
            leaderboard, show_modes, renderer,
        )

    def stop_replay(verified: Optional[bool] = None) -> None:
        nonlocal game, replay_mode, replay_player
        if verified is not None:
            ui.set_notice("回放验证成功" if verified else "回放结果与原局不一致")
        replay_mode = False
        replay_player = None
        game = main_game
        game.to_menu()
        ui.reset_selection()

    if args.replay is not None:
        entry = replay_store.get(args.replay) if args.replay > 0 \
            else next(iter(replay_store.all(1)), None)
        if entry is not None:
            handle_action(f"replay:{entry.id}")
        else:
            game.open_replays()

    accumulator = 0.0
    last_speed = game.move_fps
    frame = 0
    try:
        while True:
            dt = min(clock.tick(config.render_fps) / 1000.0, config.max_frame_dt)
            # 设置页改动控制模式后，记住要恢复的 AI 类型
            if ControlMode(config.control_mode).is_ai:
                last_ai_mode = config.control_mode
            # 设置里切换键位方案后立刻重建映射（键盘或鼠标改的都生效）
            if config.key_scheme != current_scheme:
                bindings = build_key_bindings(config.key_scheme)
                current_scheme = config.key_scheme
            # 分辨率档位变化后同步显示面与所有尺寸相关缓存
            if config.cell_size != current_cell_size:
                screen = pygame.display.set_mode(config.screen_size)
                renderer.set_screen(screen)
                ui.screen = screen
                current_cell_size = config.cell_size
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return 0

                if event.type == pygame.MOUSEMOTION and game.is_ui_state():
                    ui.hover_at(event.pos)
                    continue

                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 \
                        and game.is_ui_state():
                    action = ui.action_at(event.pos)
                    if action is not None:
                        sfx.play("click")
                        handle_action(action)
                    continue

                if event.type != pygame.KEYDOWN:
                    continue

                # 玩家名编辑模式：先接管键盘，避免触发菜单导航
                if ui.name_editing:
                    name = str(settings.data["player_name"])
                    if event.key in (pygame.K_RETURN, pygame.K_ESCAPE):
                        ui.name_editing = False
                        settings.persist()
                        sfx.play("toggle")
                    elif event.key == pygame.K_BACKSPACE:
                        settings.data["player_name"] = name[:-1]
                    elif event.unicode and event.unicode.isprintable() \
                            and len(name) < 12:
                        settings.data["player_name"] = name + event.unicode
                    continue

                if event.key == pygame.K_m:
                    renderer.set_muted(sfx.toggle_mute())
                    continue

                state = game.state

                # ---- 游戏内热键：F1 / Tab 随时关闭或开启 AI 自动寻路 ----
                if event.key in (pygame.K_F1, pygame.K_TAB) \
                        and not replay_mode \
                        and state in (GameState.READY, GameState.PLAYING,
                                      GameState.PAUSED):
                    if ControlMode(config.control_mode).is_ai:
                        last_ai_mode = config.control_mode
                    toggle_control_mode(config, settings, ai, renderer, sfx,
                                        last_ai_mode)
                    # 让录像与排行榜知道本局出现过第二种控制方式
                    recorder.mark_control_mode(config.control_mode)
                    continue

                # ---- READY 缓冲/倒计时：ESC 返回菜单，回车/R 跳过倒计时 ----
                if state is GameState.READY:
                    if event.key == pygame.K_ESCAPE:
                        abandon_round()
                        game.to_menu()
                        ui.reset_selection()
                        sfx.play("toggle")
                    elif event.key in (pygame.K_RETURN, pygame.K_SPACE, pygame.K_r):
                        game.begin()
                        accumulator = 0.0
                        last_speed = game.move_fps
                        sfx.play("go")
                    continue

                # ---- UI 状态：键盘导航 ----
                if state in (GameState.MENU, GameState.SETTINGS,
                             GameState.LEADERBOARD, GameState.ACHIEVEMENTS,
                             GameState.SKINS, GameState.REPLAY, GameState.PAUSED,
                             GameState.GAME_OVER, GameState.WON):
                    if event.key in (pygame.K_UP, pygame.K_w):
                        if ui.move(-1):
                            sfx.play("click", cooldown=0.04)
                    elif event.key in (pygame.K_DOWN, pygame.K_s):
                        if ui.move(1):
                            sfx.play("click", cooldown=0.04)
                    elif event.key in (pygame.K_RETURN, pygame.K_SPACE):
                        action = ui.current_action()
                        if action is not None:
                            sfx.play("confirm")
                            handle_action(action)
                    elif event.key in (pygame.K_LEFT, pygame.K_a,
                                       pygame.K_RIGHT, pygame.K_d):
                        delta = -1 if event.key in (pygame.K_LEFT, pygame.K_a) else 1
                        action = ui.current_action()
                        if action and state is GameState.SETTINGS:
                            if _adjust_setting(action, delta, settings, config, sfx,
                                               renderer):
                                sfx.play("toggle")
                        elif state is GameState.LEADERBOARD:
                            ui.lb_control = (int(ui.lb_control) + delta) % 4
                            sfx.play("click", cooldown=0.04)
                    elif event.key in (pygame.K_DELETE, pygame.K_BACKSPACE) \
                            and state is GameState.REPLAY:
                        # 删除选中的录像
                        ids = getattr(ui, "_replay_ids", [])
                        if 0 <= ui.selected < len(ids):
                            replay_store.delete(ids[ui.selected])
                            sfx.play("toggle")
                            ui.set_notice("已删除录像")
                        continue
                    elif event.key == pygame.K_r and state in (
                        GameState.PAUSED, GameState.GAME_OVER, GameState.WON
                    ):
                        # 快速重开：暂停页重开本局，结算页再来一局
                        sfx.play("confirm")
                        handle_action("restart" if state is GameState.PAUSED
                                      else "again")
                    elif event.key == pygame.K_ESCAPE:
                        if state is GameState.PAUSED:
                            game.resume()
                            renderer.on_restart()
                        elif state is GameState.SETTINGS or state is GameState.LEADERBOARD:
                            game.close_settings() if state is GameState.SETTINGS \
                                else game.close_leaderboard()
                        elif state is GameState.ACHIEVEMENTS:
                            game.close_achievements()
                        elif state is GameState.SKINS:
                            game.close_skins()
                        elif state is GameState.REPLAY:
                            game.close_replays()
                        elif show_modes:
                            show_modes = False
                            ui.reset_selection()
                        elif state in (GameState.GAME_OVER, GameState.WON):
                            game.to_menu()
                            ui.reset_selection()
                    continue

                # ---- 游戏中 ----
                if state is GameState.PLAYING:
                    if event.key == pygame.K_ESCAPE or event.key == pygame.K_p:
                        if replay_mode:
                            stop_replay()
                        else:
                            game.pause()
                        ui.reset_selection()
                        sfx.play("toggle")
                        continue
                    if replay_mode and replay_player is not None:
                        # 回放控制：←/→ 单步推进，上/下 切换速度，空格 暂停/继续
                        if event.key in (pygame.K_LEFT, pygame.K_a):
                            if getattr(replay_player, "paused", False):
                                replay_player.advance()
                                sfx.play("click")
                            else:
                                ui.set_notice("请先暂停回放，再单步推进")
                        elif event.key in (pygame.K_RIGHT, pygame.K_d):
                            replay_player.speed = 4 if replay_player.speed < 4 \
                                else 1
                            ui.set_notice(f"回放速度 {replay_player.speed}x")
                        elif event.key in (pygame.K_RETURN, pygame.K_SPACE):
                            replay_player.paused = not getattr(
                                replay_player, "paused", False
                            )
                            ui.set_notice(
                                "回放暂停" if replay_player.paused else "回放继续"
                            )
                        continue
                    if config.control_mode != "player":
                        continue
                    direction = bindings.get(event.key)
                    if direction is not None and game.queue_turn(direction):
                        recorder.record(game.step_count + 1, direction.name)
                        renderer.on_turn()
                        sfx.play("turn", cooldown=0.045)

            if game.state is GameState.READY:
                before = math.ceil(game.ready_remaining)
                game.ready_remaining -= dt
                after = math.ceil(game.ready_remaining)
                if before != after and after > 0:
                    sfx.play("countdown")
                if game.ready_remaining <= 0.0:
                    game.begin()
                    sfx.play("go")
                    accumulator = 0.0
                    last_speed = game.move_fps

            # 新局开始前统一初始化：随机种子 + 录像器 + AI 状态
            # （重开/返回菜单时 abandon_round 已重置录像器，这里只会触发一次新局）
            if game.state is GameState.READY and not replay_mode \
                    and not recorder.active:
                start_new_round(game.mode, game.difficulty)

            # ---- 固定步长推进 ----
            if game.state is GameState.PLAYING:
                accumulator += dt
                steps = 0
                step_interval = game.move_interval
                replay_paused = replay_mode and replay_player is not None \
                    and getattr(replay_player, "paused", False)
                if replay_mode and replay_player is not None:
                    step_interval = game.move_interval / replay_player.speed
                while accumulator >= step_interval \
                        and steps < config.max_catchup_steps and not replay_paused:
                    accumulator -= step_interval
                    if replay_mode and replay_player is not None:
                        if replay_player.done:
                            stop_replay(replay_player.verified)
                            break
                        previous_body = list(game.snake.body)
                        step_result = replay_player.advance()
                        if step_result is None:
                            stop_replay(replay_player.verified)
                            break
                    else:
                        # AI 在固定步前进前决定方向；与玩家输入共用转向缓冲接口
                        if ControlMode(config.control_mode).is_ai:
                            direction = ai.decide(game)
                            if direction is not None and game.queue_turn(direction):
                                recorder.record(game.step_count + 1, direction.name)
                                renderer.on_turn()
                        previous_body = list(game.snake.body)
                        step_result = game.step()
                    steps += 1
                    renderer.on_step(previous_body, game.snake.body,
                                     game.move_interval)

                    if step_result.ate_food:
                        renderer.on_eat(game.snake.head,
                                        step_result.food_kind is FoodKind.GOLDEN)
                        # 倍率逐档提升时给一条明确反馈；封顶后不再刷屏
                        if 2 <= game.combo <= 5:
                            renderer.on_notice(
                                f"连击 x{game.combo_multiplier():.2f}  "
                                f"+{game.last_gain}"
                            )
                        if not game.is_over():
                            if step_result.food_kind is FoodKind.GOLDEN:
                                sfx.play("golden")
                            else:
                                sfx.play_eat(game.move_interval * 0.8)
                    if step_result.got_powerup is not None:
                        renderer.on_powerup(game.snake.head,
                                            _powerup_color(step_result.got_powerup))
                        sfx.play("shield" if step_result.got_powerup
                                 is PowerUpKind.SHIELD else "powerup")
                    if step_result.shield_blocked:
                        renderer.on_shield()
                        sfx.play("shield")
                    if game.move_fps != last_speed:
                        last_speed = game.move_fps
                        renderer.on_speed_up()
                    if not replay_mode:
                        unlocked = achievements.check(game, at_end=game.is_over())
                        for item in unlocked:
                            renderer.on_achievement(item.name)
                        if unlocked:
                            achievements.clear_new()
                            sfx.play("confirm")

                    if game.is_over() or (replay_player is not None
                                          and replay_player.done):
                        if replay_mode:
                            stop_replay()
                        else:
                            renderer.on_end(game.snake.head)
                            sfx.play("time_up" if step_result.time_up else
                                     "win" if game.state is GameState.WON else "game_over")
                            entry = recorder.finish(game)
                            # 以录像器统计出的实际模式为准：中途切换过控制方式时是 mixed
                            record_type = entry.control_mode if entry is not None \
                                else config.control_mode
                            if record_type not in ("player", "ai", "demo", "mixed"):
                                record_type = "player"
                            ui.control_mode = record_type
                            if entry is not None and config.auto_record:
                                if entry.truncated:
                                    ui.set_notice("录像超出上限，未完整保存")
                                else:
                                    replay_store.save(entry)
                            new_record, _ = leaderboard.submit(
                                game.mode, game.score, game.elapsed,
                                str(settings.data["player_name"]) or "PLAYER",
                                record_type,
                            )
                            achievements.record_end(game)
                            game.high_score = leaderboard.best(game.mode,
                                                                record_type)
                        accumulator = 0.0
                        ui.reset_selection()
                        break
                if steps == config.max_catchup_steps:
                    accumulator = 0.0

            # ---- 绘制 ----
            renderer.update(dt)
            ui.draw(game.state, game, settings, leaderboard, new_record,
                    show_modes, achievements, ai.status, replay_player,
                    replay_store)
            renderer.present()

            frame += 1
            if args.frames and frame >= args.frames:
                if args.shot:
                    pygame.image.save(screen, args.shot)
                print(f"RUN OK frames={frame} state={game.state.name}")
                return 0
    finally:
        settings.persist()
        database.close()
        pygame.quit()


def _dispatch(action: str, game: SnakeGame, ui: UI, config: Config,
              settings: SettingsStore, sfx: Sfx, leaderboard: Leaderboard,
              show_modes: bool, renderer: Renderer) -> bool:
    """处理按钮动作；返回是否仍处于模式选择页。"""
    state = game.state

    if action == "quit":
        # 只请求退出，由 main 的 finally 统一持久化设置并关闭 pygame
        raise SystemExit(0)

    if action == "start":
        game.start(list(MODE_INFO)[ui.mode_index], config.difficulty)
        game.high_score = leaderboard.best(game.mode)
        renderer.on_restart()
        ui.reset_selection()
        return False

    if action == "modes":
        ui.reset_selection()
        return True

    if action == "back":
        if state is GameState.SETTINGS:
            game.close_settings()
        elif state is GameState.LEADERBOARD:
            game.close_leaderboard()
        elif state is GameState.ACHIEVEMENTS:
            game.close_achievements()
        elif state is GameState.SKINS:
            game.close_skins()
        elif state is GameState.REPLAY:
            game.close_replays()
        else:
            game.to_menu()
        ui.reset_selection()
        return False

    if action.startswith("mode:"):
        index = int(action.split(":")[1])
        ui.mode_index = index
        game.start(list(MODE_INFO)[index], config.difficulty)
        game.high_score = leaderboard.best(game.mode)
        renderer.on_restart()
        ui.reset_selection()
        return False

    if action == "settings":
        game.open_settings()
        ui.reset_selection()
        return False

    if action == "leaderboard":
        game.open_leaderboard()
        ui.lb_mode = game.mode
        ui.reset_selection()
        return False

    if action == "achievements":
        game.open_achievements()
        ui.reset_selection()
        return False

    if action == "skins":
        game.open_skins()
        ui.reset_selection()
        return False

    if action == "replays":
        game.open_replays()
        ui.reset_selection()
        return False

    if action == "ai_demo":
        config.control_mode = "demo"
        settings.data["control_mode"] = "demo"
        settings.apply_to(config)
        settings.persist()
        game.start(GameMode.CLASSIC, config.difficulty)
        renderer.on_restart()
        ui.reset_selection()
        return False

    if action.startswith("skin:"):
        index = int(action.split(":")[1])
        if 0 <= index < len(SKINS):
            settings.data["skin"] = SKINS[index].code
            settings.apply_to(config)
            settings.persist()
            renderer.refresh_settings()
        return False

    if action == "player_name":
        ui.name_editing = True
        return False

    if action.startswith("lb:"):
        ui.lb_mode = list(MODE_INFO)[int(action.split(":")[1])]
        return False

    if action.startswith("lbc:"):
        ui.lb_control = int(action.split(":")[1]) % 4
        return False

    if action == "resume":
        game.resume()
        ui.reset_selection()
        return False

    if action == "restart" or action == "again":
        game.restart()
        renderer.on_restart()
        ui.reset_selection()
        return False

    if action == "menu":
        game.to_menu()
        ui.reset_selection()
        return False

    if action.startswith("tab:"):
        ui.settings_page = int(action.split(":")[1])
        ui.reset_selection()
        return False

    # 设置项：左右键在 main 循环中单独处理，这里只处理「回车切换」
    if state is GameState.SETTINGS:
        _toggle_setting(action, settings, config, sfx, renderer)
    return False


# 设置项统一描述：action -> (配置键, 类型)
# 回车/左右键共用同一份映射，避免两套逻辑漂移（历史 grid/glow 崩溃的根因）。
_BOOL_SETTINGS: Dict[str, str] = {
    "grid": "show_grid",
    "glow": "show_glow",
    "particles": "show_particles",
    "reduce_motion": "reduce_motion",
    "hints": "show_hints",
    "ai_show_search": "ai_show_search",
    "auto_record": "auto_record",
}
# 枚举型设置：action -> (配置键, 合法值序列)
_ENUM_SETTINGS: Dict[str, Tuple[str, Sequence[object]]] = {
    "difficulty": ("difficulty", tuple(range(len(DIFFICULTIES)))),
    "keys": ("key_scheme", tuple(range(3))),
    "speed": ("speed_bonus", tuple(value for value, _ in SPEED_BONUSES)),
    "resolution": ("resolution_index", tuple(range(len(RESOLUTIONS)))),
    "skin": ("skin", tuple(skin.code for skin in SKINS)),
    "control_mode": ("control_mode", ("player", "ai", "demo")),
    "ai_difficulty": ("ai_difficulty", tuple(range(len(AI_ALGORITHMS)))),
    "ai_strategy": ("ai_strategy", tuple(range(len(AI_STRATEGIES)))),
    "replay_speed": ("replay_speed", tuple(REPLAY_SPEEDS)),
}
_VOLUME_SETTINGS: Dict[str, str] = {
    "vol_master": "master_volume",
    "vol_sfx": "sfx_volume",
}


def _apply_setting(action: str, delta: int, settings: SettingsStore) -> bool:
    """统一的设置修改入口。

    delta=0 表示回车「切换/递增一步」；delta=±1 表示左右键调整。
    返回是否真的改动了配置；未知 action 返回 False。
    """
    data = settings.data
    step = 1 if delta == 0 else delta

    if action in _VOLUME_SETTINGS:
        key = _VOLUME_SETTINGS[action]
        current = float(data[key])
        data[key] = round(max(0.0, min(1.0, current + 0.1 * step)), 2)
    elif action in _BOOL_SETTINGS:
        key = _BOOL_SETTINGS[action]
        data[key] = not bool(data[key])
    elif action in _ENUM_SETTINGS:
        key, values = _ENUM_SETTINGS[action]
        current = data[key]
        # 值可能是 int / str，按类型匹配后在序列中定位
        if isinstance(current, str):
            index = values.index(current) if current in values else 0
        else:
            numeric = int(current)
            index = values.index(numeric) if numeric in values else 0
        data[key] = values[(index + step) % len(values)]
    else:
        return False
    return True


def _commit_settings(settings: SettingsStore, config: Config,
                     sfx: Sfx, renderer: Renderer) -> None:
    """把设置写回运行时配置并持久化，统一副作用。"""
    settings.apply_to(config)
    settings.persist()
    sfx.refresh_volume()
    renderer.refresh_settings()


def _toggle_setting(action: str, settings: SettingsStore, config: Config,
                    sfx: Sfx, renderer: Renderer) -> None:
    """回车：布尔项切换，数值/枚举项递增一步。"""
    if _apply_setting(action, 0, settings):
        _commit_settings(settings, config, sfx, renderer)


def _adjust_setting(action: str, delta: int, settings: SettingsStore,
                    config: Config, sfx: Sfx, renderer: Renderer) -> bool:
    """左右键：调整设置值；返回是否发生变化。"""
    if not _apply_setting(action, delta, settings):
        return False
    _commit_settings(settings, config, sfx, renderer)
    return True


if __name__ == "__main__":
    raise SystemExit(main())
