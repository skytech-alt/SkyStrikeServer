# mirage_3d.py — Точные координаты de_mirage и честная треугольная 3D-коллизия
import os, sys, math
import numpy as np

def _res_path(rel_path):
    base = getattr(sys, '_MEIPASS', os.path.abspath("."))
    return os.path.join(base, rel_path)

MAP_WIDTH = 64
MAP_HEIGHT = 64

BOMB_SITES = [(21.6, 36.9), (43.6, 20.6)]
BOMB_SITES_3D = [(21.6, 36.9, 0.0), (43.6, 20.6, 0.0)]

SPAWNS = {
    "T": [
        (42.1, 54.3), (41.3, 54.3), (42.9, 54.3),
        (42.1, 53.5), (41.3, 53.5), (42.9, 53.5),
    ],
    "CT": [
        (25.2, 23.5), (24.5, 23.5), (25.9, 23.5),
        (25.2, 22.8), (24.5, 22.8), (25.9, 22.8),
    ],
}

_FLOOR_GRID = {}
_WALL_TRIS_GRID = {}  # (gx, gz) -> list of (v0, v1, v2)

def _init_mesh_collision():
    npz_path = _res_path(os.path.join("assets", "mirage_baked", "geo.npz"))
    if not os.path.exists(npz_path):
        return
    data = np.load(npz_path)
    names = list(data["names"])
    for nm in names:
        arr = data[str(nm)]
        tris = arr[:, :3].reshape(-1, 3, 3)
        v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
        normals = np.cross(v1 - v0, v2 - v0)
        lens = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = np.divide(normals, np.maximum(lens, 1e-6))

        # Пол, лестницы и пологие спуски (ny > 0.35)
        floor_mask = normals[:, 1] > 0.35
        f_tris = tris[floor_mask]
        if len(f_tris) > 0:
            # Берём и центры, и вершины треугольников пола для точной высоты на больших плитах
            pts_list = [f_tris.mean(axis=1), f_tris[:, 0], f_tris[:, 1], f_tris[:, 2]]
            for pts_arr in pts_list:
                for cx, cy, cz in pts_arr:
                    key = (int(math.floor(cx * 2.0)), int(math.floor(cz * 2.0)))
                    lst = _FLOOR_GRID.setdefault(key, [])
                    if not any(abs(h - cy) < 0.05 for h in lst):
                        lst.append(float(cy))

        # Вертикальные и крутые стены (|ny| <= 0.35)
        wall_mask = np.abs(normals[:, 1]) <= 0.35
        w_tris = tris[wall_mask]
        if len(w_tris) > 0:
            w_min = w_tris.min(axis=1)
            w_max = w_tris.max(axis=1)
            for i in range(len(w_tris)):
                x1, y1, z1 = map(float, w_min[i])
                x2, y2, z2 = map(float, w_max[i])
                if y2 - y1 < 0.22:
                    continue
                tri_tuple = (
                    tuple(map(float, w_tris[i, 0])),
                    tuple(map(float, w_tris[i, 1])),
                    tuple(map(float, w_tris[i, 2])),
                )
                gx1, gx2 = int(math.floor(x1)), int(math.floor(x2))
                gz1, gz2 = int(math.floor(z1)), int(math.floor(z2))
                for gx in range(gx1, gx2 + 1):
                    for gz in range(gz1, gz2 + 1):
                        _WALL_TRIS_GRID.setdefault((gx, gz), []).append(tri_tuple)

_init_mesh_collision()

def get_floor_height_3d(x: float, y: float, z_feet: float = 0.0) -> float:
    if not _FLOOR_GRID:
        return 0.0
    gx, gz = int(math.floor(x * 2.0)), int(math.floor(y * 2.0))
    best_h = -5.0
    limit = z_feet + 0.32
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            for h in _FLOOR_GRID.get((gx + dx, gz + dz), ()):
                if h <= limit and h > best_h:
                    best_h = h
    return best_h if best_h > -4.5 else 0.0

def _ray_tri_hit(orig, d_vec, v0, v1, v2, max_t):
    # Алгоритм Мёллера — Трумбора для точного пересечения с 3D-треугольником
    e1 = (v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2])
    e2 = (v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2])
    h = (
        d_vec[1] * e2[2] - d_vec[2] * e2[1],
        d_vec[2] * e2[0] - d_vec[0] * e2[2],
        d_vec[0] * e2[1] - d_vec[1] * e2[0],
    )
    a = e1[0] * h[0] + e1[1] * h[1] + e1[2] * h[2]
    if -1e-6 < a < 1e-6:
        return False
    f = 1.0 / a
    s = (orig[0] - v0[0], orig[1] - v0[1], orig[2] - v0[2])
    u = f * (s[0] * h[0] + s[1] * h[1] + s[2] * h[2])
    if u < 0.0 or u > 1.0:
        return False
    q = (
        s[1] * e1[2] - s[2] * e1[1],
        s[2] * e1[0] - s[0] * e1[2],
        s[0] * e1[1] - s[1] * e1[0],
    )
    v = f * (d_vec[0] * q[0] + d_vec[1] * q[1] + d_vec[2] * q[2])
    if v < 0.0 or u + v > 1.0:
        return False
    t = f * (e2[0] * q[0] + e2[1] * q[1] + e2[2] * q[2])
    return 0.0 <= t <= max_t

def is_blocked_3d_world(x: float, y: float, z_feet: float = 0.0, crouching: bool = False, radius: float = 0.16) -> bool:
    if not _WALL_TRIS_GRID:
        return False
    gx, gz = int(math.floor(x)), int(math.floor(y))
    # Проверяем 4 горизонтальных луча от центра игрока (вперёд/назад/влево/вправо на radius)
    # на уровне колен (z_feet + 0.24) и на уровне плеч (z_feet + 0.30 если в присяде, иначе 0.52)
    h_levels = (z_feet + 0.24,) if crouching else (z_feet + 0.24, z_feet + 0.50)
    dirs = ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0))

    checked = set()
    for dgx in (-1, 0, 1):
        for dgz in (-1, 0, 1):
            for tri in _WALL_TRIS_GRID.get((gx + dgx, gz + dgz), ()):
                tid = id(tri)
                if tid in checked:
                    continue
                checked.add(tid)
                v0, v1, v2 = tri
                for hy in h_levels:
                    orig = (x, hy, y)
                    for d_vec in dirs:
                        if _ray_tri_hit(orig, d_vec, v0, v1, v2, radius):
                            return True
    return False

SPAWNS_3D = {
    "T": [(x, y, get_floor_height_3d(x, y, 2.0)) for x, y in SPAWNS["T"]],
    "CT": [(x, y, get_floor_height_3d(x, y, 2.0)) for x, y in SPAWNS["CT"]],
}
