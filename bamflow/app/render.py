"""Picture of a plate. The BambuStudio CLI cannot draw one without a display."""

import base64
import struct
import zlib

import numpy as np

SIZE = 512
OVERSAMPLING = 2
MARGIN = 0.06
CHUNK = 1_000_000  # pixels at once, limits the memory
AZIMUTH, ELEVATION = np.radians((-30, 35))
LIGHT = np.array((-0.35, 0.45, 0.82))  # right, up, to the viewer
GREY = (0x9E, 0x9E, 0x9E)


def plate_picture(plate: dict) -> dict[int, bytes]:
    """PNG files of a plate_mesh() by edge length: 512 and 128 pixels."""
    corners, colors = _triangles(plate)
    if not len(corners):
        raise ValueError("no geometry")
    sin_a, cos_a, sin_e, cos_e = np.sin(AZIMUTH), np.cos(AZIMUTH), np.sin(ELEVATION), np.cos(ELEVATION)
    view = np.array(((cos_a, sin_a, 0), (-sin_a * sin_e, cos_a * sin_e, cos_e), (sin_a * cos_e, -cos_a * cos_e, sin_e)))
    corners = corners @ view.T
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    normals *= np.where(normals[:, 2:] < 0, -1, 1)  # the winding is not reliable in all models
    shade = 0.35 + 0.65 * np.clip(normals @ LIGHT, 0, 1)

    pixels = SIZE * OVERSAMPLING
    low, high = corners.min(axis=(0, 1)), corners.max(axis=(0, 1))
    scale = pixels * (1 - 2 * MARGIN) / max(high[0] - low[0], high[1] - low[1], 1e-6)
    x = (corners[:, :, 0] - (low[0] + high[0]) / 2) * scale + pixels / 2
    y = ((low[1] + high[1]) / 2 - corners[:, :, 1]) * scale + pixels / 2
    front = _rasterize(x, y, corners[:, :, 2], pixels)

    image = np.zeros((pixels * pixels, 4), np.float32)
    hit = front >= 0
    image[hit, :3] = colors[front[hit]] * shade[front[hit], None]
    image[hit, 3] = 255
    image = image.reshape(pixels, pixels, 4)
    return {size: _png(_shrink(image, pixels // size)) for size in (SIZE, SIZE // 4)}


def _triangles(plate: dict) -> tuple[np.ndarray, np.ndarray]:
    meshes = [(np.frombuffer(base64.b64decode(m["v"]), np.float32).reshape(-1, 3),
               np.frombuffer(base64.b64decode(m["t"]), np.uint32).reshape(-1, 3)) for m in plate["meshes"]]
    corners, colors = [np.empty((0, 3, 3))], [np.empty((0, 3))]
    for part in plate["parts"]:
        vertices, triangles = meshes[part["mesh"]]
        matrix = np.array(part["matrix"], np.float64).reshape(4, 3)
        corners.append((vertices @ matrix[:3] + matrix[3])[triangles])
        code = part["color"].lstrip("#")[:6]
        colors.append(np.tile(tuple(bytes.fromhex(code)) if len(code) == 6 else GREY, (len(triangles), 1)))
    return np.concatenate(corners), np.concatenate(colors)


def _rasterize(x: np.ndarray, y: np.ndarray, z: np.ndarray, pixels: int) -> np.ndarray:
    """Index of the front triangle per pixel, -1 for none. Works on the covered span of each triangle row."""
    front = np.full(pixels * pixels, -1, np.int64)
    depth = np.full(pixels * pixels, -np.inf)
    area = (x[:, 1] - x[:, 0]) * (y[:, 2] - y[:, 0]) - (x[:, 2] - x[:, 0]) * (y[:, 1] - y[:, 0])
    top = np.ceil(y.min(axis=1) - 0.5).astype(int)
    rows = np.floor(y.max(axis=1) - 0.5).astype(int) - top + 1
    members = np.flatnonzero((rows > 0) & (np.abs(area) > 1e-9))
    for part in _chunks(rows[members]):
        t, offset = _expand(rows[members[part]])
        t = members[part][t]
        row = top[t] + offset
        # Barycentric coordinates along the row: value at x = 0 and slope.
        x0, y0, cy = x[t, 0], y[t, 0], row + 0.5 - y[t, 0]
        b_slope, c_slope = (y[t, 2] - y0) / area[t], -(y[t, 1] - y0) / area[t]
        b_start = -(x[t, 2] - x0) * cy / area[t] - x0 * b_slope
        c_start = (x[t, 1] - x0) * cy / area[t] - x0 * c_slope
        first, last = x[t].min(axis=1), x[t].max(axis=1)
        for start, slope in ((b_start, b_slope), (c_start, c_slope), (1 - b_start - c_start, -b_slope - c_slope)):
            with np.errstate(divide="ignore", invalid="ignore"):
                edge = -start / slope
            first = np.where(slope > 0, np.maximum(first, edge), first)
            last = np.where(slope < 0, np.minimum(last, edge), last)
        first = np.ceil(first - 0.5).astype(int)
        count = np.maximum(np.floor(last - 0.5).astype(int) - first + 1, 0)
        z_slope = (z[t, 1] - z[t, 0]) * b_slope + (z[t, 2] - z[t, 0]) * c_slope
        z_start = z[t, 0] + (z[t, 1] - z[t, 0]) * b_start + (z[t, 2] - z[t, 0]) * c_start
        for spans in _chunks(count):
            i, offset = _expand(count[spans])
            i += spans.start
            column = first[i] + offset
            pixel, d = row[i] * pixels + column, z_start[i] + z_slope[i] * (column + 0.5)
            nearer = d > depth[pixel]
            pixel, d, i = pixel[nearer], d[nearer], i[nearer]
            order = np.argsort(d)  # the nearest is written last
            depth[pixel[order]], front[pixel[order]] = d[order], t[i[order]]
    return front


def _chunks(counts: np.ndarray) -> list[slice]:
    """Slices with about CHUNK elements in total each."""
    total = np.cumsum(counts)
    cuts = np.searchsorted(total, np.arange(CHUNK, total[-1] if len(total) else 0, CHUNK)).tolist()
    edges = sorted({0, *cuts, len(counts)})
    return [slice(a, b) for a, b in zip(edges, edges[1:])]


def _expand(counts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Owner and position within the owner for `counts` elements each."""
    owner = np.repeat(np.arange(len(counts)), counts)
    return owner, np.arange(len(owner)) - np.repeat(np.cumsum(counts) - counts, counts)


def _shrink(image: np.ndarray, factor: int) -> np.ndarray:
    size = len(image) // factor
    total = image.reshape(size, factor, size, factor, 4).sum(axis=(1, 3))
    covered = np.maximum(total[:, :, 3:] / 255, 1)
    return np.concatenate((total[:, :, :3] / covered, total[:, :, 3:] / factor ** 2), axis=2).round().astype(np.uint8)


def _png(image: np.ndarray) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    height, width, _ = image.shape
    rows = np.concatenate((np.zeros((height, 1), np.uint8), image.reshape(height, -1)), axis=1)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b""))
