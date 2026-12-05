"""Straightening the ground along the driveline for the shadow unwrap: each
vertex maps to its distance along the driveline and its signed offset from
it, so the ground beside the road unrolls into long straight ribbons, which
are cut into rows and packed in shelves."""

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import bpy
import numpy
from mathutils import Vector
from mathutils.geometry import interpolate_bezier
from mathutils.kdtree import KDTree

# Metres between driveline samples.
STEP = 0.5
# Metres over which the driveline's curvature is measured.
CURVE_WINDOW = 8.0
# Metres either side of a corner that are unwrapped as usual too.
CORNER_PAD = 4.0
# How much the driveline's curvature may stretch a face further from it.
CURVE_LIMIT = 0.2
# How far a straightened face may be stretched in any direction.
STRETCH_LIMIT = 1.25
# Metres of offset whose vertices are measured along the ground together.
BAND = 0.25
# The most a step outwards may be lengthened by the slope.
STEEPEST = 10.0
# How much of its bounding box a piece of ribbon should cover, as packing
# only sees the box.
COVERAGE = 0.4


@dataclass
class Driveline:
    points: numpy.ndarray
    distance: numpy.ndarray
    curvature: numpy.ndarray
    tree: KDTree


def sample_driveline(obj: bpy.types.Object) -> Optional[Driveline]:
    curve = obj.data
    if not isinstance(curve, bpy.types.Curve) or len(curve.splines) == 0:
        return None
    spline = curve.splines[0]
    matrix = obj.matrix_world
    points: List[Vector] = []
    if spline.type == "BEZIER":
        knots = list(spline.bezier_points)
        for a, b in zip(knots, knots[1:]):
            ka, ha, hb, kb = (
                matrix @ v for v in (a.co, a.handle_right, b.handle_left, b.co)
            )
            n = max(2, math.ceil((kb - ka).length / STEP) + 1)
            segment = interpolate_bezier(ka, ha, hb, kb, n)
            points.extend(segment if not points else segment[1:])
    else:
        points = [matrix @ p.co.xyz for p in spline.points]
    if len(points) < 2:
        return None
    xy = numpy.array([(p.x, p.y) for p in points], dtype="d")
    keep = numpy.r_[True, numpy.linalg.norm(numpy.diff(xy, axis=0), axis=1) > 1e-6]
    xy = xy[keep]
    if len(xy) < 2:
        return None
    steps = numpy.linalg.norm(numpy.diff(xy, axis=0), axis=1)
    distance = numpy.r_[0.0, numpy.cumsum(steps)]
    tangents = numpy.diff(xy, axis=0)
    angles = numpy.unwrap(numpy.arctan2(tangents[:, 1], tangents[:, 0]))
    middles = (distance[:-1] + distance[1:]) / 2
    last = len(middles) - 1
    lo = numpy.searchsorted(middles, distance - CURVE_WINDOW / 2).clip(0, last)
    hi = numpy.searchsorted(middles, distance + CURVE_WINDOW / 2).clip(0, last)
    span = numpy.maximum(middles[hi] - middles[lo], 1e-3)
    curvature = numpy.where(hi > lo, (angles[hi] - angles[lo]) / span, 0.0)
    tree = KDTree(len(xy))
    for i, (x, y) in enumerate(xy):
        tree.insert((x, y, 0.0), i)
    tree.balance()
    return Driveline(xy, distance, curvature, tree)


def project(
    driveline: Driveline, xy: numpy.ndarray
) -> Tuple[numpy.ndarray, numpy.ndarray, numpy.ndarray]:
    """Each point's distance along the driveline, its offset (positive to
    the left) and whether it lies beside the driveline rather than past an
    end."""
    pts, distance = driveline.points, driveline.distance
    nearest = numpy.array(
        [driveline.tree.find((x, y, 0.0))[1] for x, y in xy], dtype="i"
    )
    last = len(pts) - 2
    best = numpy.full(len(xy), numpy.inf)
    s = numpy.zeros(len(xy))
    d = numpy.zeros(len(xy))
    beside = numpy.zeros(len(xy), dtype=bool)
    for offset in (-1, 0):
        a = (nearest + offset).clip(0, last)
        p0, p1 = pts[a], pts[a + 1]
        segment = p1 - p0
        length = numpy.linalg.norm(segment, axis=1)
        raw = ((xy - p0) * segment).sum(axis=1) / length**2
        t = raw.clip(0.0, 1.0)
        q = p0 + segment * t[:, None]
        gap = numpy.linalg.norm(xy - q, axis=1)
        cross = segment[:, 0] * (xy[:, 1] - p0[:, 1]) - segment[:, 1] * (
            xy[:, 0] - p0[:, 0]
        )
        better = gap < best
        best = numpy.where(better, gap, best)
        s = numpy.where(better, distance[a] + t * length, s)
        d = numpy.where(better, numpy.copysign(gap, cross), d)
        past = ((a == 0) & (raw < 0.0)) | ((a == last) & (raw > 1.0))
        beside = numpy.where(better, ~past, beside)
    return s, d, beside


def curvature_at(driveline: Driveline, s: numpy.ndarray) -> numpy.ndarray:
    return numpy.asarray(numpy.interp(s, driveline.distance, driveline.curvature))


@dataclass
class FaceLoops:
    """Faces' corners, flat: face k's are start[k] to start[k] + count[k]."""

    start: numpy.ndarray
    count: numpy.ndarray
    verts: numpy.ndarray
    world: numpy.ndarray
    s: numpy.ndarray
    d: numpy.ndarray
    beside: numpy.ndarray
    across: numpy.ndarray


def surface_offsets(
    world: numpy.ndarray, d: numpy.ndarray, a: numpy.ndarray, b: numpy.ndarray
) -> numpy.ndarray:
    """Each vertex's offset from the driveline measured along the ground
    rather than on the flat, given its world position, flat offset and the
    mesh's edges (a, b): outwards from the driveline, each edge adds its flat
    offset times how much longer it is in 3D. Edges across the driveline are
    left out; a vertex with no edge in from nearer the driveline keeps its
    flat offset."""
    distance = numpy.abs(d)
    same = numpy.sign(d[a]) == numpy.sign(d[b])
    a, b = a[same], b[same]
    inner = numpy.where(distance[a] <= distance[b], a, b)
    outer = numpy.where(distance[a] <= distance[b], b, a)
    flat_length = numpy.linalg.norm(world[outer, :2] - world[inner, :2], axis=1)
    length = numpy.linalg.norm(world[outer] - world[inner], axis=1)
    ratio = numpy.minimum(
        numpy.divide(
            length, flat_length, out=numpy.ones_like(length), where=flat_length > 1e-9
        ),
        STEEPEST,
    )
    step = (distance[outer] - distance[inner]) * ratio
    surface = numpy.full(len(d), numpy.inf)
    has_inner = numpy.zeros(len(d), dtype=bool)
    has_inner[outer] = True
    surface[~has_inner] = distance[~has_inner]
    band = numpy.floor(distance / BAND).astype(numpy.int64)
    edge_band = band[outer]
    order = numpy.argsort(edge_band, kind="stable")
    edge_band = edge_band[order]
    bounds = (
        numpy.searchsorted(edge_band, numpy.arange(edge_band[-1] + 2))
        if len(order)
        else [0]
    )
    for k in range(len(bounds) - 1):
        chunk = order[bounds[k] : bounds[k + 1]]
        if not len(chunk):
            continue
        for _ in range(3):
            candidate = surface[inner[chunk]] + step[chunk]
            numpy.minimum.at(surface, outer[chunk], candidate)
    surface = numpy.where(numpy.isfinite(surface), surface, distance)
    return numpy.asarray(numpy.copysign(surface, d))


def corner_zones(driveline: Driveline, radius: float) -> numpy.ndarray:
    """Merged stretches of driveline, as (start, end) rows, within a corner
    (a bend tighter than radius metres) or near one."""
    corner = numpy.abs(driveline.curvature) > 1 / radius
    edges = numpy.diff(corner.astype("i"))
    starts = list(driveline.distance[1:][edges > 0])
    ends = list(driveline.distance[1:][edges < 0])
    if corner[0]:
        starts.insert(0, driveline.distance[0])
    if corner[-1]:
        ends.append(driveline.distance[-1])
    merged: List[List[float]] = []
    for a, b in zip(starts, ends):
        if merged and a - CORNER_PAD <= merged[-1][1]:
            merged[-1][1] = b + CORNER_PAD
        else:
            merged.append([a - CORNER_PAD, b + CORNER_PAD])
    return numpy.array(merged, dtype="d").reshape(-1, 2)


def stretches(
    loops: FaceLoops,
) -> Tuple[numpy.ndarray, numpy.ndarray, numpy.ndarray]:
    """Each face's least and most stretch over its fan triangles going from
    its world corners to its flat ones, and whether any flips."""
    triangles = loops.count - 2
    face = numpy.repeat(numpy.arange(len(loops.start)), triangles)
    first = numpy.cumsum(triangles) - triangles
    k = numpy.arange(triangles.sum()) - numpy.repeat(first, triangles) + 1
    i0 = loops.start[face]
    i1 = i0 + k
    i2 = i1 + 1
    w, flat = loops.world, numpy.stack([loops.s, loops.across], axis=1)
    e1, e2 = w[i1] - w[i0], w[i2] - w[i0]
    normal = numpy.cross(e1, e2)
    area = numpy.linalg.norm(normal, axis=1)
    a = numpy.linalg.norm(e1, axis=1)
    usable = (area > 1e-9) & (a > 1e-9)
    safe_area = numpy.where(usable, area, 1.0)
    safe_a = numpy.where(usable, a, 1.0)
    x = e1 / safe_a[:, None]
    y = numpy.cross(normal / safe_area[:, None], x)
    b = (e2 * x).sum(axis=1)
    c = (e2 * y).sum(axis=1)
    usable &= numpy.abs(safe_a * c) > 1e-12
    c = numpy.where(usable, c, 1.0)
    f1, f2 = flat[i1] - flat[i0], flat[i2] - flat[i0]
    j00 = f1[:, 0] / safe_a
    j01 = (f2[:, 0] - f1[:, 0] * b / safe_a) / c
    j10 = f1[:, 1] / safe_a
    j11 = (f2[:, 1] - f1[:, 1] * b / safe_a) / c
    det = j00 * j11 - j01 * j10
    total = j00**2 + j01**2 + j10**2 + j11**2
    root = numpy.sqrt(numpy.maximum(total**2 - 4 * det**2, 0.0))
    most = numpy.sqrt((total + root) / 2)
    least = numpy.sqrt(numpy.maximum((total - root) / 2, 0.0))
    flips = usable & (det * normal[:, 2] <= 0)
    least = numpy.where(usable, least, numpy.inf)
    most = numpy.where(usable, most, 0.0)
    return (
        numpy.minimum.reduceat(least, first),
        numpy.maximum.reduceat(most, first),
        numpy.logical_or.reduceat(flips, first),
    )


@dataclass
class Ribbon:
    """The straightened faces of one strength band, and their corners' places
    in strength-scaled metres along and across the driveline: face k's are
    corners[start[k]:start[k] + count[k]], in the mesh's loop order."""

    strength: float
    faces: numpy.ndarray
    start: numpy.ndarray
    count: numpy.ndarray
    corners: numpy.ndarray


def straighten(
    driveline: Driveline,
    loops: FaceLoops,
    faces: numpy.ndarray,
    strengths: numpy.ndarray,
    bands: numpy.ndarray,
    corner_radius: float,
) -> Dict[int, Ribbon]:
    """Ribbons by band, of the faces (with their strengths and bands) that
    straighten cleanly. Faces at sharp corners, steep or overhanging, too far
    round a bend or past the driveline's ends are left out."""
    start, count = loops.start, loops.count
    xy = loops.world[:, :2]
    first = numpy.repeat(start, count)
    size = numpy.maximum.reduceat(numpy.linalg.norm(xy - xy[first], axis=1), start)
    spread = numpy.maximum.reduceat(loops.s, start) - numpy.minimum.reduceat(
        loops.s, start
    )
    zones = corner_zones(driveline, corner_radius)
    k = numpy.searchsorted(zones[:, 0], loops.s, side="right") - 1
    cornered = (k >= 0) & (loops.s <= zones[k.clip(0), 1]) if len(zones) else None
    bend = numpy.abs(loops.d * curvature_at(driveline, loops.s))
    least, most, flips = stretches(loops)
    ok = (
        numpy.logical_and.reduceat(loops.beside, start)
        & (spread <= 2 * size + 0.5)
        & (numpy.maximum.reduceat(bend, start) <= CURVE_LIMIT)
        & ~flips
        & (least >= 1 / STRETCH_LIMIT)
        & (most <= STRETCH_LIMIT)
    )
    if cornered is not None:
        ok &= ~numpy.logical_or.reduceat(cornered, start)
    flat = numpy.stack([loops.s, loops.across], axis=1)
    ribbons: Dict[int, Ribbon] = {}
    for band in numpy.unique(bands):
        in_band = bands == band
        strength = float(strengths[in_band].mean())
        chosen = numpy.nonzero(in_band & ok)[0]
        if not len(chosen):
            continue
        chosen_count = count[chosen]
        within = numpy.arange(chosen_count.sum()) - numpy.repeat(
            numpy.cumsum(chosen_count) - chosen_count, chosen_count
        )
        corners = flat[numpy.repeat(start[chosen], chosen_count) + within]
        ribbons[int(band)] = Ribbon(
            strength,
            faces[chosen],
            numpy.cumsum(chosen_count) - chosen_count,
            chosen_count,
            corners * strength,
        )
    return ribbons


def cut(
    ribbon: Ribbon, row_length: float, smallest: float
) -> Tuple[numpy.ndarray, numpy.ndarray]:
    """Cut a ribbon into rows of about row_length along the driveline, each
    split across where its faces leave a gap, such as either side of the
    road. A piece whose faces cover too little of its bounding box, such as
    ragged ground far from the road, is halved along its longer side until
    they do, or it's smaller than smallest across. Each face's piece, and each
    piece's lowest corner."""
    start, count, corners = ribbon.start, ribbon.count, ribbon.corners
    u = numpy.add.reduceat(corners[:, 0], start) / count
    v = numpy.add.reduceat(corners[:, 1], start) / count
    low = numpy.minimum.reduceat(corners, start, axis=0)
    high = numpy.maximum.reduceat(corners, start, axis=0)
    following = numpy.arange(len(corners)) + 1
    following[start + count - 1] = start
    cross = (
        corners[:, 0] * corners[following, 1] - corners[following, 0] * corners[:, 1]
    )
    area = numpy.abs(numpy.add.reduceat(cross, start)) / 2

    row = numpy.floor(u / row_length)
    order = numpy.lexsort((low[:, 1], row))
    # Rows apart by more than any span, so overlaps never carry across rows.
    apart = row[order] * (2 * (high[:, 1].max() - low[:, 1].min()) + 2)
    reach = numpy.maximum.accumulate(high[order, 1] + apart)
    starts = numpy.r_[True, low[order, 1][1:] + apart[1:] > reach[:-1]]
    queue = numpy.split(order, numpy.nonzero(starts)[0][1:])

    pieces: List[numpy.ndarray] = []
    while queue:
        members = queue.pop()
        box_low = low[members].min(axis=0)
        size = high[members].max(axis=0) - box_low
        if (
            len(members) <= 1
            or area[members].sum() >= COVERAGE * size[0] * size[1]
            or size.max() <= smallest
        ):
            pieces.append(members)
            continue
        along = u if size[0] >= size[1] else v
        middle = numpy.median(along[members])
        lower = along[members] <= middle
        if lower.all() or not lower.any():
            pieces.append(members)
            continue
        queue += [members[lower], members[~lower]]
    piece = numpy.empty(len(count), dtype="i")
    origins = numpy.empty((len(pieces), 2))
    for k, members in enumerate(pieces):
        piece[members] = k
        origins[k] = low[members].min(axis=0)
    return piece, origins
