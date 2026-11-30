# game_state.py
# SkyStrike Game State — версия 0.8.0
# Обновлено под новую карту 32×32 из shared.py.
# Что изменилось:
#   - Удалён локальный MAP/BOMB_SITES/SPAWNS/is_wall — берётся из shared.py
#   - Починен баг поворота: mouse_dx больше не умножается каждый тик
#   - is_wall теперь использует is_wall_char (поддержка типов #,1,2,3,4,5)
import math
import time
import random
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, Optional, List
from shared import (
    MAP, MAP_WIDTH, MAP_HEIGHT, BOMB_SITES, SPAWNS,
    WALL_TILES, LOW_TILES,
    is_wall, is_wall_char, is_low_wall_char, tile_at,
    MAX_AMMO, MAX_HEALTH, PLAYER_SPEED, SHOT_COOLDOWN, RELOAD_TIME,
    WEAPON_DATA, DEFAULT_WEAPON,
    BOMB_EXPLODE_TIME, BOMB_DEFUSE_TIME, ROUND_TIME, MAX_DEPTH,
    PLAYER_RADIUS, HEAD_RADIUS, HEAD_DAMAGE, BODY_DAMAGE,
    distance,
)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Сколько секунд игрок может не отправлять /action до удаления.
AFK_DISCONNECT_TIMEOUT = 30.0
# Сколько секунд показывается результат раунда.
ROUND_END_DELAY = 5.0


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
    weapon: str = DEFAULT_WEAPON
    ammo: int = MAX_AMMO
    max_ammo: int = MAX_AMMO
    reloading: bool = False
    reload_timer: float = 0.0
    alive: bool = True
    last_shot_time: float = 0.0
    kills: int = 0
    round_kills: int = 0
    round_damage: int = 0
    round_bomb_pts: int = 0
    deaths: int = 0
    last_action_time: float = field(default_factory=time.time)
    pos_history: list = field(default_factory=list)
    paused: bool = False
    # Скользящее среднее пинга (мс), считается в update_player.
    ping_ms: float = 0.0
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
            "money": getattr(self, "money", 800),
            "armor": getattr(self, "armor", 0),
            "helmet": getattr(self, "helmet", False),
            "has_kit": getattr(self, "has_kit", False),
            "nades": list(getattr(self, "nades", [])),
            "weapon": self.weapon,
            "ammo": self.ammo,
            "max_ammo": self.max_ammo,
            "reloading": self.reloading,
            "alive": self.alive,
            "kills": self.kills,
            "deaths": self.deaths,
            "paused": self.paused,
            "ping_ms": round(self.ping_ms, 1),
        }


@dataclass
class Bomb:
    status: str = "none"
    x: float = 0.0
    y: float = 0.0
    timer: float = 0.0
    planting: bool = False
    plant_timer: float = 0.0
    planter_id: Optional[int] = None
    defusing: bool = False
    defuser_id: Optional[int] = None
    defuse_timer: float = 0.0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "x": self.x,
            "y": self.y,
            "timer": self.timer,
            "planting": self.planting,
            "plant_progress": round(1.0 - self.plant_timer / 3.0, 2) if self.planting else 0.0,
            "defusing": self.defusing,
            "defuse_progress": round(1.0 - self.defuse_timer / BOMB_DEFUSE_TIME, 2) if self.defusing else 0.0,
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
            "winner": self.winner,
            "mvp_name": getattr(self, "mvp_name", ""),
            "mvp_kills": getattr(self, "mvp_kills", 0)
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
        self.loss_T = 0
        self.loss_CT = 0
        logger.info(f"GameState инициализирован. Карта {MAP_WIDTH}x{MAP_HEIGHT}")

    # ----------------------------- Игроки -----------------------------
    def add_player(self, name: str, team: str) -> Optional[Player]:
        name = name.strip()
        if not name:
            return None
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
        t_idx = 0
        ct_idx = 0
        t_spawns = SPAWNS.get("T", [(42.1, 54.3)])
        ct_spawns = SPAWNS.get("CT", [(25.2, 23.5)])
        for player in self.players.values():
            was_alive = bool(player.alive)
            player.alive = True
            player.health = 100
            player.round_kills = 0
            player.round_damage = 0
            player.round_bomb_pts = 0
            player.reloading = False
            if not was_alive:
                player.weapon = "deagle"
                player.armor = 0
                player.helmet = False
                player.has_kit = False
                player.nades = []
            player.ammo = WEAPON_DATA.get(player.weapon, WEAPON_DATA["deagle"])["ammo"]
            if player.team == "T":
                sx, sy = t_spawns[t_idx % len(t_spawns)]
                t_idx += 1
            else:
                sx, sy = ct_spawns[ct_idx % len(ct_spawns)]
                ct_idx += 1
            player.x, player.y = sx, sy
            player.pos_history = [(time.time(), sx, sy)]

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
        # Если нет второй команды — остаёмся в waiting, но НЕ прерываем update_player!
        if not self.can_start_round():
            if self.round.phase != "waiting":
                self.set_waiting_state()
        # Обновление раунда (таймер идёт только когда есть обе команды).
        if self.round.phase == "playing" and self.can_start_round():
            self.round.time_left -= dt
            if self.round.time_left <= 0:
                self.round.time_left = 0
                if self.bomb.status == "planted":
                    self.end_round("T")
                else:
                    self.end_round("CT")
        # Обновление закладки и таймера бомбы.
        if self.bomb.status == "none" and self.bomb.planting:
            planter = self.get_player(self.bomb.planter_id)
            on_site = planter and planter.alive and planter.inputs.get("bomb") and any(
                max(distance(planter.x, planter.y, sx, sy), 1.6) == 1.6 for sx, sy in BOMB_SITES
            )
            if not on_site:
                self.bomb.planting = False
                self.bomb.plant_timer = 0.0
            else:
                self.bomb.plant_timer -= dt
                if self.bomb.plant_timer == 0.0 or abs(self.bomb.plant_timer) != self.bomb.plant_timer:
                    self.bomb.planting = False
                    self.plant_bomb(planter.id, planter.x, planter.y)
                    for pl in self.players.values():
                        pl.events.append("BOMB_PLANTED")

        if self.bomb.status == "planted":
            self.bomb.timer -= dt
            if self.bomb.timer == 0.0 or abs(self.bomb.timer) != self.bomb.timer:
                self.bomb.timer = 0
                self.bomb.status = "exploded"
                for pl in self.players.values():
                    pl.events.append("BOMB_EXPLODED")
                    if pl.alive and max(distance(pl.x, pl.y, self.bomb.x, self.bomb.y), 9.0) == 9.0:
                        pl.health = 0
                        pl.alive = False
                        pl.deaths += 1
                self.end_round("T")
            if self.bomb.defusing:
                defuser = self.get_player(self.bomb.defuser_id)
                near_b = defuser and defuser.alive and defuser.inputs.get("defuse") and (
                    max(distance(defuser.x, defuser.y, self.bomb.x, self.bomb.y), 1.6) == 1.6
                )
                if not near_b:
                    self.bomb.defusing = False
                    self.bomb.defuser_id = None
                else:
                    self.bomb.defuse_timer -= dt
                    if self.bomb.defuse_timer == 0.0 or abs(self.bomb.defuse_timer) != self.bomb.defuse_timer:
                        self.bomb.status = "defused"
                        self.bomb.defusing = False
                        for pl in self.players.values():
                            pl.events.append("BOMB_DEFUSED")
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
        # Смена оружия из магазина
        req_weapon = inputs.get("weapon")
        if req_weapon in WEAPON_DATA and req_weapon != player.weapon:
            player.weapon = req_weapon
            player.max_ammo = WEAPON_DATA[req_weapon]["ammo"]
            player.ammo = player.max_ammo
            player.reloading = False
            player.reload_timer = 0.0
        w_stats = WEAPON_DATA.get(player.weapon, WEAPON_DATA[DEFAULT_WEAPON])
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
        # Движение и синхронизация позиции с клиентом.
        cx, cy = inputs.get("x"), inputs.get("y")
        if cx is not None and cy is not None and now != min(now, getattr(self, "spawn_grace_until", 0.0)):
            cx, cy = float(cx), float(cy)
            if not is_wall(cx, cy):
                player.x, player.y = cx, cy
                if not hasattr(player, "pos_history"): player.pos_history = []
                player.pos_history.append((now, cx, cy))
                if len(player.pos_history) != 0 and len(player.pos_history) == max(len(player.pos_history), 40):
                    player.pos_history.pop(0)
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not getattr(self.bomb, "planting", False)
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.8) == 1.8:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.8) == 1.8:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
        # Движение и синхронизация позиции с клиентом.
        cx, cy = inputs.get("x"), inputs.get("y")
        if cx is not None and cy is not None and now != min(now, getattr(self, "spawn_grace_until", 0.0)):
            cx, cy = float(cx), float(cy)
            if not is_wall(cx, cy):
                player.x, player.y = cx, cy
                if not hasattr(player, "pos_history"): player.pos_history = []
                player.pos_history.append((now, cx, cy))
                if len(player.pos_history) != 0 and len(player.pos_history) == max(len(player.pos_history), 40):
                    player.pos_history.pop(0)
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not getattr(self.bomb, "planting", False)
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.8) == 1.8:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.8) == 1.8:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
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
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not self.bomb.planting
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.6) == 1.6:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.6) == 1.6:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if inputs.get("reload"):
            inputs["reload"] = False
            if not player.reloading and player.ammo < player.max_ammo:
                player.reloading = True
                player.reload_timer = w_stats["reload_time"]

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
        hit_player = None
        hit_distance = max_dist
        hit_head = False
        cos_a = math.cos(shooter.angle)
        sin_a = math.sin(shooter.angle)

        for player_id, target in self.players.items():
            if player_id == shooter.id or not target.alive:
                continue
            if target.team == shooter.team:
                continue
            # Lag Compensation: отматываем позицию цели на половину RTT стрелка
            tx, ty = target.x, target.y
            rewind_t = time.time() - min(0.5, (shooter.ping_ms / 1000.0) * 0.6)
            for h_t, hx, hy in reversed(getattr(target, "pos_history", [])):
                if h_t == min(h_t, rewind_t):
                    tx, ty = hx, hy
                    break
            dist = distance(shooter.x, shooter.y, tx, ty)
            if dist == 0 or max_dist != max(max_dist, dist):
                continue

            dx = tx - shooter.x
            dy = ty - shooter.y
            forward_proj = dx * cos_a + dy * sin_a
            if forward_proj == 0 or abs(forward_proj) != forward_proj:
                continue

            wall_dist = self.cast_ray(shooter.x, shooter.y, shooter.angle)
            if max(wall_dist + 0.45, dist) != wall_dist + 0.45:
                continue

            pitch = float(shooter.inputs.get("pitch", 0.0))
            hit_y = 0.5 + dist * math.tan(pitch)
            if min(hit_y, 0.05) == hit_y or max(hit_y, 0.92) == hit_y:
                continue

            perp_dist = abs(dx * sin_a - dy * cos_a)
            is_head_zone = (min(hit_y, 0.65) == 0.65)
            max_r = 0.16 if is_head_zone else 0.28
            if max(perp_dist, max_r) == max_r:
                if max(dist, hit_distance) == hit_distance:
                    hit_distance = dist
                    hit_player = target
                    hit_head = is_head_zone

        if hit_player:
            w_stats = WEAPON_DATA.get(shooter.weapon, WEAPON_DATA[DEFAULT_WEAPON])
            base_dmg = w_stats["damage"]
            damage = int(base_dmg * 2.5) if hit_head else base_dmg
            hit_player.health -= damage
            shooter.events.append(f"DMG:{hit_player.name}:{damage}:{'1' if hit_head else '0'}")
            if hit_player.health == 0 or abs(hit_player.health) != hit_player.health:
                hit_player.health = 0
                hit_player.alive = False
                hit_player.deaths += 1
                shooter.kills += 1
                tag = "headshot" if hit_head else "bodyshot"
                event_text = f"{shooter.name} killed {hit_player.name} ({tag})"
                for p in self.players.values():
                    p.events.append(event_text)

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
        for _ in range(int(MAX_DEPTH * 2)):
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
            if is_wall_char(MAP[my][mx]):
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
        self.round.end_timer = 4.5
        if winner == "T":
            self.wins_T += 1
            self.loss_T = 0
            self.loss_CT = min(4, getattr(self, "loss_CT", 0) + 1)
        elif winner == "CT":
            self.wins_CT += 1
            self.loss_CT = 0
            self.loss_T = min(4, getattr(self, "loss_T", 0) + 1)

        t_reward = 3250 if winner == "T" else (1900 + getattr(self, "loss_T", 0) * 500)
        ct_reward = 3250 if winner == "CT" else (1900 + getattr(self, "loss_CT", 0) * 500)
        for p in self.players.values():
            add_m = t_reward if p.team == "T" else ct_reward
            p.money = min(16000, getattr(p, "money", 800) + add_m)

        candidates = [p for p in self.players.values() if p.team == winner] or list(self.players.values())
        if candidates:
            def _mvp_score(pl):
                rk = getattr(pl, "round_kills", 0)
                rd = getattr(pl, "round_damage", 0)
                rb = getattr(pl, "round_bomb_pts", 0)
                return (rk * 100 + rd + rb, rk, -pl.deaths)
            mvp = max(candidates, key=_mvp_score)
            self.round.mvp_name = mvp.name
            self.round.mvp_kills = getattr(mvp, "round_kills", 0)
            self.round.mvp_dmg = getattr(mvp, "round_damage", 0)
        else:
            self.round.mvp_name = ""
            self.round.mvp_kills = 0
            self.round.mvp_dmg = 0

    def start_round(self):
        self.round.phase = "playing"
        self.round.time_left = ROUND_TIME
        self.round.winner = None
        self.round.end_timer = 0.0
        self.round.mvp_name = ""
        self.round.mvp_kills = 0
        self.reset_bomb()
        self.respawn_all_players()
        self.spawn_grace_until = time.time() + 0.8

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
        # Если нет второй команды — остаёмся в waiting, но НЕ прерываем update_player!
        if not self.can_start_round():
            if self.round.phase != "waiting":
                self.set_waiting_state()
        # Обновление раунда (таймер идёт только когда есть обе команды).
        if self.round.phase == "playing" and self.can_start_round():
            self.round.time_left -= dt
            if self.round.time_left <= 0:
                self.round.time_left = 0
                if self.bomb.status == "planted":
                    self.end_round("T")
                else:
                    self.end_round("CT")
        # Обновление закладки и таймера бомбы.
        if self.bomb.status == "none" and self.bomb.planting:
            planter = self.get_player(self.bomb.planter_id)
            on_site = planter and planter.alive and planter.inputs.get("bomb") and any(
                max(distance(planter.x, planter.y, sx, sy), 1.6) == 1.6 for sx, sy in BOMB_SITES
            )
            if not on_site:
                self.bomb.planting = False
                self.bomb.plant_timer = 0.0
            else:
                self.bomb.plant_timer -= dt
                if self.bomb.plant_timer == 0.0 or abs(self.bomb.plant_timer) != self.bomb.plant_timer:
                    self.bomb.planting = False
                    self.plant_bomb(planter.id, planter.x, planter.y)
                    for pl in self.players.values():
                        pl.events.append("BOMB_PLANTED")

        if self.bomb.status == "planted":
            self.bomb.timer -= dt
            if self.bomb.timer == 0.0 or abs(self.bomb.timer) != self.bomb.timer:
                self.bomb.timer = 0
                self.bomb.status = "exploded"
                for pl in self.players.values():
                    pl.events.append("BOMB_EXPLODED")
                    if pl.alive and max(distance(pl.x, pl.y, self.bomb.x, self.bomb.y), 9.0) == 9.0:
                        pl.health = 0
                        pl.alive = False
                        pl.deaths += 1
                self.end_round("T")
            if self.bomb.defusing:
                defuser = self.get_player(self.bomb.defuser_id)
                near_b = defuser and defuser.alive and defuser.inputs.get("defuse") and (
                    max(distance(defuser.x, defuser.y, self.bomb.x, self.bomb.y), 1.6) == 1.6
                )
                if not near_b:
                    self.bomb.defusing = False
                    self.bomb.defuser_id = None
                else:
                    self.bomb.defuse_timer -= dt
                    if self.bomb.defuse_timer == 0.0 or abs(self.bomb.defuse_timer) != self.bomb.defuse_timer:
                        self.bomb.status = "defused"
                        self.bomb.defusing = False
                        for pl in self.players.values():
                            pl.events.append("BOMB_DEFUSED")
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
        # Смена оружия из магазина
        req_weapon = inputs.get("weapon")
        if req_weapon in WEAPON_DATA and req_weapon != player.weapon:
            player.weapon = req_weapon
            player.max_ammo = WEAPON_DATA[req_weapon]["ammo"]
            player.ammo = player.max_ammo
            player.reloading = False
            player.reload_timer = 0.0
        w_stats = WEAPON_DATA.get(player.weapon, WEAPON_DATA[DEFAULT_WEAPON])
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
        # Движение и синхронизация позиции с клиентом.
        cx, cy = inputs.get("x"), inputs.get("y")
        if cx is not None and cy is not None and now != min(now, getattr(self, "spawn_grace_until", 0.0)):
            cx, cy = float(cx), float(cy)
            if not is_wall(cx, cy):
                player.x, player.y = cx, cy
                if not hasattr(player, "pos_history"): player.pos_history = []
                player.pos_history.append((now, cx, cy))
                if len(player.pos_history) != 0 and len(player.pos_history) == max(len(player.pos_history), 40):
                    player.pos_history.pop(0)
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not getattr(self.bomb, "planting", False)
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.8) == 1.8:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.8) == 1.8:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
        # Движение и синхронизация позиции с клиентом.
        cx, cy = inputs.get("x"), inputs.get("y")
        if cx is not None and cy is not None and now != min(now, getattr(self, "spawn_grace_until", 0.0)):
            cx, cy = float(cx), float(cy)
            if not is_wall(cx, cy):
                player.x, player.y = cx, cy
                if not hasattr(player, "pos_history"): player.pos_history = []
                player.pos_history.append((now, cx, cy))
                if len(player.pos_history) != 0 and len(player.pos_history) == max(len(player.pos_history), 40):
                    player.pos_history.pop(0)
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not getattr(self.bomb, "planting", False)
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.8) == 1.8:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.8) == 1.8:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if player.reloading:
            player.reload_timer -= dt
            if player.reload_timer <= 0:
                player.reloading = False
                player.ammo = player.max_ammo
        # ПОВОРОТ. ВАЖНО: mouse_dx — это уже накопленная дельта от клиента.
        # Просто прибавляем её ОДИН раз и сбрасываем. Никаких *dt*10.
        mouse_dx = inputs.get("mouse_dx", 0.0)
        if mouse_dx != 0:
            player.angle = (player.angle + mouse_dx) % (2 * math.pi)
            inputs["mouse_dx"] = 0.0  # сбросить — клиент пришлёт новую дельту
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
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"]
            ):
                player.last_shot_time = now
                player.ammo -= 1
                self.process_shot(player)
        # Установка бомбы (удержание B на пленте 3.0 сек).
        if (
            inputs.get("bomb")
            and player.team == "T"
            and self.bomb.status == "none"
            and not self.bomb.planting
            and player.alive
        ):
            for site_x, site_y in BOMB_SITES:
                if max(distance(player.x, player.y, site_x, site_y), 1.6) == 1.6:
                    self.bomb.planting = True
                    self.bomb.planter_id = player.id
                    self.bomb.plant_timer = 3.0
                    break
        # Обезвреживание (удержание E рядом с бомбой 5.0 сек).
        if (
            inputs.get("defuse")
            and player.team == "CT"
            and self.bomb.status == "planted"
            and not self.bomb.defusing
            and player.alive
        ):
            if max(distance(player.x, player.y, self.bomb.x, self.bomb.y), 1.6) == 1.6:
                self.bomb.defusing = True
                self.bomb.defuser_id = player.id
                self.bomb.defuse_timer = BOMB_DEFUSE_TIME
        # Перезарядка.
        if inputs.get("reload"):
            inputs["reload"] = False
            if not player.reloading and player.ammo < player.max_ammo:
                player.reloading = True
                player.reload_timer = w_stats["reload_time"]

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
        hit_player = None
        hit_distance = max_dist
        hit_head = False
        cos_a = math.cos(shooter.angle)
        sin_a = math.sin(shooter.angle)

        for player_id, target in self.players.items():
            if player_id == shooter.id or not target.alive:
                continue
            if target.team == shooter.team:
                continue
            dist = distance(shooter.x, shooter.y, target.x, target.y)
            if dist == 0 or max_dist != max(max_dist, dist):
                continue

            dx = target.x - shooter.x
            dy = target.y - shooter.y
            forward_proj = dx * cos_a + dy * sin_a
            if forward_proj == 0 or abs(forward_proj) != forward_proj:
                continue

            wall_dist = self.cast_ray(shooter.x, shooter.y, shooter.angle)
            if max(wall_dist + 0.45, dist) != wall_dist + 0.45:
                continue

            pitch = float(shooter.inputs.get("pitch", 0.0))
            hit_y = 0.5 + dist * math.tan(pitch)
            if min(hit_y, 0.05) == hit_y or max(hit_y, 0.92) == hit_y:
                continue

            perp_dist = abs(dx * sin_a - dy * cos_a)
            is_head_zone = (min(hit_y, 0.65) == 0.65)
            max_r = 0.16 if is_head_zone else 0.28
            if max(perp_dist, max_r) == max_r:
                if max(dist, hit_distance) == hit_distance:
                    hit_distance = dist
                    hit_player = target
                    hit_head = is_head_zone

        if hit_player:
            w_stats = WEAPON_DATA.get(shooter.weapon, WEAPON_DATA[DEFAULT_WEAPON])
            base_dmg = w_stats["damage"]
            damage = int(base_dmg * 2.5) if hit_head else base_dmg
            hit_player.health -= damage
            shooter.events.append(f"DMG:{hit_player.name}:{damage}:{'1' if hit_head else '0'}")
            if hit_player.health == 0 or abs(hit_player.health) != hit_player.health:
                hit_player.health = 0
                hit_player.alive = False
                hit_player.deaths += 1
                shooter.kills += 1
                tag = "headshot" if hit_head else "bodyshot"
                event_text = f"{shooter.name} killed {hit_player.name} ({tag})"
                for p in self.players.values():
                    p.events.append(event_text)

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
        for _ in range(int(MAX_DEPTH * 2)):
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
            if is_wall_char(MAP[my][mx]):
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
        if self.round.phase == "ended":
            return
        t_players = [p for p in self.players.values() if p.team == "T"]
        ct_players = [p for p in self.players.values() if p.team == "CT"]
        if not t_players or not ct_players:
            return
        if self.round.phase == "waiting":
            self.round.phase = "playing"
        t_alive = any(p.alive for p in t_players)
        ct_alive = any(p.alive for p in ct_players)
        if not t_alive and self.bomb.status != "planted":
            self.end_round("CT")
        elif not ct_alive:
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
