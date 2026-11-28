# game_state.py
# SkyStrike Game State — версия 0.7.0
# Исправления:
# - AFK/отключение через 30 секунд.
# - Раунд стартует только при наличии T и CT.
# - Раунд не заканчивается, пока одна команда отсутствует.
# - Счёт побед сохраняется при пустом лобби.
# - События убийств выдаются каждому игроку отдельно.

import math
import time
import random
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, Optional, List

from shared import *

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ----------------------------- Карта и константы -----------------------------

MAP = [
    "1111111111111111",
    "1000000000000001",
    "1011110011110101",
    "1010010010010101",
    "1010010010010101",
    "1011110011110101",
    "1000000000000001",
    "1011111111110101",
    "1010000000000101",
    "1010111111100101",
    "1010100000100101",
    "1010101110100101",
    "1010100010100101",
    "1010111111100101",
    "1000000000000001",
    "1111111111111111"
]

MAP_WIDTH, MAP_HEIGHT = len(MAP[0]), len(MAP)
BOMB_SITES = [(2.5, 7.5), (13.5, 7.5)]

SPAWNS = {
    "T": [(1.5, 1.5)],
    "CT": [(8.5, 8.5)]
}

# Сколько секунд игрок может не отправлять /action до удаления.
AFK_DISCONNECT_TIMEOUT = 30.0

# Сколько секунд показывается результат раунда.
ROUND_END_DELAY = 5.0


def is_wall(x: float, y: float) -> bool:
    mx, my = int(math.floor(x)), int(math.floor(y))

    if mx < 0 or my < 0 or mx >= MAP_WIDTH or my >= MAP_HEIGHT:
        return True

    return MAP[my][mx] == "1"


def distance(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.hypot(x2 - x1, y2 - y1)


# ----------------------------- Классы -----------------------------

@dataclass
class Player:
    id: int
    name: str
    team: str
    x: float
    y: float
    angle: float
    health: int = MAX_HEALTH
    ammo: int = MAX_AMMO
    max_ammo: int = MAX_AMMO
    reloading: bool = False
    reload_timer: float = 0.0
    alive: bool = True
    last_shot_time: float = 0.0
    kills: int = 0
    deaths: int = 0
    last_action_time: float = field(default_factory=time.time)
    paused: bool = False
    events: deque = field(default_factory=lambda: deque(maxlen=10))
    inputs: dict = field(default_factory=lambda: {
        "forward": False,
        "backward": False,
        "left": False,
        "right": False,
        "mouse_dx": 0.0,
        "mouse_dy": 0.0,
        "shoot": False,
        "bomb": False,
        "defuse": False,
        "reload": False,
        "paused": False
    })

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "team": self.team,
            "x": self.x,
            "y": self.y,
            "angle": self.angle,
            "health": self.health,
            "ammo": self.ammo,
            "max_ammo": self.max_ammo,
            "reloading": self.reloading,
            "alive": self.alive,
            "kills": self.kills,
            "deaths": self.deaths,
            "paused": self.paused
        }


@dataclass
class Bomb:
    status: str = "none"
    x: float = 0.0
    y: float = 0.0
    timer: float = 0.0
    planter_id: Optional[int] = None
    defusing: bool = False
    defuser_id: Optional[int] = None
    defuse_timer: float = 0.0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "x": self.x,
            "y": self.y,
            "timer": self.timer
        }


@dataclass
class Round:
    phase: str = "waiting"
    time_left: float = ROUND_TIME
    winner: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "phase": self.phase,
            "time_left": self.time_left,
            "winner": self.winner
        }


# ----------------------------- Основное состояние игры -----------------------------

class GameState:
    def __init__(self):
        self.players: Dict[int, Player] = {}
        self.next_id = 1
        self.bomb = Bomb()
        self.round = Round()
        self.round_end_time = 0.0
        self.wins_T = 0
        self.wins_CT = 0

        logger.info("GameState инициализирован")

    # ----------------------------- Игроки -----------------------------

    def add_player(self, name: str, team: str) -> Optional[Player]:
        name = name.strip()

        # Не допускаем одинаковые ники.
        if any(player.name.lower() == name.lower() for player in self.players.values()):
            return None

        if team not in ("T", "CT"):
            t_count = sum(1 for p in self.players.values() if p.team == "T")
            ct_count = sum(1 for p in self.players.values() if p.team == "CT")
            team = "T" if t_count <= ct_count else "CT"

        spawns = SPAWNS[team]
        x, y = random.choice(spawns)

        # Небольшая защита от спавна в одном месте.
        for _ in range(10):
            occupied = any(
                distance(p.x, p.y, x, y) < 1.0
                for p in self.players.values()
                if p.alive
            )

            if not occupied:
                break

            x, y = random.choice(spawns)

        player = Player(
            id=self.next_id,
            name=name,
            team=team,
            x=x,
            y=y,
            angle=random.uniform(0, 2 * math.pi)
        )

        self.players[self.next_id] = player
        self.next_id += 1

        self.try_start_round()

        logger.info(
            f"Добавлен игрок {name} (ID {player.id}, команда {team}), "
            f"всего: {len(self.players)}"
        )

        return player

    def remove_player(self, player_id: int):
        if player_id in self.players:
            player = self.players.pop(player_id)
            logger.info(
                f"Игрок {player.name} (ID {player_id}) удалён, "
                f"осталось: {len(self.players)}"
            )

            if not self.players:
                self.set_waiting_state()

    def get_player(self, player_id: int) -> Optional[Player]:
        return self.players.get(player_id)

    # ----------------------------- Состояние раунда -----------------------------

    def has_team(self, team: str) -> bool:
        return any(player.team == team for player in self.players.values())

    def can_start_round(self) -> bool:
        return self.has_team("T") and self.has_team("CT")

    def try_start_round(self):
        if self.round.phase != "waiting":
            return

        if not self.can_start_round():
            return

        self.start_round()

    def start_round(self):
        self.round.phase = "playing"
        self.round.time_left = ROUND_TIME
        self.round.winner = None
        self.round_end_time = 0.0

        self.reset_bomb()
        self.respawn_all_players()

        logger.info("Раунд начался: есть игроки в обеих командах")

    def set_waiting_state(self):
        self.round.phase = "waiting"
        self.round.time_left = ROUND_TIME
        self.round.winner = None
        self.round_end_time = 0.0

        self.reset_bomb()

        logger.info("Лобби пустое: режим ожидания")

    def reset_bomb(self):
        self.bomb = Bomb()

    def respawn_all_players(self):
        for player in self.players.values():
            player.alive = True
            player.health = MAX_HEALTH
            player.ammo = MAX_AMMO
            player.reloading = False
            player.reload_timer = 0.0

            spawns = SPAWNS[player.team]
            player.x, player.y = random.choice(spawns)
            player.angle = random.uniform(0, 2 * math.pi)

    # ----------------------------- Основной цикл -----------------------------

    def update(self, dt: float):
        now = time.time()

        # Удаляем только реально отключившихся игроков.
        for player_id, player in list(self.players.items()):
            if now - player.last_action_time > AFK_DISCONNECT_TIMEOUT:
                logger.info(
                    f"Игрок {player.name} (ID {player_id}) отключён "
                    f"по таймауту {AFK_DISCONNECT_TIMEOUT} секунд"
                )
                self.remove_player(player_id)

        if not self.players:
            if self.round.phase != "waiting":
                self.set_waiting_state()

            return

        # Если есть только одна команда — ждём вторую.
        if not self.can_start_round():
            if self.round.phase != "waiting":
                self.set_waiting_state()

            return

        # Если раунд ещё не начался, но обе команды есть — начинаем.
        if self.round.phase == "waiting":
            self.start_round()
            return

        # Обновление раунда.
        if self.round.phase == "playing":
            self.round.time_left -= dt

            if self.round.time_left <= 0:
                self.round.time_left = 0

                if self.bomb.status == "planted":
                    self.end_round("T")
                else:
                    self.end_round("CT")

        # Обновление бомбы.
        if self.bomb.status == "planted":
            self.bomb.timer -= dt

            if self.bomb.timer <= 0:
                self.bomb.timer = 0
                self.bomb.status = "exploded"
                self.end_round("T")

            if self.bomb.defusing:
                self.bomb.defuse_timer -= dt

                if self.bomb.defuse_timer <= 0:
                    self.bomb.status = "defused"
                    self.bomb.defusing = False
                    self.end_round("CT")

        # Обновление игроков.
        for player in self.players.values():
            if not player.alive:
                continue

            inputs = player.inputs
            player.paused = inputs.get("paused", False)

            if player.paused:
                continue

            self.update_player(player, dt, now)

        self.check_round_end()

        # Авторесет раунда через задержку.
        if self.round.phase == "ended":
            if self.round_end_time == 0:
                self.round_end_time = time.time()
            elif time.time() - self.round_end_time > ROUND_END_DELAY:
                logger.info("Автоматический ресет раунда")
                self.reset_round()

    def update_player(self, player: Player, dt: float, now: float):
        inputs = player.inputs

        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt

            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo

        # Поворот.
        mouse_dx = inputs.get("mouse_dx", 0.0)

        if mouse_dx != 0:
            player.angle += mouse_dx * 2.0 * dt * 10
            player.angle %= 2 * math.pi

        # Движение.
        dx, dy = 0.0, 0.0

        if inputs.get("forward"):
            dx += math.cos(player.angle)
            dy += math.sin(player.angle)

        if inputs.get("backward"):
            dx -= math.cos(player.angle)
            dy -= math.sin(player.angle)

        if inputs.get("left"):
            dx += math.cos(player.angle - math.pi / 2)
            dy += math.sin(player.angle - math.pi / 2)

        if inputs.get("right"):
            dx += math.cos(player.angle + math.pi / 2)
            dy += math.sin(player.angle + math.pi / 2)

        length = math.hypot(dx, dy)

        if length > 0:
            dx /= length
            dy /= length

            new_x = player.x + dx * PLAYER_SPEED * dt
            new_y = player.y + dy * PLAYER_SPEED * dt

            if not is_wall(new_x, player.y) and not self.collides_with_players(
                new_x, player.y, player.id
            ):
                player.x = new_x

            if not is_wall(player.x, new_y) and not self.collides_with_players(
                player.x, new_y, player.id
            ):
                player.y = new_y

        # Стрельба.
        if (
            inputs.get("shoot")
            and not player.reloading
            and player.ammo > 0
            and now - player.last_shot_time >= SHOT_COOLDOWN
        ):
            player.last_shot_time = now
            player.ammo -= 1
            self.process_shot(player)

        # Установка бомбы.
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if distance(player.x, player.y, site_x, site_y) < 1.0:
                    self.plant_bomb(player.id, site_x, site_y)
                    break

        # Обезвреживание.
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and player.alive
        ):
            if not self.bomb.defusing:
                if distance(player.x, player.y, self.bomb.x, self.bomb.y) < 1.0:
                    self.bomb.defusing = True
                    self.bomb.defuser_id = player.id
                    self.bomb.defuse_timer = BOMB_DEFUSE_TIME

        # Перезарядка.
        if (
            inputs.get("reload")
            and not player.reloading
            and player.ammo < player.max_ammo
        ):
            player.reloading = True
            player.reload_timer = RELOAD_TIME

    # ----------------------------- Бой -----------------------------

    def collides_with_players(self, x: float, y: float, exclude_id: int) -> bool:
        for player_id, player in self.players.items():
            if player_id == exclude_id or not player.alive:
                continue

            if distance(x, y, player.x, player.y) < 0.6:
                return True

        return False

    def process_shot(self, shooter: Player):
        max_dist = MAX_DEPTH
        half_fov = math.radians(35)

        hit_player = None
        hit_distance = max_dist
        hit_head = False

        for player_id, target in self.players.items():
            if player_id == shooter.id or not target.alive:
                continue

            dist = distance(shooter.x, shooter.y, target.x, target.y)

            if dist > max_dist:
                continue

            angle_to_target = math.atan2(
                target.y - shooter.y,
                target.x - shooter.x
            )

            diff = angle_to_target - shooter.angle
            diff = (diff + math.pi) % (2 * math.pi) - math.pi

            if abs(diff) > half_fov:
                continue

            # Проверка стены пока отключена, как в предыдущей версии.
            # wall_dist = self.cast_ray(shooter.x, shooter.y, shooter.angle)
            #
            # if wall_dist < dist:
            #     continue

            if self.line_circle_intersect(
                shooter.x,
                shooter.y,
                shooter.x + math.cos(shooter.angle) * dist,
                shooter.y + math.sin(shooter.angle) * dist,
                target.x,
                target.y,
                PLAYER_RADIUS
            ):
                if dist < hit_distance:
                    hit_distance = dist
                    hit_player = target
                    hit_head = False

            head_x = target.x + math.cos(target.angle) * 0.15
            head_y = target.y + math.sin(target.angle) * 0.15

            if self.line_circle_intersect(
                shooter.x,
                shooter.y,
                shooter.x + math.cos(shooter.angle) * dist,
                shooter.y + math.sin(shooter.angle) * dist,
                head_x,
                head_y,
                HEAD_RADIUS
            ):
                dist_to_head = distance(shooter.x, shooter.y, head_x, head_y)

                if dist_to_head < hit_distance:
                    hit_distance = dist_to_head
                    hit_player = target
                    hit_head = True

        if hit_player:
            damage = HEAD_DAMAGE if hit_head else BODY_DAMAGE
            hit_player.health -= damage

            logger.info(
                f"ПОПАДАНИЕ: {shooter.name} -> {hit_player.name}, "
                f"урон {damage}, HP цели {hit_player.health}"
            )

            if hit_player.health <= 0:
                hit_player.health = 0
                hit_player.alive = False
                hit_player.deaths += 1
                shooter.kills += 1

                event_text = (
                    f"{shooter.name} killed {hit_player.name} "
                    f"({'headshot' if hit_head else 'bodyshot'})"
                )

                shooter.events.append(event_text)
                hit_player.events.append(event_text)

                logger.info(f"Событие: {event_text}")
        else:
            logger.info(f"Выстрел {shooter.name}: никто не попал")

    def line_circle_intersect(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        cx: float,
        cy: float,
        r: float
    ) -> bool:
        dx = x2 - x1
        dy = y2 - y1
        fx = x1 - cx
        fy = y1 - cy

        a = dx * dx + dy * dy
        b = 2 * (fx * dx + fy * dy)
        c = fx * fx + fy * fy - r * r

        disc = b * b - 4 * a * c

        if disc < 0:
            return False

        disc = math.sqrt(disc)

        t1 = (-b - disc) / (2 * a)
        t2 = (-b + disc) / (2 * a)

        return (0 <= t1 <= 1) or (0 <= t2 <= 1)

    def cast_ray(self, x: float, y: float, angle: float) -> float:
        sin_a = math.sin(angle)
        cos_a = math.cos(angle)

        step_x = 1 if cos_a >= 0 else -1
        step_y = 1 if sin_a >= 0 else -1

        if cos_a != 0:
            delta_dist_x = abs(1 / cos_a)

            if cos_a > 0:
                dist_x = (math.floor(x) + 1 - x) * delta_dist_x
            else:
                dist_x = (x - math.floor(x)) * delta_dist_x
        else:
            delta_dist_x = float("inf")
            dist_x = float("inf")

        if sin_a != 0:
            delta_dist_y = abs(1 / sin_a)

            if sin_a > 0:
                dist_y = (math.floor(y) + 1 - y) * delta_dist_y
            else:
                dist_y = (y - math.floor(y)) * delta_dist_y
        else:
            delta_dist_y = float("inf")
            dist_y = float("inf")

        cur_x, cur_y = x, y

        for _ in range(MAX_DEPTH * 2):
            if dist_x < dist_y:
                dist_x += delta_dist_x
                cur_x += step_x * delta_dist_x
            else:
                dist_y += delta_dist_y
                cur_y += step_y * delta_dist_y

            mx = int(math.floor(cur_x))
            my = int(math.floor(cur_y))

            if mx < 0 or my < 0 or mx >= MAP_WIDTH or my >= MAP_HEIGHT:
                return MAX_DEPTH

            if MAP[my][mx] == "1":
                return distance(x, y, cur_x, cur_y)

        return MAX_DEPTH

    # ----------------------------- Бомба -----------------------------

    def plant_bomb(self, player_id: int, site_x: float, site_y: float):
        if self.bomb.status != "none":
            return

        self.bomb.status = "planted"
        self.bomb.x = site_x
        self.bomb.y = site_y
        self.bomb.timer = BOMB_EXPLODE_TIME
        self.bomb.planter_id = player_id
        self.bomb.defusing = False
        self.bomb.defuser_id = None

        logger.info(
            f"Бомба установлена на ({site_x}, {site_y}) игроком {player_id}"
        )

    # ----------------------------- Раунды -----------------------------

    def end_round(self, winner: str):
        if self.round.phase == "ended":
            return

        self.round.phase = "ended"
        self.round.winner = winner
        self.round_end_time = 0.0

        if winner == "T":
            self.wins_T += 1
        elif winner == "CT":
            self.wins_CT += 1

        logger.info(
            f"Раунд окончен. Победитель: {winner}. "
            f"Счёт T {self.wins_T} : {self.wins_CT} CT"
        )

    def check_round_end(self):
        if self.round.phase != "playing":
            return

        # Не заканчиваем раунд, пока одной из команд физически нет.
        if not self.has_team("T") or not self.has_team("CT"):
            return

        alive_t = [
            player for player in self.players.values()
            if player.alive and player.team == "T"
        ]

        alive_ct = [
            player for player in self.players.values()
            if player.alive and player.team == "CT"
        ]

        if not alive_t:
            self.end_round("CT")
        elif not alive_ct:
            self.end_round("T")

    def reset_round(self):
        if not self.players:
            self.set_waiting_state()
            return

        if not self.can_start_round():
            self.set_waiting_state()
            return

        self.start_round()

    # ----------------------------- Состояние для клиента -----------------------------

    def get_state(self, player_id: int) -> dict:
        player = self.get_player(player_id)

        if not player:
            return {}

        others = [
            other.to_dict()
            for other_id, other in self.players.items()
            if other_id != player_id
        ]

        # События выдаём только этому игроку и очищаем его личную очередь.
        events = list(player.events)
        player.events.clear()

        return {
            "player": player.to_dict(),
            "players": others,
            "bomb": self.bomb.to_dict(),
            "round": self.round.to_dict(),
            "wins_T": self.wins_T,
            "wins_CT": self.wins_CT,
            "events": events
        }

    def get_stats(self) -> dict:
        return {
            "total_players": len(self.players),
            "alive_players": sum(
                1 for player in self.players.values() if player.alive
            ),
            "round_phase": self.round.phase,
            "round_time_left": self.round.time_left,
            "bomb_status": self.bomb.status,
            "wins_T": self.wins_T,
            "wins_CT": self.wins_CT
        }
