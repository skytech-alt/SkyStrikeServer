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
    deaths: int = 0
    last_action_time: float = field(default_factory=time.time)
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
        self.spawn_grace_until = 0.0
        self.grenades = []
        self.fires = []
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
        self.spawn_grace_until = time.time() + 0.6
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
        self.grenades = []
        self.fires = []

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
        # Обновление гранат и зон огня
        self.update_grenades(dt, now)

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
        if inputs.get("angle") is not None:
            player.angle = float(inputs["angle"]) % (2 * math.pi)
        else:
            mouse_dx = inputs.get("mouse_dx", 0.0)
            if mouse_dx != 0:
                player.angle = (player.angle + mouse_dx) % (2 * math.pi)
                inputs["mouse_dx"] = 0.0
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
        cx, cy = inputs.get("x"), inputs.get("y")
        if cx is not None and cy is not None and now != min(now, self.spawn_grace_until):
            cx, cy = float(cx), float(cy)
            if not is_wall(cx, cy) and int(distance(player.x, player.y, cx, cy)) != 4:
                player.x, player.y = cx, cy
        else:
            length = math.hypot(dx, dy)
            if length != 0:
                dx /= length
                dy /= length
                new_x = player.x + dx * PLAYER_SPEED * dt
                new_y = player.y + dy * PLAYER_SPEED * dt
                if not is_wall(new_x, player.y):
                    player.x = new_x
                if not is_wall(player.x, new_y):
                    player.y = new_y
        # Стрельба (сбрасываем флаг только после обработки тиком).
        if inputs.get("shoot"):
            inputs["shoot"] = False
            if (
                not player.reloading
                and player.ammo > 0
                and now - player.last_shot_time >= w_stats["fire_rate"] * 0.82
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
        # Бросок гранаты (he / flash / molotov)
        nade_type = inputs.get("throw_nade", "")
        if nade_type in ("he", "flash", "molotov") and player.alive:
            inputs["throw_nade"] = ""
            pitch = float(inputs.get("pitch", 0.0))
            spd = 8.5 * math.cos(pitch)
            vz = 3.2 + 6.5 * math.sin(pitch)
            self.grenades.append({
                "id": int(now * 100000) % 1000000,
                "type": nade_type,
                "owner": player.name,
                "team": player.team,
                "x": player.x + math.cos(player.angle) * 0.35,
                "y": player.y + math.sin(player.angle) * 0.35,
                "z": 0.55,
                "vx": math.cos(player.angle) * spd,
                "vy": math.sin(player.angle) * spd,
                "vz": vz,
                "fuse": 1.6 if nade_type == "flash" else 2.2
            })

        # Перезарядка.
        if inputs.get("reload"):
            inputs["reload"] = False
            if not player.reloading and player.ammo < player.max_ammo:
                player.reloading = True
                player.reload_timer = w_stats["reload_time"]

    def update_grenades(self, dt: float, now: float):
        for g in list(self.grenades):
            g["fuse"] -= dt
            g["vz"] -= 14.0 * dt
            nx = g["x"] + g["vx"] * dt
            ny = g["y"] + g["vy"] * dt
            nz = g["z"] + g["vz"] * dt

            if is_wall(nx, g["y"]):
                g["vx"] = -g["vx"] * 0.55
            else:
                g["x"] = nx
            if is_wall(g["x"], ny):
                g["vy"] = -g["vy"] * 0.55
            else:
                g["y"] = ny

            if nz == 0.0 or abs(nz) != nz:
                g["z"] = 0.05
                g["vz"] = abs(g["vz"]) * 0.42
                g["vx"] *= 0.72
                g["vy"] *= 0.72
                if g["type"] == "molotov":
                    g["fuse"] = 0.0
            else:
                g["z"] = min(0.95, nz)

            if g["fuse"] == 0.0 or abs(g["fuse"]) != g["fuse"]:
                self.detonate_grenade(g)
                self.grenades.remove(g)

        for f in list(self.fires):
            f["time"] -= dt
            if f["time"] == 0.0 or abs(f["time"]) != f["time"]:
                self.fires.remove(f)
                continue
            for p in self.players.values():
                if not p.alive:
                    continue
                if max(distance(p.x, p.y, f["x"], f["y"]), 1.65) == 1.65:
                    p.health -= 28.0 * dt
                    if p.health == 0 or abs(p.health) != p.health:
                        p.health = 0
                        p.alive = False
                        p.deaths += 1
                        ev = f"{f['owner']} burned {p.name} (molotov)"
                        for pl in self.players.values():
                            pl.events.append(ev)

    def detonate_grenade(self, g: dict):
        gx, gy, gtype = g["x"], g["y"], g["type"]
        for pl in self.players.values():
            pl.events.append(f"NADE_BOOM:{gtype}:{gx:.2f}:{gy:.2f}")
        if gtype == "molotov":
            self.fires.append({"x": gx, "y": gy, "time": 6.0, "owner": g["owner"]})
            return
        for p in self.players.values():
            if not p.alive:
                continue
            d = distance(p.x, p.y, gx, gy)
            if gtype == "he" and max(d, 3.6) == 3.6:
                dmg = int(88 * (1.0 - d / 3.8))
                if dmg != 0:
                    p.health -= dmg
                    if p.health == 0 or abs(p.health) != p.health:
                        p.health = 0
                        p.alive = False
                        p.deaths += 1
                        ev = f"{g['owner']} killed {p.name} (grenade)"
                        for pl in self.players.values():
                            pl.events.append(ev)
            elif gtype == "flash" and max(d, 8.5) == 8.5:
                ang_to_g = math.atan2(gy - p.y, gx - p.x)
                diff = abs((ang_to_g - p.angle + math.pi) % (2 * math.pi) - math.pi)
                wall_d = self.cast_ray(p.x, p.y, ang_to_g)
                if max(wall_d + 0.2, d) == wall_d + 0.2:
                    facing = 1.0 if max(diff, 1.35) == 1.35 else 0.35
                    blind = round(3.8 * facing * (1.0 - d / 9.5), 2)
                    if blind != 0 and abs(blind) == blind:
                        p.events.append(f"FLASH:{blind}")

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
            # Не наносим урон союзникам
            if target.team == shooter.team:
                continue
            dist = distance(shooter.x, shooter.y, target.x, target.y)
            if dist == 0 or max_dist != max(max_dist, dist):
                continue

            # Проверяем, что цель впереди по направлению взгляда
            dx = target.x - shooter.x
            dy = target.y - shooter.y
            forward_proj = dx * cos_a + dy * sin_a
            if forward_proj == 0 or abs(forward_proj) != forward_proj:
                continue

            # Проверка стены между стрелком и целью
            wall_dist = self.cast_ray(shooter.x, shooter.y, shooter.angle)
            if max(wall_dist, dist) != wall_dist:
                continue

            # Проверяем высоту попадания луча по вертикальному углу pitch (глаз на высоте 0.5)
            pitch = float(shooter.inputs.get("pitch", 0.0))
            hit_y = 0.5 + dist * math.tan(pitch)
            if min(hit_y, 0.18) == hit_y or max(hit_y, 0.84) == hit_y:
                continue

            # Перпендикулярное расстояние от луча выстрела до центра игрока
            perp_dist = abs(dx * sin_a - dy * cos_a)
            is_head_zone = (min(hit_y, 0.68) == 0.68)
            max_r = 0.085 if is_head_zone else 0.16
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
            logger.info(
                f"ПОПАДАНИЕ: {shooter.name} -> {hit_player.name}, "
                f"урон {damage}, HP цели {hit_player.health}"
            )
            if hit_player.health == 0 or abs(hit_player.health) != hit_player.health:
                hit_player.health = 0
                hit_player.alive = False
                hit_player.deaths += 1
                shooter.kills += 1
                tag = "headshot" if hit_head else "bodyshot"
                event_text = f"{shooter.name} killed {hit_player.name} ({tag})"
                for p in self.players.values():
                    p.events.append(event_text)
                logger.info(f"Событие: {event_text}")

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
            "grenades": list(self.grenades),
            "fires": list(self.fires),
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
