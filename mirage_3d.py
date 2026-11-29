# mirage_3d.py — 3D-физика и коллизии по реальной геометрии de_mirage (.glb)
import os, sys, math
import numpy as np

def _res_path(rel_path):
    base = getattr(sys, '_MEIPASS', os.path.abspath("."))
    return os.path.join(base, rel_path)

MAP_WIDTH = 64
MAP_HEIGHT = 64
BOMB_SITES = [(22.0, 18.0), (44.0, 22.0)]
BOMB_SITES_3D = [(22.0, 18.0, 0.0), (44.0, 22.0, 0.0)]
SPAWNS = {
    "T": [(14.0, 44.0), (15.5, 44.0), (17.0, 44.0), (14.0, 45.5)],
    "CT": [(33.0, 14.0), (34.5, 14.0), (36.0, 14.0), (33.0, 15.5)],
}
SPAWNS_3D = {
    "T": [(x, y, 0.0) for x, y in SPAWNS["T"]],
    "CT": [(x, y, 0.0) for x, y in SPAWNS["CT"]],
}

_FLOOR_GRID = {}  # (gx, gz) -> sorted list of surface Y heights
_WALL_GRID = {}   # (gx, gz) -> list of (min_x, max_x, min_y, max_y, min_z, max_z)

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

        # Треугольники пола и лестниц (нормаль смотрит вверх: ny > 0.45)
        floor_mask = normals[:, 1] > 0.45
        f_tris = tris[floor_mask]
        if len(f_tris) > 0:
            centers = f_tris.mean(axis=1)
            for cx, cy, cz in centers:
                key = (int(math.floor(cx * 2.0)), int(math.floor(cz * 2.0)))
                lst = _FLOOR_GRID.setdefault(key, [])
                if not any(abs(h - cy) < 0.08 for h in lst):
                    lst.append(float(cy))

        # Вертикальные стены (|ny| <= 0.45)
        wall_mask = np.abs(normals[:, 1]) <= 0.45
        w_tris = tris[wall_mask]
        if len(w_tris) > 0:
            w_min = w_tris.min(axis=1)
            w_max = w_tris.max(axis=1)
            for i in range(len(w_tris)):
                x1, y1, z1 = w_min[i]
                x2, y2, z2 = w_max[i]
                if y2 - y1 < 0.22:
                    continue
                gx1, gx2 = int(math.floor(x1)), int(math.floor(x2))
                gz1, gz2 = int(math.floor(z1)), int(math.floor(z2))
                for gx in range(gx1, gx2 + 1):
                    for gz in range(gz1, gz2 + 1):
                        _WALL_GRID.setdefault((gx, gz), []).append((float(x1), float(x2), float(y1), float(y2), float(z1), float(z2)))

_init_mesh_collision()

def get_floor_height_3d(x: float, y: float, z_feet: float = 0.0) -> float:
    if not _FLOOR_GRID:
        return 0.0
    gx, gz = int(math.floor(x * 2.0)), int(math.floor(y * 2.0))
    best_h = -5.0
    limit = z_feet + 0.28
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            for h in _FLOOR_GRID.get((gx + dx, gz + dz), ()):
                if h <= limit and h > best_h:
                    best_h = h
    return best_h if best_h > -4.5 else 0.0

def is_blocked_3d_world(x: float, y: float, z_feet: float = 0.0, crouching: bool = False, radius: float = 0.22) -> bool:
    if not _WALL_GRID:
        return False
    player_h = 0.46 if crouching else 0.84
    y_lo = z_feet + 0.22
    y_hi = z_feet + player_h
    gx, gz = int(math.floor(x)), int(math.floor(y))
    for bx1, by1, bz1, bx2, by2, bz2 in _WALL_GRID.get((gx, gz), ()):
        if x + radius > bx1 and x - radius < bx2 and y + radius > bz1 and y - radius < bz2:
            if y_hi > by1 and y_lo < by2:
                return True
    return False
