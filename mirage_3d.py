# mirage_3d.py — Точная трассировка пола (без спотыканий и провалов) и 3D-коллизии стен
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

_FLOOR_TRIS_GRID = {}  # (gx, gz) -> list of (v0, v1, v2)
_WALL_TRIS_GRID = {}   # (gx, gz) -> list of (v0, v1, v2)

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

        # Треугольники пола и пандусов (ny > 0.45)
        floor_mask = normals[:, 1] > 0.45
        f_tris = tris[floor_mask]
        if len(f_tris) > 0:
            f_min = f_tris.min(axis=1)
            f_max = f_tris.max(axis=1)
            for i in range(len(f_tris)):
                x1, y1, z1 = map(float, f_min[i])
                x2, y2, z2 = map(float, f_max[i])
                if y1 > 2.2:
                    continue  # отсекаем крыши
                tri_t = (
                    tuple(map(float, f_tris[i, 0])),
                    tuple(map(float, f_tris[i, 1])),
                    tuple(map(float, f_tris[i, 2])),
                )
                gx1, gx2 = int(math.floor(x1)), int(math.floor(x2))
                gz1, gz2 = int(math.floor(z1)), int(math.floor(z2))
                for gx in range(gx1, gx2 + 1):
                    for gz in range(gz1, gz2 + 1):
                        _FLOOR_TRIS_GRID.setdefault((gx, gz), []).append(tri_t)

        # Вертикальные стены (|ny| <= 0.45)
        wall_mask = np.abs(normals[:, 1]) <= 0.45
        w_tris = tris[wall_mask]
        if len(w_tris) > 0:
            w_min = w_tris.min(axis=1)
            w_max = w_tris.max(axis=1)
            for i in range(len(w_tris)):
                x1, y1, z1 = map(float, w_min[i])
                x2, y2, z2 = map(float, w_max[i])
                if y2 - y1 < 0.22:
                    continue
                tri_t = (
                    tuple(map(float, w_tris[i, 0])),
                    tuple(map(float, w_tris[i, 1])),
                    tuple(map(float, w_tris[i, 2])),
                )
                gx1, gx2 = int(math.floor(x1)), int(math.floor(x2))
                gz1, gz2 = int(math.floor(z1)), int(math.floor(z2))
                for gx in range(gx1, gx2 + 1):
                    for gz in range(gz1, gz2 + 1):
                        _WALL_TRIS_GRID.setdefault((gx, gz), []).append(tri_t)

_init_mesh_collision()

def _floor_y_in_tri(x: float, z: float, v0, v1, v2):
    x0, y0, z0 = v0
    x1, y1, z1 = v1
    x2, y2, z2 = v2
    denom = (z1 - z2) * (x0 - x2) + (x2 - x1) * (z0 - z2)
    if -1e-6 < denom < 1e-6:
        return None
    w0 = ((z1 - z2) * (x - x2) + (x2 - x1) * (z - z2)) / denom
    if w0 < -0.02 or w0 > 1.02:
        return None
    w1 = ((z2 - z0) * (x - x2) + (x0 - x2) * (z - z2)) / denom
    if w1 < -0.02 or w1 > 1.02:
        return None
    w2 = 1.0 - w0 - w1
    if w2 < -0.02 or w2 > 1.02:
        return None
    return w0 * y0 + w1 * y1 + w2 * y2

def get_floor_height_3d(x: float, y: float, z_feet: float = 0.0) -> float:
    if not _FLOOR_TRIS_GRID:
        return 0.0
    gx, gz = int(math.floor(x)), int(math.floor(y))
    best_h = -5.0
    limit = z_feet + 0.22
    for dgx in (-1, 0, 1):
        for dgz in (-1, 0, 1):
            for v0, v1, v2 in _FLOOR_TRIS_GRID.get((gx + dgx, gz + dgz), ()):
                h = _floor_y_in_tri(x, y, v0, v1, v2)
                if h is not None and h <= limit and h > best_h:
                    best_h = h
    return best_h if best_h > -4.5 else -99.0

def _ray_tri_hit(orig, d_vec, v0, v1, v2, max_t):
    ox, oy, oz = orig
    dx, dy, dz = d_vec
    x0, y0, z0 = v0
    x1, y1, z1 = v1
    x2, y2, z2 = v2
    e1x, e1y, e1z = x1 - x0, y1 - y0, z1 - z0
    e2x, e2y, e2z = x2 - x0, y2 - y0, z2 - z0
    hx = dy * e2z - dz * e2y
    hy = dz * e2x - dx * e2z
    hz = dx * e2y - dy * e2x
    a = e1x * hx + e1y * hy + e1z * hz
    if -1e-6 < a < 1e-6:
        return False
    f = 1.0 / a
    sx, sy, sz = ox - x0, oy - y0, oz - z0
    u = f * (sx * hx + sy * hy + sz * hz)
    if u < 0.0 or u > 1.0:
        return False
    qx = sy * e1z - sz * e1y
    qy = sz * e1x - sx * e1z
    qz = sx * e1y - sy * e1x
    v = f * (dx * qx + dy * qy + dz * qz)
    if v < 0.0 or u + v > 1.0:
        return False
    t = f * (e2x * qx + e2y * qy + e2z * qz)
    return 0.0 <= t <= max_t

def is_blocked_3d_world(x: float, y: float, z_feet: float = 0.0, crouching: bool = False, radius: float = 0.16) -> bool:
    if not _WALL_TRIS_GRID:
        return False
    if z_feet > 2.15:
        return True
    # Если под новой точкой нет пола (край карты / пустота) — не пускаем туда игрока
    if get_floor_height_3d(x, y, z_feet + 0.5) < -4.0:
        return True

    gx, gz = int(math.floor(x)), int(math.floor(y))
    h_levels = (z_feet + 0.24, z_feet + 0.32) if crouching else (z_feet + 0.24, z_feet + 0.48)
    d45 = 0.7071
    dirs = (
        (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0),
        (d45, 0.0, d45), (-d45, 0.0, d45), (d45, 0.0, -d45), (-d45, 0.0, -d45),
    )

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
    "T": [(x, y, max(0.0, get_floor_height_3d(x, y, 2.0))) for x, y in SPAWNS["T"]],
    "CT": [(x, y, max(0.0, get_floor_height_3d(x, y, 2.0))) for x, y in SPAWNS["CT"]],
}
