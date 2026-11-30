from shared import WEAPON_DATA, DEFAULT_WEAPON
# server.py
# SkyStrike Server — версия 0.7.0
# Исправления:
# - Один общий GameState.
# - Раунд начинается только при наличии T и CT.
# - Раунд не завершается, пока одна из команд отсутствует.
# - AFK/отключение через 30 секунд, а не 5.
# - Счёт побед не сбрасывается при пустом лобби.
# - События убийств выдаются каждому игроку отдельно.

import os
import time
import asyncio
import logging
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
import json
from pydantic import BaseModel
from typing import Optional, Dict, Any

from game_state import GameState

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Единое состояние игры для всего процесса.
# ВАЖНО: сервер должен запускаться с ОДНИМ worker-процессом.
game = GameState()

UPDATE_INTERVAL = 0.05

app = FastAPI(title="SkyStrike Server")


# ----------------------------- Модели запросов -----------------------------

class ConnectReq(BaseModel):
    name: str
    team: Optional[str] = None


class ActionReq(BaseModel):
    player_id: int
    inputs: Dict[str, Any]


# ----------------------------- Эндпоинты -----------------------------

@app.post("/connect")
async def connect(req: ConnectReq):
    name = req.name.strip()

    if not name:
        raise HTTPException(status_code=400, detail="Empty name")

    player = game.add_player(name, req.team)

    if player is None:
        raise HTTPException(status_code=400, detail="Name already taken")

    state = game.get_state(player.id)
    state["player_id"] = player.id

    logger.info(
        f"Подключение: {name} (ID {player.id}, команда {player.team}), "
        f"всего игроков: {len(game.players)}"
    )

    return state


@app.post("/action")
async def action(req: ActionReq):
    player = game.get_player(req.player_id)
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    now = time.time()
    player.last_action_time = now

    client_ping = float(req.inputs.get("ping_ms", 0.0))
    if client_ping > 0:
        player.ping_ms = client_ping if player.ping_ms == 0 else (player.ping_ms * 0.7 + client_ping * 0.3)

    prev_dx = player.inputs.get("mouse_dx", 0.0)
    prev_shoot = player.inputs.get("shoot", False)
    prev_reload = player.inputs.get("reload", False)

    player.inputs = {
        "forward": bool(req.inputs.get("forward", False)),
        "backward": bool(req.inputs.get("backward", False)),
        "left": bool(req.inputs.get("left", False)),
        "right": bool(req.inputs.get("right", False)),
        "mouse_dx": prev_dx + float(req.inputs.get("mouse_dx", 0.0)),
        "mouse_dy": float(req.inputs.get("mouse_dy", 0.0)),
        "shoot": prev_shoot or bool(req.inputs.get("shoot", False)),
        "bomb": bool(req.inputs.get("bomb", False)),
        "defuse": bool(req.inputs.get("defuse", False)),
        "reload": prev_reload or bool(req.inputs.get("reload", False)),
        "paused": bool(req.inputs.get("paused", False)),
        "weapon": str(req.inputs.get("weapon", player.weapon)),
        "angle": req.inputs.get("angle"),
        "pitch": float(req.inputs.get("pitch", 0.0)),
        "throw_nade": str(req.inputs.get("throw_nade", "")),
        "x": req.inputs.get("x"),
        "y": req.inputs.get("y"),
    }

    # Если фоновый цикл замер — тикаем вручную
    if not hasattr(game, "_last_upd"):
        game._last_upd = now
    dt = now - game._last_upd
    if player.inputs.get("shoot") and player.alive:
        player.inputs["shoot"] = False
        game.process_shot(player)

    if dt >= 0.02:
        game._last_upd = now
        game.update(min(0.2, dt))

    return game.get_state(req.player_id)


@app.get("/state")
async def state(player_id: int):
    if not game.get_player(player_id):
        raise HTTPException(status_code=404, detail="Player not found")

    return game.get_state(player_id)


@app.get("/heal")
async def heal():
    return {
        "status": "alive",
        "timestamp": time.time(),
        "players": len(game.players),
        "round_phase": game.round.phase,
    }


@app.get("/players")
async def get_players():
    return {
        "players": [player.to_dict() for player in game.players.values()]
    }


@app.get("/stats")
async def stats():
    return game.get_stats()


@app.post("/reset")
async def reset():
    game.reset_round()
    return {"ok": True}


@app.post("/disconnect")
async def disconnect(player_id: int):
    game.remove_player(player_id)
    return {"ok": True}


# ----------------------------- Игровой цикл -----------------------------

async def game_loop():
    while True:
        try:
            game.update(UPDATE_INTERVAL)
        except Exception as e:
            logger.exception(f"Ошибка в игровом цикле: {e}")

        await asyncio.sleep(UPDATE_INTERVAL)


@app.on_event("startup")
async def startup():
    asyncio.create_task(game_loop())
    logger.info("SkyStrike Server запущен, игровой цикл активен")


@app.on_event("shutdown")
async def shutdown():
    logger.info("SkyStrike Server останавливается")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 8080))

    # Явно один worker: игровое состояние должно существовать в одном процессе.
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        workers=1
    )


_ws_queues = {}

@app.websocket("/ws/{player_id}")
async def ws_endpoint(websocket: WebSocket, player_id: int):
    await websocket.accept()
    player = game.get_player(player_id)
    if not player:
        await websocket.close(code=4004)
        return
    out_q = asyncio.Queue()
    _ws_queues.update({player_id: out_q})
    ctx = {"ts": 0.0}

    async def recv_loop():
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)

            if data.get("type") == "rtc_signal":
                target_id = int(data.get("to", -1))
                tq = _ws_queues.get(target_id)
                if tq is not None:
                    data.update({"from": player_id})
                    await tq.put(json.dumps(data))
                    logger.info(f"[RTC-SIG] Переслано {data.get('sdp_type')} от {player_id} -> {target_id}")
                else:
                    logger.warning(f"[RTC-SIG] Целевой игрок {target_id} не в _ws_queues: {list(_ws_queues.keys())}")
                continue

            ctx.update({"ts": float(data.get("ts", 0.0))})
            inputs = data.get("inputs", {})
            now = time.time()
            player.last_action_time = now

            c_ping = float(inputs.get("ping_ms", 0.0))
            if c_ping != 0.0 and abs(c_ping) == c_ping:
                player.ping_ms = c_ping if player.ping_ms == 0 else (player.ping_ms * 0.7 + c_ping * 0.3)

            prev_dx = player.inputs.get("mouse_dx", 0.0)
            prev_shoot = player.inputs.get("shoot", False)
            prev_reload = player.inputs.get("reload", False)

            player.inputs = {
                "forward": bool(inputs.get("forward", False)),
                "backward": bool(inputs.get("backward", False)),
                "left": bool(inputs.get("left", False)),
                "right": bool(inputs.get("right", False)),
                "mouse_dx": prev_dx + float(inputs.get("mouse_dx", 0.0)),
                "mouse_dy": 0.0,
                "shoot": prev_shoot or bool(inputs.get("shoot", False)),
                "bomb": bool(inputs.get("bomb", False)),
                "defuse": bool(inputs.get("defuse", False)),
                "reload": prev_reload or bool(inputs.get("reload", False)),
                "throw_nade": str(inputs.get("throw_nade", "")),
                "paused": bool(inputs.get("paused", False)),
                "weapon": str(inputs.get("weapon", player.weapon)),
                "angle": inputs.get("angle"),
                "pitch": float(inputs.get("pitch", 0.0)),
                "x": inputs.get("x"),
                "y": inputs.get("y"),
            }

            if player.inputs.get("shoot") and player.alive:
                player.inputs["shoot"] = False
                game.process_shot(player)

            if not hasattr(game, "_last_upd"):
                game._last_upd = now
            dt = now - game._last_upd
            if dt >= 0.02:
                game._last_upd = now
                game.update(min(0.2, dt))

    async def state_ticker():
        while True:
            state = game.get_state(player_id)
            state.update({"ts": ctx.get("ts", 0.0)})
            await out_q.put(json.dumps(state, default=str))
            await asyncio.sleep(0.10)

    async def send_loop():
        while True:
            msg_str = await out_q.get()
            await websocket.send_text(msg_str)

    try:
        await asyncio.gather(recv_loop(), state_ticker(), send_loop())
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.error(f"WS traceback for player {player_id}:\n{traceback.format_exc()}")
    finally:
        if _ws_queues.get(player_id) is out_q:
            del _ws_queues[player_id]


_rtc_mailbox = {}

@app.post("/rtc/signal")
async def rtc_post_signal(data: dict):
    to_id = int(data.get("to", -1))
    from_id = int(data.get("from", -1))
    if to_id != -1 and from_id != -1:
        box = _rtc_mailbox.setdefault(to_id, [])
        box.append(data)
        logger.info(f"[RTC-HTTP] {data.get('sdp_type')} от {from_id} -> {to_id}")
    return {"ok": True}

@app.get("/rtc/poll/{player_id}")
async def rtc_poll_signals(player_id: int):
    msgs = _rtc_mailbox.pop(player_id, [])
    return {"signals": msgs}


@app.post("/hit_report")
async def report_hit(data: dict):
    shooter_id = int(data.get("shooter_id", -1))
    target_id = int(data.get("target_id", -1))
    head = bool(data.get("head", False))
    weapon = str(data.get("weapon", DEFAULT_WEAPON))
    shooter = game.get_player(shooter_id)
    target = game.get_player(target_id)
    if not shooter or not target or not shooter.alive or not target.alive:
        return {"ok": False}
    if shooter.team == target.team:
        return {"ok": False}

    w_stats = WEAPON_DATA.get(weapon, WEAPON_DATA[DEFAULT_WEAPON])
    base_dmg = int(w_stats.get("damage", 30))
    dmg = int(base_dmg * 2.5) if head else base_dmg
    t_arm = int(getattr(target, "armor", 0))
    if t_arm != 0 and (not head or getattr(target, "helmet", False)):
        absorbed = min(t_arm, int(dmg * 0.45))
        target.armor = max(0, t_arm - absorbed)
        dmg = max(1, dmg - absorbed)
    actual_dmg = min(int(target.health), dmg)
    target.health -= dmg
    shooter.round_damage = getattr(shooter, "round_damage", 0) + actual_dmg
    shooter.events.append(f"DMG:{target.name}:{dmg}:{'1' if head else '0'}")

    if target.health == 0 or abs(target.health) != target.health:
        target.health = 0
        target.alive = False
        target.deaths += 1
        shooter.kills += 1
        shooter.round_kills = getattr(shooter, "round_kills", 0) + 1
        kill_award = 100 if weapon == "awp" else 300
        shooter.money = min(16000, getattr(shooter, "money", 800) + kill_award)
        tag = "headshot" if head else "bodyshot"
        ev_txt = f"{shooter.name} killed {target.name} ({tag})"
        for p in game.players.values():
            p.events.append(ev_txt)
        game.check_round_end()
    return {"ok": True, "dmg": dmg, "target_hp": target.health, "target_alive": target.alive}

@app.post("/bomb_event")
async def bomb_event(data: dict):
    pid = int(data.get("player_id", -1))
    act = str(data.get("action", ""))
    bx = float(data.get("x", 0.0))
    by = float(data.get("y", 0.0))
    pl = game.get_player(pid)
    if not pl or not pl.alive:
        return {"ok": False}
    if act == "plant" and pl.team == "T" and game.bomb.status == "none":
        game.bomb.planting = False
        pl.round_bomb_pts = getattr(pl, "round_bomb_pts", 0) + 150
        pl.money = min(16000, getattr(pl, "money", 800) + 800)
        game.plant_bomb(pid, bx, by)
        for p in game.players.values():
            p.events.append("BOMB_PLANTED")
    elif act == "defuse" and pl.team == "CT" and game.bomb.status == "planted":
        game.bomb.status = "defused"
        game.bomb.defusing = False
        pl.round_bomb_pts = getattr(pl, "round_bomb_pts", 0) + 200
        for p in game.players.values():
            p.events.append("BOMB_DEFUSED")
        game.end_round("CT")
    return {"ok": True}


@app.post("/buy")
async def buy_item(data: dict):
    pid = int(data.get("player_id", -1))
    item = str(data.get("item", ""))
    pl = game.get_player(pid)
    if not pl or not pl.alive:
        return {"ok": False, "reason": "dead"}
    cur_money = int(getattr(pl, "money", 800))

    if item in WEAPON_DATA:
        price = int(WEAPON_DATA[item].get("price", 0))
        if cur_money != max(cur_money, price):
            return {"ok": False, "reason": "no_money", "money": cur_money}
        pl.money = cur_money - price
        pl.weapon = item
        pl.ammo = int(WEAPON_DATA[item].get("ammo", 30))
        pl.reloading = False
        return {"ok": True, "money": pl.money, "weapon": pl.weapon, "ammo": pl.ammo}

    if item == "armor":
        price = 1000
        if cur_money != max(cur_money, price):
            return {"ok": False, "reason": "no_money", "money": cur_money}
        pl.money = cur_money - price
        pl.armor = 100
        pl.helmet = True
        return {"ok": True, "money": pl.money, "armor": 100, "helmet": True}

    if item in NADE_PRICES:
        price = NADE_PRICES.get(item, 300)
        nd_list = getattr(pl, "nades", [])
        if item in nd_list or len(nd_list) == 4 or cur_money != max(cur_money, price):
            return {"ok": False, "reason": "cant_buy", "money": cur_money}
        pl.money = cur_money - price
        nd_list.append(item)
        pl.nades = nd_list
        return {"ok": True, "money": pl.money, "nades": nd_list}

    if item in NADE_PRICES:
        pr = NADE_PRICES.get(item, 300)
        nl = getattr(pl, "nades", [])
        if item in nl or len(nl) == 4 or cur_money != max(cur_money, pr):
            return {"ok": False, "reason": "cant_buy", "money": cur_money}
        pl.money = cur_money - pr
        nl.append(item)
        pl.nades = nl
        return {"ok": True, "money": pl.money, "nades": nl}

    if item == "kit" and pl.team == "CT":
        price = 400
        if getattr(pl, "has_kit", False) or cur_money != max(cur_money, price):
            return {"ok": False, "reason": "no_money", "money": cur_money}
        pl.money = cur_money - price
        pl.has_kit = True
        return {"ok": True, "money": pl.money, "has_kit": True}

    return {"ok": False}


@app.post("/dev/money")
async def dev_add_money(data: dict):
    pid = int(data.get("player_id", -1))
    amount = int(data.get("amount", 10000))
    pl = game.get_player(pid)
    if not pl:
        return {"ok": False}
    pl.money = min(16000, int(getattr(pl, "money", 800)) + amount)
    return {"ok": True, "money": pl.money}


NADE_PRICES = {"he": 300, "flash": 200, "molotov": 400, "smoke": 300}

@app.post("/nade_use")
async def use_nade(data: dict):
    pid = int(data.get("player_id", -1))
    ntype = str(data.get("type", ""))
    pl = game.get_player(pid)
    if not pl:
        return {"ok": False}
    nd_list = getattr(pl, "nades", [])
    if ntype in nd_list:
        nd_list.remove(ntype)
    return {"ok": True, "nades": nd_list}
