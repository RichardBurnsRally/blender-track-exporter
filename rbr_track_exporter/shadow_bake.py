"""Setting up near geom blocks for baking their shadows, in stages: a shadow
UV map unwrapped into a square atlas, an atlas image per tint set, a geometry
nodes modifier reading the bake back per face corner, and the materials wired
to them."""

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple, TypeVar, Union

import bpy
import numpy
from mathutils import Vector

from .blender_utils import (
    Checks,
    gnodes_input,
    narrow,
    new_node,
    panel,
    socket,
    ui_split,
)
from .properties.scene import RBR_OT_prepare_for_shadow_texture_bake
from .reify import Upstream, follow
from .shaders import shader_node
from .shadow_straighten import (
    Driveline,
    FaceLoops,
    Ribbon,
    cut,
    project,
    sample_driveline,
    straighten,
    surface_offsets,
)
from .shaders.tint_set import ShaderNodeRBRTintSet
from .types import GeomBlockType, OperatorReturn, RBRMeshMaterialType, TintSet

SHADOW_TAG = "rbr_shadow_bake"
IMAGE_TAG = "rbr_shadow_atlas"
READBACK_GROUP = "RBR Shadow Readback"
READBACK_UV_MAP = "UV Map"
# The largest atlas side; EEVEE can't show bigger images.
MAX_ATLAS = 16384
CYCLES_TAG = "rbr_shadow_bake_cycles"
# Pixels per side of the cell a face gets when it has zero strength or would
# get fewer pixels than the cell has.
ZERO_CELL = 4
# Texels asked for per unwrap cluster, which bounds the size of its islands.
CLUSTER_TEXELS = 512 * 1024
# Faces whose strengths differ by more than this ratio are unwrapped apart.
STRENGTH_BAND = 1.5
# UV units per metre at full strength, before packing.
UV_PER_METRE = 1 / 256
# Pixels along each straightened row, roughly.
ROW_PIXELS = 1024
# Packs tried in search of the atlas size.


class RBRShadowBakeSettings(bpy.types.PropertyGroup):
    pixels_per_metre: bpy.props.FloatProperty(  # type: ignore
        name="Pixels per Metre",
        description=(
            "Shadow map resolution for full shadow strength; lower strengths get "
            "proportionally less"
        ),
        default=4.0,
        min=0.01,
        soft_max=64.0,
    )
    min_pixels_per_metre: bpy.props.FloatProperty(  # type: ignore
        name="Minimum Pixels per Metre",
        description=(
            "Resolution for faces with little or no shadow strength, enough to "
            "read their lighting back smoothly; it isn't exported"
        ),
        default=0.5,
        min=0.5,
        soft_max=8.0,
    )
    margin: bpy.props.IntProperty(  # type: ignore
        name="Margin",
        description="Pixels between UV islands",
        default=3,
        min=0,
        max=64,
    )
    bake_margin: bpy.props.IntProperty(  # type: ignore
        name="Bake Margin",
        description="Pixels the bake fills around faces from adjacent faces",
        default=2,
        min=ZERO_CELL // 2,
        max=64,
    )
    include_any: bpy.props.BoolProperty(  # type: ignore
        name="Include Any Distance",
        description=(
            "Also set up geom blocks whose type is Any, not just Near ones; far "
            "geom blocks are never set up"
        ),
        default=False,
    )
    centreline: bpy.props.PointerProperty(  # type: ignore
        name="Centreline",
        description=(
            "Curve to unroll the ground beside into straight rows, which pack "
            "tightly, such as the road's centre; the driveline when empty"
        ),
        type=bpy.types.Object,
        poll=lambda _, obj: isinstance(obj.data, bpy.types.Curve),
    )
    corner_radius: bpy.props.FloatProperty(  # type: ignore
        name="Corner Radius",
        description=(
            "Bends of the centreline tighter than this are unwrapped as usual "
            "rather than straightened"
        ),
        default=10.0,
        min=1.0,
        soft_max=200.0,
        subtype="DISTANCE",
    )
    uv_map: bpy.props.StringProperty(  # type: ignore
        name="UV Map",
        description="UV map to unwrap the shadows into",
        default="shadow-uv",
    )
    strength_attribute: bpy.props.StringProperty(  # type: ignore
        name="Strength Attribute",
        description=(
            "Attribute to wire into shadow strength inputs that aren't connected"
        ),
        default="shadow-strength",
    )
    missing_strength: bpy.props.EnumProperty(  # type: ignore
        name="Missing Strength",
        description="Fill the strength attribute with this on meshes without one",
        items=[
            ("ONE", "Full", "Give new strength attributes full strength"),
            ("ZERO", "None", "Give new strength attributes no strength"),
        ],
        default="ONE",
    )
    replace_material_inputs: bpy.props.BoolProperty(  # type: ignore
        name="Replace Material Inputs",
        description=(
            "Disconnect whatever feeds the Shadow Texture, Color and Shadow "
            "Strength inputs and wire the bake in instead, rather than skipping "
            "those materials and inputs. Unwrapping follows this too, to know "
            "which materials get set up"
        ),
        default=False,
    )
    replace_uv_attribute: bpy.props.BoolProperty(  # type: ignore
        name="Replace Non-UV Attribute",
        description=(
            "Replace an attribute named like the UV map that isn't a UV map, "
            "such as imported stages' shadow-uv, rather than skipping the object"
        ),
        default=False,
    )
    atlas_size: bpy.props.IntProperty(  # type: ignore
        name="Atlas Size",
        description="Side of the shadow atlas images, in pixels, set by unwrapping",
        default=1024,
        min=1,
        max=MAX_ATLAS,
        subtype="PIXEL",
    )
    localise_linked_materials: bpy.props.BoolProperty(  # type: ignore
        name="Localise Linked Materials",
        description="Make linked materials local so they can be set up",
        default=True,
    )
    previous_compositor: bpy.props.PointerProperty(  # type: ignore
        type=bpy.types.NodeTree,
    )


def geom_block_nodes(
    material: bpy.types.Material, include_any: bool
) -> List[shader_node.ShaderNodeRBR]:
    """The material's visible near geom block shaders, and any distance ones
    if asked for; never far ones."""
    if material.node_tree is None:
        return []
    types = {GeomBlockType.NEAR.name}
    if include_any:
        types.add(GeomBlockType.ANY.name)
    return [
        node
        for node in material.node_tree.nodes
        if isinstance(node, shader_node.ShaderNodeRBR)
        and node.mesh_type == RBRMeshMaterialType.GEOM_BLOCK.name
        and node.geom_block_type in types
        and not (node.is_geom_block_collision and node.is_geom_block_invisible)
    ]


def is_ours(node: bpy.types.Node, tag: str = SHADOW_TAG) -> bool:
    return bool(node.get(tag, False))


def shadow_source(node: shader_node.ShaderNodeRBR) -> Optional[bpy.types.Node]:
    shadow = socket(node.inputs, shader_node.SHADER_GB_SHADOW_TEXTURE)
    return shadow.links[0].from_node if shadow.is_linked else None


# A shadow strength: a constant, or the name of a float attribute.
Strength = Union[float, str]


def strength_source(
    node: shader_node.ShaderNodeRBR, tint_set: TintSet, replace: bool, attribute: str
) -> Strength:
    """Where the unwrap reads the strength from; an unlinked (or replaced)
    input gets wired to the strength attribute."""
    input = socket(node.inputs, shader_node.SHADER_GB_SHADOW_STRENGTH)
    if replace or not input.is_linked:
        return attribute
    source = follow(input, (), tint_set.value)
    if isinstance(source, Upstream):
        if isinstance(source.node, bpy.types.ShaderNodeAttribute):
            return str(source.node.attribute_name)
        return float(getattr(source.socket, "default_value", 1.0))
    return float(getattr(source, "default_value", 1.0))


def face_strengths(
    mesh: bpy.types.Mesh, strength: Strength, missing: float
) -> numpy.ndarray:
    n = len(mesh.polygons)
    if not isinstance(strength, str):
        return numpy.full(n, strength, dtype="f")
    attribute = mesh.attributes.get(strength)
    if not isinstance(attribute, bpy.types.FloatAttribute):
        return numpy.full(n, missing, dtype="f")
    values = numpy.empty(len(attribute.data), dtype="f")
    attribute.data.foreach_get("value", values)
    if attribute.domain == "FACE":
        return values
    if attribute.domain not in ("POINT", "CORNER"):
        return numpy.full(n, missing, dtype="f")
    if attribute.domain == "POINT":
        loop_vertices = numpy.empty(len(mesh.loops), dtype="i")
        mesh.loops.foreach_get("vertex_index", loop_vertices)
        values = values[loop_vertices]
    if n == 0:
        return numpy.empty(0, dtype="f")
    starts = numpy.empty(n, dtype="i")
    mesh.polygons.foreach_get("loop_start", starts)
    # The face's strongest corner, so a face only counts as unshadowed when
    # all of its corners are.
    return numpy.maximum.reduceat(values, starts).astype("f")


def add_strength_attribute(obj: bpy.types.Object, name: str, missing: float) -> None:
    """Gives the mesh a strength attribute to paint, if it has none."""
    mesh = obj.data
    assert isinstance(mesh, bpy.types.Mesh)
    if mesh.attributes.get(name) is not None:
        return
    attribute = mesh.attributes.new(name, "FLOAT", "POINT")
    assert isinstance(attribute, bpy.types.FloatAttribute)
    attribute.data.foreach_set("value", numpy.full(len(mesh.vertices), missing, "f"))


def partition(
    points: numpy.ndarray, weights: numpy.ndarray, capacity: float
) -> List[numpy.ndarray]:
    """Split the points into spatially coherent groups of at most capacity
    total weight (or single points), by halving along the longer axis."""
    leaves = []
    stack = [numpy.arange(len(points))]
    while stack:
        indices = stack.pop()
        if len(indices) <= 1 or weights[indices].sum() <= capacity:
            leaves.append(indices)
            continue
        extent = points[indices].max(axis=0) - points[indices].min(axis=0)
        axis = int(numpy.argmax(extent))
        ordered = indices[numpy.argsort(points[indices, axis], kind="stable")]
        cumulative = numpy.cumsum(weights[ordered])
        split = int(numpy.searchsorted(cumulative, cumulative[-1] / 2))
        split = min(max(split, 1), len(ordered) - 1)
        # Depth first, low side first, so neighbouring groups end up in
        # neighbouring tiles.
        stack.append(ordered[split:])
        stack.append(ordered[:split])
    return leaves


@dataclass
class MeshFaces:
    object: bpy.types.Object
    faces: numpy.ndarray
    strengths: numpy.ndarray
    areas: numpy.ndarray
    centres: numpy.ndarray


def gather_faces(
    objects: List[bpy.types.Object],
    materials: Dict[bpy.types.Material, Strength],
    missing: float,
    depsgraph: bpy.types.Depsgraph,
) -> Tuple[List[MeshFaces], int]:
    """The faces to unwrap, and how many objects' strengths had to be read
    from the mesh rather than after modifiers, which changed its faces."""
    gathered = []
    reshaped = 0
    for obj in objects:
        mesh = obj.data
        assert isinstance(mesh, bpy.types.Mesh)
        n = len(mesh.polygons)
        if n == 0:
            continue
        # Strength attributes written by geometry nodes count, as long as the
        # faces are the same.
        evaluated = obj.evaluated_get(depsgraph).data
        source = mesh
        if isinstance(evaluated, bpy.types.Mesh):
            if len(evaluated.polygons) == n and len(evaluated.loops) == len(mesh.loops):
                source = evaluated
            else:
                reshaped += 1
        material_indices = numpy.empty(n, dtype="i")
        mesh.polygons.foreach_get("material_index", material_indices)
        strengths = numpy.zeros(n, dtype="f")
        wanted = numpy.zeros(n, dtype=bool)
        read: Dict[Strength, numpy.ndarray] = {}
        for slot_index, slot in enumerate(obj.material_slots):
            if slot.material not in materials:
                continue
            in_slot = material_indices == slot_index
            wanted |= in_slot
            strength = materials[slot.material]
            if strength not in read:
                read[strength] = face_strengths(source, strength, missing)
            strengths[in_slot] = read[strength][in_slot]
        faces = numpy.nonzero(wanted)[0]
        if len(faces) == 0:
            continue
        matrix = numpy.array(obj.matrix_world)
        scale = abs(numpy.linalg.det(matrix[:3, :3])) ** (2 / 3)
        areas = numpy.empty(n, dtype="f")
        mesh.polygons.foreach_get("area", areas)
        centres = numpy.empty(n * 3, dtype="f")
        mesh.polygons.foreach_get("center", centres)
        centres = centres.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        gathered.append(
            MeshFaces(
                obj,
                faces,
                numpy.clip(strengths[faces], 0.0, 1.0),
                areas[faces] * scale,
                centres[faces, :2],
            )
        )
    return gathered, reshaped


@dataclass
class UnwrapResult:
    size: int
    faces: int
    zero_faces: int
    straightened: int
    # Pixels per metre at full strength in an atlas of that size.
    density: float


def components(n: int, a: numpy.ndarray, b: numpy.ndarray) -> numpy.ndarray:
    """Each of n items' lowest connected item, given links between a and b."""
    parent = numpy.arange(n)
    while True:
        ra, rb = parent[a], parent[b]
        differ = ra != rb
        if not differ.any():
            return parent
        numpy.minimum.at(
            parent,
            numpy.maximum(ra, rb)[differ],
            numpy.minimum(ra, rb)[differ],
        )
        while True:
            jumped = parent[parent]
            if (jumped == parent).all():
                break
            parent = jumped


def connected_weights(
    gathered: List[MeshFaces],
    owners: numpy.ndarray,
    faces: numpy.ndarray,
    weights: numpy.ndarray,
) -> numpy.ndarray:
    """Each face's weight summed over the faces it connects to through
    shared vertices."""
    out = numpy.zeros(len(faces))
    for m, g in enumerate(gathered):
        mine = numpy.nonzero(owners == m)[0]
        mesh = narrow(g.object.data, bpy.types.Mesh)
        loop_vertices = numpy.empty(len(mesh.loops), dtype="i")
        mesh.loops.foreach_get("vertex_index", loop_vertices)
        starts = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_start", starts)
        totals = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_total", totals)
        n = len(mine)
        lengths = totals[faces[mine]]
        face_of_loop = numpy.repeat(numpy.arange(n), lengths)
        within = numpy.arange(lengths.sum()) - numpy.repeat(
            numpy.cumsum(lengths) - lengths, lengths
        )
        verts = loop_vertices[numpy.repeat(starts[faces[mine]], lengths) + within]
        # Join each corner's face to the first face at the same vertex.
        by_vertex = numpy.argsort(verts, kind="stable")
        sorted_verts = verts[by_vertex]
        group_start = numpy.r_[0, numpy.nonzero(numpy.diff(sorted_verts))[0] + 1]
        group_size = numpy.diff(numpy.r_[group_start, len(verts)])
        a = face_of_loop[by_vertex]
        b = numpy.repeat(a[group_start], group_size)
        label = components(n, a, b)
        sums = numpy.bincount(label, weights=weights[mine], minlength=n)
        out[mine] = sums[label]
    return out


def corners_along(
    gathered: List[MeshFaces],
    owners: numpy.ndarray,
    faces: numpy.ndarray,
    members: numpy.ndarray,
    driveline: Driveline,
) -> FaceLoops:
    """The members' corners, in order: their vertices, world positions and
    places along the driveline."""
    parts = []
    for m, g in enumerate(gathered):
        mine = members[owners[members] == m]
        if not len(mine):
            continue
        mesh = narrow(g.object.data, bpy.types.Mesh)
        matrix = numpy.array(g.object.matrix_world)
        co = numpy.empty(len(mesh.vertices) * 3, dtype="f")
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3).astype("d") @ matrix[:3, :3].T + matrix[:3, 3]
        loop_vertices = numpy.empty(len(mesh.loops), dtype="i")
        mesh.loops.foreach_get("vertex_index", loop_vertices)
        starts = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_start", starts)
        totals = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_total", totals)
        count = totals[faces[mine]]
        within = numpy.arange(count.sum()) - numpy.repeat(
            numpy.cumsum(count) - count, count
        )
        verts = loop_vertices[numpy.repeat(starts[faces[mine]], count) + within]
        used, inverse = numpy.unique(verts, return_inverse=True)
        s, d, beside = project(driveline, co[used, :2])
        first = numpy.repeat(numpy.cumsum(count) - count, count)
        after = first + (within + 1) % numpy.repeat(count, count)
        across = surface_offsets(co[used], d, inverse, inverse[after])
        parts.append(
            (
                count,
                verts,
                co[verts],
                s[inverse],
                d[inverse],
                beside[inverse],
                across[inverse],
            )
        )
    count = numpy.concatenate([p[0] for p in parts])
    return FaceLoops(
        numpy.cumsum(count) - count,
        count,
        *(numpy.concatenate([p[k] for p in parts]) for k in range(1, 7)),
    )


def loop_index(
    starts: numpy.ndarray, totals: numpy.ndarray, polygons: numpy.ndarray
) -> numpy.ndarray:
    """The polygons' loops, polygon by polygon."""
    count = totals[polygons]
    within = numpy.arange(count.sum()) - numpy.repeat(
        numpy.cumsum(count) - count, count
    )
    return numpy.asarray(numpy.repeat(starts[polygons], count) + within)


def polygon_areas(
    uv: numpy.ndarray,
    starts: numpy.ndarray,
    totals: numpy.ndarray,
    polygons: numpy.ndarray,
) -> numpy.ndarray:
    """The polygons' areas in UV space."""
    if not len(polygons):
        return numpy.empty(0)
    count = totals[polygons]
    index = loop_index(starts, totals, polygons)
    first = numpy.cumsum(count) - count
    following = index + 1
    following[first + count - 1] = index[first]
    a, b = uv[index], uv[following]
    cross = a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]
    return numpy.asarray(numpy.abs(numpy.add.reduceat(cross, first)) / 2)


def set_selection(
    mesh: bpy.types.Mesh,
    starts: numpy.ndarray,
    totals: numpy.ndarray,
    loop_vertices: numpy.ndarray,
    loop_edges: numpy.ndarray,
    polygons: numpy.ndarray,
) -> None:
    """Select just the polygons, in Object Mode."""
    index = loop_index(starts, totals, polygons)
    selected = numpy.zeros(len(mesh.polygons), dtype=bool)
    selected[polygons] = True
    mesh.polygons.foreach_set("select", selected)
    vertices = numpy.zeros(len(mesh.vertices), dtype=bool)
    vertices[loop_vertices[index]] = True
    mesh.vertices.foreach_set("select", vertices)
    edges = numpy.zeros(len(mesh.edges), dtype=bool)
    edges[loop_edges[index]] = True
    mesh.edges.foreach_set("select", edges)


def scale_uv_islands(
    loop_vertices: numpy.ndarray,
    uv: numpy.ndarray,
    starts: numpy.ndarray,
    totals: numpy.ndarray,
    polygons: numpy.ndarray,
    groups: numpy.ndarray,
    targets: numpy.ndarray,
) -> None:
    """Scale each UV island among the polygons about its centre, so it
    covers its polygons' target UV area. Polygons in different groups are
    never one island."""
    if not len(polygons):
        return
    index = loop_index(starts, totals, polygons)
    count = totals[polygons]
    face_of_loop = numpy.repeat(numpy.arange(len(polygons)), count)
    # Corners at one vertex with the same UVs, in the same group, join
    # their polygons into one island.
    quantised = numpy.round(uv[index] * 2**24).astype(numpy.int64)
    keys = (
        loop_vertices[index],
        quantised[:, 0],
        quantised[:, 1],
        groups[face_of_loop],
    )
    order = numpy.lexsort(keys[::-1])
    change = numpy.zeros(len(order), dtype=bool)
    change[0] = True
    for key in keys:
        sorted_key = key[order]
        change[1:] |= sorted_key[1:] != sorted_key[:-1]
    group_start = numpy.nonzero(change)[0]
    a = face_of_loop[order]
    b = numpy.repeat(a[group_start], numpy.diff(numpy.r_[group_start, len(order)]))
    island = components(len(polygons), a, b)
    area = numpy.bincount(
        island, polygon_areas(uv, starts, totals, polygons), len(polygons)
    )
    wanted = numpy.bincount(island, targets, len(polygons))
    scale = numpy.sqrt(
        numpy.divide(wanted, area, out=numpy.ones_like(area), where=area > 0)
    )
    island_of_loop = island[face_of_loop]
    corners = numpy.bincount(island_of_loop, minlength=len(polygons))
    centre = (
        numpy.stack(
            [
                numpy.bincount(island_of_loop, uv[index, k], len(polygons))
                for k in range(2)
            ],
            axis=1,
        )
        / numpy.maximum(corners, 1)[:, None]
    )
    middle = centre[island_of_loop]
    uv[index] = middle + (uv[index] - middle) * scale[island_of_loop][:, None]


def uv_islands(
    loop_vertices: numpy.ndarray,
    uv: numpy.ndarray,
    starts: numpy.ndarray,
    totals: numpy.ndarray,
    polygons: numpy.ndarray,
) -> numpy.ndarray:
    """Each polygon's UV island, numbered from 0: polygons whose corners
    share a vertex and its UVs are one island."""
    index = loop_index(starts, totals, polygons)
    face_of_loop = numpy.repeat(numpy.arange(len(polygons)), totals[polygons])
    quantised = numpy.round(uv[index] * 2**24).astype(numpy.int64)
    keys = (loop_vertices[index], quantised[:, 0], quantised[:, 1])
    order = numpy.lexsort(keys[::-1])
    change = numpy.zeros(len(order), dtype=bool)
    change[0] = True
    for key in keys:
        sorted_key = key[order]
        change[1:] |= sorted_key[1:] != sorted_key[:-1]
    group_start = numpy.nonzero(change)[0]
    a = face_of_loop[order]
    b = numpy.repeat(a[group_start], numpy.diff(numpy.r_[group_start, len(order)]))
    return numpy.unique(components(len(polygons), a, b), return_inverse=True)[1]


# Cells per side of the square blocks they're packed in.
CELL_BLOCK = 4
# Pixels across the grid squares islands are packed by shape on.
SHAPE_CELL = 2


def pack_islands(
    uvs: List[numpy.ndarray],
    islands: List[numpy.ndarray],
    cells: List[numpy.ndarray],
    starts: List[numpy.ndarray],
    totals: List[numpy.ndarray],
    loop_vertices: List[numpy.ndarray],
    density: float,
    margin: int,
) -> Tuple[int, float]:
    """Pack the islands, by their shapes on a coarse grid and with margin,
    and blocks of cells into the smallest square that holds them, giving up
    resolution if that's past the largest atlas. The atlas side and pixels
    per metre achieved."""
    from . import rbr_blender_track_io

    pieces = []
    for m, polygons in enumerate(islands):
        if not len(polygons):
            continue
        index = loop_index(starts[m], totals[m], polygons)
        island = uv_islands(loop_vertices[m], uvs[m], starts[m], totals[m], polygons)
        of_loop = numpy.repeat(island, totals[m][polygons])
        n = int(island.max()) + 1
        low = numpy.full((n, 2), numpy.inf)
        high = numpy.full((n, 2), -numpy.inf)
        numpy.minimum.at(low, of_loop, uvs[m][index])
        numpy.maximum.at(high, of_loop, uvs[m][index])
        pieces.append((m, index, of_loop, low, high))
    blocks = []
    for m, polygons in enumerate(cells):
        for first in range(0, len(polygons), CELL_BLOCK**2):
            blocks.append((m, first, min(CELL_BLOCK**2, len(polygons) - first)))

    block_sizes = []
    for _, _, count in blocks:
        rows = math.ceil(count / CELL_BLOCK)
        width = CELL_BLOCK if rows > 1 else count
        block_sizes.append((width * ZERO_CELL, rows * ZERO_CELL))
    triangles = []
    island_of = []
    offset = 0
    for m, index, of_loop, low, high in pieces:
        count = totals[m][islands[m]]
        first = numpy.cumsum(count) - count
        per = count - 2
        corner = numpy.repeat(first, per)
        step = numpy.arange(per.sum()) - numpy.repeat(numpy.cumsum(per) - per, per)
        fan = numpy.stack([corner, corner + step + 1, corner + step + 2], axis=1)
        triangles.append(fan)
        island_of.append(of_loop[corner] + offset)
        offset += len(low)
    all_islands = numpy.concatenate(island_of) if island_of else numpy.empty(0, "i")

    scale = density / UV_PER_METRE
    for _ in range(8):
        coords = []
        sizes_f = []
        for (m, index, of_loop, low, high), fan in zip(pieces, triangles):
            local = (uvs[m][index] - low[of_loop]) * scale
            coords.append(local[fan].reshape(-1, 6))
            sizes_f += [(float(w), float(h)) for w, h in (high - low) * scale]
        side, island_places, block_places = rbr_blender_track_io.pack_island_shapes(
            numpy.concatenate(coords).astype("<f4").tobytes() if coords else b"",
            all_islands.astype("<u4").tobytes(),
            sizes_f,
            block_sizes,
            SHAPE_CELL,
            margin,
        )
        places = [(x, y, r) for x, y, r, _ in island_places] + list(block_places)
        heights = numpy.array([h for _, _, _, h in island_places], dtype="d")
        if side <= MAX_ATLAS:
            break
        scale *= MAX_ATLAS / side * 0.99
    side = max(int(side), ZERO_CELL)
    at = numpy.array([(x, y) for x, y, _ in places], dtype="d").reshape(-1, 2)
    turned = numpy.array([r for _, _, r in places], dtype=bool)

    k = 0
    for m, index, of_loop, low, high in pieces:
        n = len(low)
        local = (uvs[m][index] - low[of_loop]) * scale
        height = heights[k : k + n][of_loop]
        turn = turned[k : k + n][of_loop]
        local = numpy.where(
            turn[:, None],
            numpy.stack([height - local[:, 1], local[:, 0]], axis=1),
            local,
        )
        uvs[m][index] = (local + at[k : k + n][of_loop]) / side
        k += n
    for m, first, count in blocks:
        j = numpy.arange(count)
        col, row = j % CELL_BLOCK, j // CELL_BLOCK
        if turned[k]:
            col, row = row, col
        centre = (at[k] + numpy.stack([col, row], axis=1) * ZERO_CELL) + ZERO_CELL / 2
        polygons = cells[m][first : first + count]
        count_each = totals[m][polygons]
        uvs[m][loop_index(starts[m], totals[m], polygons)] = (
            cell_polygon(numpy.repeat(centre, count_each, axis=0), count_each) / side
        )
        k += 1
    return side, scale * UV_PER_METRE


def cell_polygon(centres: numpy.ndarray, count: numpy.ndarray) -> numpy.ndarray:
    """Corners of n-gons, one per count, in the middles of cells centred on
    the given corner centres (one row per corner)."""
    first = numpy.cumsum(count) - count
    j = numpy.arange(count.sum()) - numpy.repeat(first, count)
    angle = math.pi / 4 + 2 * math.pi * j / numpy.repeat(count, count)
    corners: numpy.ndarray = centres + 1.5 * numpy.stack(
        [numpy.cos(angle), numpy.sin(angle)], axis=1
    )
    return corners


def unwrap(
    context: bpy.types.Context,
    gathered: List[MeshFaces],
    settings: RBRShadowBakeSettings,
    driveline: Optional[Driveline],
) -> UnwrapResult:
    """Straighten the ground along the driveline into ribbons cut into rows,
    and unwrap the rest in nearby clusters of similar strength, scaling each
    island by its strength. Pack them all into one square atlas sized for the
    density asked for, with the cells of faces too weak for an island around
    them. UVs are read and written in bulk in Object Mode; Edit Mode is only
    for Blender's unwrap and pack."""
    density = settings.pixels_per_metre
    margin = settings.margin
    owners = numpy.concatenate(
        [numpy.full(len(g.faces), i, dtype="i") for i, g in enumerate(gathered)]
    )
    faces = numpy.concatenate([g.faces for g in gathered])
    strengths = numpy.concatenate([g.strengths for g in gathered])
    areas = numpy.concatenate([g.areas for g in gathered])
    centres = numpy.concatenate([g.centres for g in gathered])

    # Weak ground still gets the floor resolution, so its lighting reads back
    # smoothly; only its layout changes, not its strength.
    layout = numpy.maximum(strengths, settings.min_pixels_per_metre / density)
    face_weights = areas * (density * layout) ** 2
    celled = connected_weights(gathered, owners, faces, face_weights) < ZERO_CELL**2
    shadowed = numpy.nonzero(~celled)[0]
    unshadowed = numpy.nonzero(celled)[0]
    targets = areas * (layout * UV_PER_METRE) ** 2
    bands = (
        numpy.floor(numpy.log(layout[shadowed]) / math.log(STRENGTH_BAND)).astype("i")
        if len(shadowed)
        else numpy.empty(0, dtype="i")
    )

    ribbons: Dict[int, Ribbon] = {}
    if driveline is not None and len(shadowed):
        loops = corners_along(gathered, owners, faces, shadowed, driveline)
        ribbons = straighten(
            driveline,
            loops,
            shadowed,
            layout[shadowed],
            bands,
            settings.corner_radius,
        )
    straight = numpy.zeros(len(faces), dtype=bool)
    for ribbon in ribbons.values():
        straight[ribbon.faces] = True
    unbent = ~straight[shadowed]
    fallback = shadowed[unbent]
    clusters: List[numpy.ndarray] = []
    for band in numpy.unique(bands[unbent]):
        members = fallback[bands[unbent] == band]
        clusters += [
            members[c]
            for c in partition(centres[members], face_weights[members], CLUSTER_TEXELS)
        ]

    objects = [g.object for g in gathered]
    meshes = [narrow(o.data, bpy.types.Mesh) for o in objects]
    starts, totals, loop_vertices, loop_edges = [], [], [], []
    for mesh in meshes:
        start = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_start", start)
        total = numpy.empty(len(mesh.polygons), dtype="i")
        mesh.polygons.foreach_get("loop_total", total)
        vertex = numpy.empty(len(mesh.loops), dtype="i")
        mesh.loops.foreach_get("vertex_index", vertex)
        edge = numpy.empty(len(mesh.loops), dtype="i")
        mesh.loops.foreach_get("edge_index", edge)
        starts.append(start)
        totals.append(total)
        loop_vertices.append(vertex)
        loop_edges.append(edge)

    def select(members: numpy.ndarray) -> None:
        for m, mesh in enumerate(meshes):
            set_selection(
                mesh,
                starts[m],
                totals[m],
                loop_vertices[m],
                loop_edges[m],
                faces[mine(m, members)],
            )

    def mine(m: int, members: numpy.ndarray) -> numpy.ndarray:
        """The members belonging to mesh m."""
        return numpy.asarray(members[owners[members] == m])

    tool_settings = context.scene.tool_settings  # type: ignore
    previous_sync = tool_settings.use_uv_select_sync
    previous_active = context.view_layer.objects.active  # type: ignore
    previous_selection = [o for o in context.view_layer.objects if o.select_get()]  # type: ignore
    previous_uv = {}
    for mesh in meshes:
        previous_uv[mesh.name] = (
            mesh.uv_layers.active.name if mesh.uv_layers.active else None
        )
        layer = mesh.uv_layers.get(settings.uv_map) or mesh.uv_layers.new(
            name=settings.uv_map
        )
        mesh.uv_layers.active = layer

    # Layers are looked up each time, as Edit Mode invalidates them.
    def read() -> List[numpy.ndarray]:
        out = []
        for mesh in meshes:
            uv = numpy.empty(len(mesh.loops) * 2, dtype="f")
            mesh.uv_layers[settings.uv_map].data.foreach_get("uv", uv)
            out.append(uv.reshape(-1, 2).astype("d"))
        return out

    def write(uvs: List[numpy.ndarray]) -> None:
        for mesh, uv in zip(meshes, uvs):
            mesh.uv_layers[settings.uv_map].data.foreach_set(
                "uv", uv.astype("f").ravel()
            )

    for o in previous_selection:
        o.select_set(False)
    for obj in objects:
        obj.select_set(True)
    context.view_layer.objects.active = objects[0]  # type: ignore
    tool_settings.use_uv_select_sync = True
    try:
        if len(fallback):
            select(fallback)
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.uv.smart_project(
                angle_limit=math.radians(66), island_margin=0.0, scale_to_bounds=False
            )
            bpy.ops.object.mode_set(mode="OBJECT")
        uvs = read()
        cluster_of = numpy.zeros(len(faces), dtype="i")
        for k, cluster in enumerate(clusters):
            cluster_of[cluster] = k
        for m, mesh in enumerate(meshes):
            members = mine(m, fallback)
            scale_uv_islands(
                loop_vertices[m],
                uvs[m],
                starts[m],
                totals[m],
                faces[members],
                cluster_of[members],
                targets[members],
            )

        # Straightened rows go in as islands of their own, at the same scale
        # as the unwrapped ones.
        for ribbon in ribbons.values():
            piece, origins = cut(ribbon, ROW_PIXELS / density, 64 / density)
            placed = (
                ribbon.corners - origins[numpy.repeat(piece, ribbon.count)]
            ) * UV_PER_METRE
            for m in range(len(meshes)):
                in_mesh = owners[ribbon.faces] == m
                if not in_mesh.any():
                    continue
                index = loop_index(starts[m], totals[m], faces[ribbon.faces[in_mesh]])
                uvs[m][index] = placed[numpy.repeat(in_mesh, ribbon.count)]

        # The rest get a small cell each, in spatial order.
        order = (
            unshadowed[
                numpy.concatenate(
                    partition(centres[unshadowed], numpy.ones(len(unshadowed)), 256)
                )
            ]
            if len(unshadowed)
            else numpy.empty(0, dtype="i")
        )
        side, achieved = pack_islands(
            uvs,
            [faces[mine(m, shadowed)] for m in range(len(meshes))],
            [faces[order[owners[order] == m]] for m in range(len(meshes))],
            starts,
            totals,
            loop_vertices,
            density,
            margin,
        )
        write(uvs)
    finally:
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        tool_settings.use_uv_select_sync = previous_sync
        for obj in objects:
            obj.select_set(False)
            mesh = narrow(obj.data, bpy.types.Mesh)
            name = previous_uv.get(mesh.name)
            if name is not None and name in mesh.uv_layers:
                mesh.uv_layers.active = mesh.uv_layers[name]
        for o in previous_selection:
            o.select_set(True)
        context.view_layer.objects.active = previous_active  # type: ignore

    return UnwrapResult(
        side, len(shadowed), len(unshadowed), int(straight.sum()), achieved
    )


def image_name(tint_set: TintSet) -> str:
    return f"RBR Shadow {tint_set.pretty()}"


def existing_image(tint_set: TintSet) -> Optional[bpy.types.Image]:
    return bpy.data.images.get(image_name(tint_set))


def ensure_image(tint_set: TintSet, size: int) -> bpy.types.Image:
    """A blank shadow atlas for the tint set, taking the place of an earlier
    one wherever that was used."""
    name = image_name(tint_set)
    old = existing_image(tint_set)
    image = bpy.data.images.new(name, size, size, alpha=False)
    image.generated_color = (1.0, 1.0, 1.0, 1.0)  # type: ignore
    image[IMAGE_TAG] = True
    if old is not None and old.library is None:
        old.user_remap(image)
        bpy.data.images.remove(old)
        image.name = name
    return image


def light_attribute(tint_set: TintSet) -> str:
    return f"rbr-light-{tint_set.value.lower()}"


def readback_group() -> bpy.types.NodeTree:
    """The geometry nodes group reading each tint set's shadow image back at
    the face corners' shadow UVs. Rebuilt each time, so it follows the
    addon."""
    tree = bpy.data.node_groups.get(READBACK_GROUP)
    if tree is None or tree.library is not None:
        tree = bpy.data.node_groups.new(READBACK_GROUP, "GeometryNodeTree")
    tree.nodes.clear()
    tree.interface.clear()
    tree.interface.new_socket(
        "Geometry", in_out="INPUT", socket_type="NodeSocketGeometry"
    )
    uv_input = tree.interface.new_socket(
        READBACK_UV_MAP, in_out="INPUT", socket_type="NodeSocketString"
    )
    uv_input.default_value = "shadow-uv"
    for tint_set in TintSet:
        tree.interface.new_socket(
            tint_set.pretty(), in_out="INPUT", socket_type="NodeSocketImage"
        )
    tree.interface.new_socket(
        "Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry"
    )
    nodes, links = tree.nodes, tree.links
    group_in = new_node(nodes, bpy.types.NodeGroupInput)
    group_out = new_node(nodes, bpy.types.NodeGroupOutput)
    uv = new_node(nodes, bpy.types.GeometryNodeInputNamedAttribute)
    uv.data_type = "FLOAT_VECTOR"
    links.new(socket(group_in.outputs, READBACK_UV_MAP), socket(uv.inputs, "Name"))
    geometry = socket(group_in.outputs, "Geometry")
    for i, tint_set in enumerate(TintSet):
        image = socket(group_in.outputs, tint_set.pretty())
        texture = new_node(nodes, bpy.types.GeometryNodeImageTexture)
        texture.interpolation = "Linear"
        links.new(image, socket(texture.inputs, "Image"))
        links.new(socket(uv.outputs, "Attribute"), socket(texture.inputs, "Vector"))
        info = new_node(nodes, bpy.types.GeometryNodeImageInfo)
        links.new(image, socket(info.inputs, "Image"))
        has_image = new_node(nodes, bpy.types.ShaderNodeMath)
        has_image.operation = "GREATER_THAN"
        links.new(socket(info.outputs, "Width"), has_image.inputs[0])
        has_image.inputs[1].default_value = 0.0
        # Without an image, nothing is shadowed.
        light = new_node(nodes, bpy.types.GeometryNodeSwitch)
        light.input_type = "RGBA"
        links.new(socket(has_image.outputs, "Value"), socket(light.inputs, "Switch"))
        socket(light.inputs, "False").default_value = (1.0, 1.0, 1.0, 1.0)
        links.new(socket(texture.outputs, "Color"), socket(light.inputs, "True"))
        store = new_node(nodes, bpy.types.GeometryNodeStoreNamedAttribute)
        store.data_type = "FLOAT_COLOR"
        store.domain = "CORNER"
        socket(store.inputs, "Name").default_value = light_attribute(tint_set)
        links.new(geometry, socket(store.inputs, "Geometry"))
        links.new(socket(light.outputs, "Output"), socket(store.inputs, "Value"))
        geometry = socket(store.outputs, "Geometry")
        row: List[bpy.types.Node] = [texture, info, has_image, light, store]
        for n, node in enumerate(row):
            node.location = (200 + 200 * n, -400 * i)
    links.new(geometry, socket(group_out.inputs, "Geometry"))
    group_out.location = (1400, 0)
    return tree


def add_readback(
    obj: bpy.types.Object,
    tree: bpy.types.NodeTree,
    uv_map: str,
    images: Dict[TintSet, bpy.types.Image],
) -> None:
    modifier = next(
        (
            m
            for m in obj.modifiers
            if isinstance(m, bpy.types.NodesModifier) and m.node_group == tree
        ),
        None,
    )
    if modifier is None:
        modifier = narrow(
            obj.modifiers.new(READBACK_GROUP, "NODES"), bpy.types.NodesModifier
        )
        modifier.node_group = tree
    for item in tree.interface.items_tree:
        if (
            not isinstance(item, bpy.types.NodeTreeInterfaceSocket)
            or item.in_out != "INPUT"
        ):
            continue
        if item.name == READBACK_UV_MAP:
            gnodes_input(modifier, item.identifier).value = uv_map
            continue
        for tint_set in TintSet:
            if item.name == tint_set.pretty():
                gnodes_input(modifier, item.identifier).value = images.get(tint_set)


_Node = TypeVar("_Node", bound=bpy.types.Node)


def tag(node: _Node, name: str = SHADOW_TAG) -> _Node:
    node[name] = True
    return node


def wire_shadow(
    material: bpy.types.Material,
    nodes: List[shader_node.ShaderNodeRBR],
    images: Dict[TintSet, bpy.types.Image],
    uv_map: str,
    strength_attribute: str,
    replace: bool,
) -> None:
    """Blend every node's shadows: its shadow texture from the images and its
    colour from what the readback modifier writes, each through a tint set
    node, and its strength from the strength attribute; replacing an earlier
    run's nodes. Inputs fed by something else are left alone."""
    tree = material.node_tree
    assert tree is not None
    for n in [n for n in tree.nodes if is_ours(n)]:
        tree.nodes.remove(n)
    if replace:
        for node in nodes:
            for name in (
                shader_node.SHADER_GB_SHADOW_TEXTURE,
                shader_node.SHADER_GB_COLOR,
                shader_node.SHADER_GB_SHADOW_STRENGTH,
            ):
                for link in list(socket(node.inputs, name).links):
                    tree.links.remove(link)
    for node in nodes:
        node.shadow_mode = "BLEND"
    x, y = nodes[0].location

    def tint_set_node(row: int) -> ShaderNodeRBRTintSet:
        tint = tag(new_node(tree.nodes, ShaderNodeRBRTintSet))
        tint.location = (x - 250, y - 300 - 400 * row)
        return tint

    shadow = tint_set_node(0)
    uv = tag(new_node(tree.nodes, bpy.types.ShaderNodeUVMap))
    uv.uv_map = uv_map
    uv.location = (x - 800, y - 300)
    for i, (tint_set, image) in enumerate(images.items()):
        texture = tag(new_node(tree.nodes, bpy.types.ShaderNodeTexImage))
        texture.image = image
        texture.location = (x - 550, y - 300 - 260 * i)
        tree.links.new(socket(uv.outputs, "UV"), socket(texture.inputs, "Vector"))
        tree.links.new(
            socket(texture.outputs, "Color"), socket(shadow.inputs, tint_set.pretty())
        )
    for n in nodes:
        tree.links.new(
            socket(shadow.outputs, "Color"),
            socket(n.inputs, shader_node.SHADER_GB_SHADOW_TEXTURE),
        )
    if not any(socket(n.inputs, shader_node.SHADER_GB_COLOR).is_linked for n in nodes):
        light = tint_set_node(1)
        for i, tint_set in enumerate(images):
            reader = tag(new_node(tree.nodes, bpy.types.ShaderNodeAttribute))
            reader.attribute_type = "GEOMETRY"
            reader.attribute_name = light_attribute(tint_set)
            reader.location = (x - 550, y - 700 - 120 * i)
            tree.links.new(
                socket(reader.outputs, "Color"), socket(light.inputs, tint_set.pretty())
            )
        for n in nodes:
            tree.links.new(
                socket(light.outputs, "Color"),
                socket(n.inputs, shader_node.SHADER_GB_COLOR),
            )
    if not any(
        socket(n.inputs, shader_node.SHADER_GB_SHADOW_STRENGTH).is_linked for n in nodes
    ):
        strength = tag(new_node(tree.nodes, bpy.types.ShaderNodeAttribute))
        strength.attribute_type = "GEOMETRY"
        strength.attribute_name = strength_attribute
        strength.location = (x - 250, y + 200)
        for node in nodes:
            tree.links.new(
                socket(strength.outputs, "Factor"),
                socket(node.inputs, shader_node.SHADER_GB_SHADOW_STRENGTH),
            )


def feeds(node: bpy.types.Node, target: bpy.types.Node) -> bool:
    """Whether node is upstream of target."""
    seen: Set[str] = set()
    stack = [target]
    while stack:
        n = stack.pop()
        if n == node:
            return True
        if n.name in seen:
            continue
        seen.add(n.name)
        for input in n.inputs:
            for link in input.links:
                stack.append(link.from_node)
    return False


def wire_outputs(material: bpy.types.Material, node: shader_node.ShaderNodeRBR) -> None:
    """EEVEE shows the RBR shader; Cycles, which bakes, gets a diffuse
    surface of its unlit colour unless it already has a surface."""
    tree = material.node_tree
    assert tree is not None
    outputs = [
        n for n in tree.nodes if isinstance(n, bpy.types.ShaderNodeOutputMaterial)
    ]
    for output in outputs:
        if output.target == "ALL" and feeds(node, output):
            output.target = "EEVEE"
    cycles = next((o for o in outputs if o.target == "CYCLES"), None)
    if cycles is not None and socket(cycles.inputs, "Surface").is_linked:
        return
    if cycles is None:
        cycles = tag(
            new_node(tree.nodes, bpy.types.ShaderNodeOutputMaterial), CYCLES_TAG
        )
        cycles.target = "CYCLES"
        cycles.location = (node.location[0] + 500, node.location[1] - 300)
    diffuse = tag(new_node(tree.nodes, bpy.types.ShaderNodeBsdfDiffuse), CYCLES_TAG)
    diffuse.location = (node.location[0] + 300, node.location[1] - 300)
    tree.links.new(
        socket(node.outputs, shader_node.SHADER_GB_OUTPUT_COLOR),
        socket(diffuse.inputs, "Color"),
    )
    tree.links.new(socket(diffuse.outputs, "BSDF"), socket(cycles.inputs, "Surface"))


def target_materials(
    settings: RBRShadowBakeSettings, skipped: Dict[str, int], localise: bool
) -> List[bpy.types.Material]:
    """Materials with near geom blocks to set up, made local when localise is
    on and the settings allow."""
    out = []
    for material in list(bpy.data.materials):
        nodes = geom_block_nodes(material, settings.include_any)
        if not nodes:
            continue
        if not settings.replace_material_inputs and any(
            (s := shadow_source(n)) is not None and not is_ours(s) for n in nodes
        ):
            count(skipped, "materials with a shadow texture")
            continue
        if localise and material.library is not None:
            if not settings.localise_linked_materials:
                count(skipped, "linked materials")
                continue
            material = material.make_local()
        out.append(material)
    return out


def count(skipped: Dict[str, int], reason: str) -> None:
    skipped[reason] = skipped.get(reason, 0) + 1


def target_objects(
    context: bpy.types.Context,
    materials: Set[bpy.types.Material],
    settings: RBRShadowBakeSettings,
    skipped: Dict[str, int],
    unwrapping: bool,
) -> Tuple[List[bpy.types.Object], List[bpy.types.Mesh]]:
    """One object per mesh using the materials, and when unwrapping, the
    meshes whose attribute named like the UV map is to be replaced."""
    objects: List[bpy.types.Object] = []
    taken_over: List[bpy.types.Mesh] = []
    meshes: Set[str] = set()
    view_layer_objects = set(context.view_layer.objects)  # type: ignore
    for obj in bpy.data.objects:
        mesh = obj.data
        if not isinstance(mesh, bpy.types.Mesh) or mesh.name in meshes:
            continue
        if not any(s.material in materials for s in obj.material_slots):
            continue
        reason = None
        if obj.library is not None or mesh.library is not None:
            reason = "linked objects"
        elif obj not in view_layer_objects:
            reason = "objects outside the view layer"
        elif not unwrapping:
            if settings.uv_map not in mesh.uv_layers:
                reason = f"objects without the '{settings.uv_map}' UV map"
        elif settings.uv_map not in mesh.uv_layers:
            if mesh.attributes.get(settings.uv_map) is not None:
                if settings.replace_uv_attribute:
                    taken_over.append(mesh)
                else:
                    reason = f"objects with a non-UV '{settings.uv_map}' attribute"
            if reason is None and len(mesh.uv_layers) >= 8:
                reason = "objects with no free UV map"
        if reason is not None:
            count(skipped, reason)
            continue
        meshes.add(mesh.name)
        objects.append(obj)
    return objects, taken_over


def with_skipped(message: str, skipped: Dict[str, int]) -> str:
    if skipped:
        message += "; skipped " + ", ".join(f"{n} {r}" for r, n in skipped.items())
    return message


def object_mode(operator: bpy.types.Operator, context: bpy.types.Context) -> bool:
    if context.scene is None or context.view_layer is None:
        return False
    if context.mode != "OBJECT":
        operator.report({"ERROR"}, "Switch to Object Mode first")
        return False
    return True


class RBR_OT_unwrap_shadow_uvs(bpy.types.Operator):
    bl_idname = "rbr.unwrap_shadow_uvs"
    bl_label = "Unwrap Shadow UVs"
    bl_description = (
        "Unwrap the faces of near geom blocks into the shadow UV map, each "
        "getting resolution by its shadow strength, and size the atlas to fit"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        if not object_mode(self, context):
            return {"CANCELLED"}
        scene = context.scene
        assert scene is not None
        settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
        active = scene.rbr_scene_settings.get_active_tint_set()
        missing = 1.0 if settings.missing_strength == "ONE" else 0.0
        if not settings.uv_map or not settings.strength_attribute:
            self.report({"ERROR"}, "Name the UV map and strength attribute")
            return {"CANCELLED"}
        skipped: Dict[str, int] = {}
        materials = {
            m: strength_source(
                geom_block_nodes(m, settings.include_any)[0],
                active,
                settings.replace_material_inputs,
                settings.strength_attribute,
            )
            for m in target_materials(settings, skipped, localise=False)
        }
        objects, taken_over = target_objects(
            context, set(materials), settings, skipped, unwrapping=True
        )
        # Every tint set's objects share the UV map, so those hidden (as by
        # switching tint set) are unwrapped too, shown for Edit Mode.
        hidden = [(o, o.hide_get(), o.hide_viewport) for o in objects]
        for obj, _, _ in hidden:
            obj.hide_set(False)
            obj.hide_viewport = False
        try:
            return self.unwrap(context, objects, taken_over, materials, skipped)
        finally:
            for obj, was_hidden, was_disabled in hidden:
                obj.hide_viewport = was_disabled
                obj.hide_set(was_hidden)

    def unwrap(
        self,
        context: bpy.types.Context,
        objects: List[bpy.types.Object],
        taken_over: List[bpy.types.Mesh],
        materials: Dict[bpy.types.Material, Strength],
        skipped: Dict[str, int],
    ) -> OperatorReturn:
        scene = context.scene
        assert scene is not None
        settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
        missing = 1.0 if settings.missing_strength == "ONE" else 0.0
        unseen = [o for o in objects if not o.visible_get()]
        for obj in unseen:
            count(skipped, "objects in hidden collections")
        objects = [o for o in objects if o not in unseen]
        if settings.strength_attribute in materials.values():
            for obj in objects:
                add_strength_attribute(obj, settings.strength_attribute, missing)
        gathered, reshaped = gather_faces(
            objects, materials, missing, context.evaluated_depsgraph_get()
        )
        if not gathered:
            self.report(
                {"WARNING"},
                with_skipped("No near geom block faces to unwrap", skipped),
            )
            return {"CANCELLED"}
        unwrapped = {g.object.data for g in gathered}
        for mesh in taken_over:
            if mesh in unwrapped:
                attribute = mesh.attributes.get(settings.uv_map)
                if attribute is not None:
                    mesh.attributes.remove(attribute)
        driveline_obj = settings.centreline or scene.rbr_scene_settings.driveline
        driveline = (
            sample_driveline(driveline_obj) if driveline_obj is not None else None
        )
        result = unwrap(context, gathered, settings, driveline)
        settings.atlas_size = result.size

        message = (
            f"Unwrapped {result.faces + result.zero_faces} faces for a "
            f"{result.size}² atlas"
        )
        if result.density < settings.pixels_per_metre * 0.99:
            message += (
                f" at {result.density:.1f} pixels per metre, the most that fits "
                f"{MAX_ATLAS}²"
            )
        if driveline is not None:
            message += f"; {result.straightened} straightened along the centreline"
        if reshaped:
            message += (
                f"; {reshaped} objects' modifiers change their faces, so their "
                "strength was read from the mesh"
            )
        self.report({"INFO"}, with_skipped(message, skipped))
        return {"FINISHED"}


class RBR_OT_create_shadow_images(bpy.types.Operator):
    bl_idname = "rbr.create_shadow_images"
    bl_label = "Create Shadow Images"
    bl_description = (
        "Create a blank shadow atlas of the atlas size for each exported tint "
        "set without one, and replace those of another size; atlases of the "
        "right size, and their bakes, are kept"
    )
    bl_options = {"REGISTER", "UNDO"}

    def plan(
        self, context: bpy.types.Context
    ) -> Tuple[List[TintSet], List[TintSet], List[TintSet]]:
        """The exported tint sets whose atlases are missing, of the wrong
        size, and fine."""
        scene = context.scene
        assert scene is not None
        size = scene.rbr_shadow_bake.atlas_size
        missing, wrong, kept = [], [], []
        for tint_set in scene.rbr_scene_settings.selected_tint_sets():
            image = existing_image(tint_set)
            if image is None:
                missing.append(tint_set)
            elif tuple(image.size) != (size, size) or image.is_float:
                # Float atlases, from an earlier version, don't clip like the game.
                wrong.append(tint_set)
            else:
                kept.append(tint_set)
        return missing, wrong, kept

    def invoke(
        self, context: bpy.types.Context, event: bpy.types.Event
    ) -> OperatorReturn:
        _, wrong, _ = self.plan(context)
        if wrong and context.window_manager is not None:
            names = ", ".join(t.pretty() for t in wrong)
            return context.window_manager.invoke_confirm(
                self,
                event,
                title="Replace Shadow Images",
                message=f"Replace the {names} atlas, losing its bake? It no "
                "longer fits the unwrap, or is from an earlier version",
                confirm_text="Replace",
            )
        return self.execute(context)

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        if not object_mode(self, context):
            return {"CANCELLED"}
        scene = context.scene
        assert scene is not None
        size = scene.rbr_shadow_bake.atlas_size
        missing, wrong, kept = self.plan(context)
        for tint_set in missing + wrong:
            ensure_image(tint_set, size)
        parts = []
        for verb, tint_sets in (
            ("created", missing),
            ("replaced", wrong),
            ("kept", kept),
        ):
            if tint_sets:
                parts.append(f"{verb} {', '.join(t.pretty() for t in tint_sets)}")
        self.report({"INFO"}, f"{size}×{size} shadow images: " + "; ".join(parts))
        return {"FINISHED"}


class RBR_OT_add_shadow_readback(bpy.types.Operator):
    bl_idname = "rbr.add_shadow_readback"
    bl_label = "Add Shadow Readback"
    bl_description = (
        "Add a geometry nodes modifier to near geom block objects that reads "
        "each tint set's shadow image back onto their face corners"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        if not object_mode(self, context):
            return {"CANCELLED"}
        scene = context.scene
        assert scene is not None
        settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
        skipped: Dict[str, int] = {}
        materials = set(target_materials(settings, skipped, localise=False))
        objects, _ = target_objects(
            context, materials, settings, skipped, unwrapping=False
        )
        if not objects:
            self.report(
                {"WARNING"}, with_skipped("No unwrapped objects to read back", skipped)
            )
            return {"CANCELLED"}
        images = {t: image for t in TintSet if (image := existing_image(t)) is not None}
        tree = readback_group()
        for obj in objects:
            add_readback(obj, tree, settings.uv_map, images)
        message = f"Added the readback to {len(objects)} objects"
        if not images:
            message += ", with no shadow images to read yet"
        self.report({"INFO"}, with_skipped(message, skipped))
        return {"FINISHED"}


class RBR_OT_wire_shadow_materials(bpy.types.Operator):
    bl_idname = "rbr.wire_shadow_materials"
    bl_label = "Wire Shadow Materials"
    bl_description = (
        "Wire near geom block materials to the shadow images, the readback and "
        "the strength attribute, and give Cycles a diffuse surface to bake"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        if not object_mode(self, context):
            return {"CANCELLED"}
        scene = context.scene
        assert scene is not None
        settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
        tint_sets: List[TintSet] = scene.rbr_scene_settings.selected_tint_sets()
        images = {t: existing_image(t) for t in tint_sets}
        if not settings.strength_attribute:
            self.report({"ERROR"}, "Name the strength attribute")
            return {"CANCELLED"}
        if any(image is None for image in images.values()):
            self.report({"ERROR"}, "Create the shadow images first")
            return {"CANCELLED"}
        skipped: Dict[str, int] = {}
        materials = set(target_materials(settings, skipped, localise=True))
        objects, _ = target_objects(
            context, materials, settings, skipped, unwrapping=False
        )
        used = {
            s.material
            for obj in objects
            for s in obj.material_slots
            if s.material in materials
        }
        for material in used:
            nodes = geom_block_nodes(material, settings.include_any)
            wire_shadow(
                material,
                nodes,
                {t: i for t, i in images.items() if i is not None},
                settings.uv_map,
                settings.strength_attribute,
                settings.replace_material_inputs,
            )
            wire_outputs(material, nodes[0])
        self.report({"INFO"}, with_skipped(f"Wired {len(used)} materials", skipped))
        return {"FINISHED"}


EXPOSURE_CHECK = ".rbr.exposure_check"


def exposure_material() -> bpy.types.Material:
    material = bpy.data.materials.get(EXPOSURE_CHECK)
    if material is not None:
        return material
    material = bpy.data.materials.new(EXPOSURE_CHECK)
    tree = material.node_tree
    assert tree is not None
    tree.nodes.clear()
    diffuse = new_node(tree.nodes, bpy.types.ShaderNodeBsdfDiffuse)
    socket(diffuse.inputs, "Color").default_value = (1, 1, 1, 1)
    output = new_node(tree.nodes, bpy.types.ShaderNodeOutputMaterial)
    tree.links.new(socket(diffuse.outputs, "BSDF"), socket(output.inputs, "Surface"))
    return material


def exposure_compositor() -> bpy.types.NodeTree:
    """Turns pixels magenta where any channel is over 1, which the bake clips."""
    tree = bpy.data.node_groups.get(EXPOSURE_CHECK)
    if tree is not None:
        return tree
    tree = bpy.data.node_groups.new(EXPOSURE_CHECK, "CompositorNodeTree")
    tree.interface.new_socket("Image", in_out="INPUT", socket_type="NodeSocketColor")
    tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    image = socket(new_node(tree.nodes, bpy.types.NodeGroupInput).outputs, "Image")
    separate = new_node(tree.nodes, bpy.types.CompositorNodeSeparateColor)
    tree.links.new(image, socket(separate.inputs, "Image"))
    brightest = socket(separate.outputs, "Red")
    for channel in ("Green", "Blue"):
        maximum = new_node(tree.nodes, bpy.types.ShaderNodeMath)
        maximum.operation = "MAXIMUM"
        tree.links.new(brightest, socket(maximum.inputs, "Value", 0))
        tree.links.new(
            socket(separate.outputs, channel), socket(maximum.inputs, "Value", 1)
        )
        brightest = socket(maximum.outputs, "Value")
    over = new_node(tree.nodes, bpy.types.ShaderNodeMath)
    over.operation = "GREATER_THAN"
    tree.links.new(brightest, socket(over.inputs, "Value", 0))
    socket(over.inputs, "Value", 1).default_value = 1.0
    mix = new_node(tree.nodes, bpy.types.ShaderNodeMix)
    mix.data_type = "RGBA"
    tree.links.new(socket(over.outputs, "Value"), socket(mix.inputs, "Factor"))
    tree.links.new(image, socket(mix.inputs, "A"))
    socket(mix.inputs, "B").default_value = (1, 0, 1, 1)
    tree.links.new(
        socket(mix.outputs, "Result"),
        socket(new_node(tree.nodes, bpy.types.NodeGroupOutput).inputs, "Image"),
    )
    return tree


def checking_exposure(context: bpy.types.Context) -> bool:
    override = context.view_layer.material_override  # type: ignore
    return override is not None and override.name == EXPOSURE_CHECK


def set_viewport_compositor(context: bpy.types.Context, mode: str) -> None:
    wm = context.window_manager
    assert wm is not None
    for window in wm.windows:
        for area in window.screen.areas:
            for space in area.spaces:
                if isinstance(space, bpy.types.SpaceView3D):
                    if mode != "DISABLED":
                        space.shading.type = "RENDERED"
                    space.shading.use_compositor = mode  # type: ignore


class RBR_OT_toggle_exposure_check(bpy.types.Operator):
    bl_idname = "rbr.toggle_exposure_check"
    bl_label = "Check Exposure"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def description(
        cls, context: bpy.types.Context, properties: bpy.types.OperatorProperties
    ) -> str:
        if checking_exposure(context):
            return "Stop checking exposure, so you can bake"
        return (
            "Render everything as the bake would see a white surface, with "
            "anything the bake would clip in magenta"
        )

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        scene = context.scene
        assert scene is not None
        settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
        view_layer = context.view_layer
        assert view_layer is not None
        if checking_exposure(context):
            view_layer.material_override = None
            current = scene.compositing_node_group
            if current is not None and current.name == EXPOSURE_CHECK:
                scene.compositing_node_group = settings.previous_compositor
            settings.previous_compositor = None
            set_viewport_compositor(context, "DISABLED")
        else:
            view_layer.material_override = exposure_material()
            settings.previous_compositor = scene.compositing_node_group
            scene.compositing_node_group = exposure_compositor()
            set_viewport_compositor(context, "ALWAYS")
        return {"FINISHED"}


STAGES = (
    RBR_OT_unwrap_shadow_uvs,
    RBR_OT_create_shadow_images,
    RBR_OT_add_shadow_readback,
    RBR_OT_wire_shadow_materials,
)


def draw(ui: bpy.types.UILayout, context: bpy.types.Context) -> None:
    scene = context.scene
    if scene is None:
        return
    settings: RBRShadowBakeSettings = scene.rbr_shadow_bake
    ui_split(ui, "UV Map").prop(settings, "uv_map", text="")
    ui_split(ui, "Strength Attribute").prop(settings, "strength_attribute", text="")
    ui_split(ui, "Geom Blocks").prop(
        settings, "include_any", text="Include Any Distance"
    )

    def value(ui: bpy.types.UILayout, label: str, text: str) -> None:
        row = ui_split(ui, label).row()
        row.alignment = "LEFT"
        row.label(text=text)

    def draw_atlas(ui: bpy.types.UILayout) -> None:
        resolution = ui_split(ui, "Pixels per Metre").column(align=True)
        resolution.prop(settings, "pixels_per_metre", text="Full Strength")
        resolution.prop(settings, "min_pixels_per_metre", text="Minimum")
        ui_split(ui, "Margin").prop(settings, "margin", text="")
        ui_split(ui, "Missing Strength").row().prop(
            settings, "missing_strength", expand=True
        )
        ui_split(ui, "Centreline").prop(
            settings, "centreline", text="", placeholder="Driveline"
        )
        ui_split(ui, "Corner Radius").prop(settings, "corner_radius", text="")
        ui_split(ui, "UV Attribute").prop(
            settings, "replace_uv_attribute", text="Replace Non-UV"
        )
        ui.operator(RBR_OT_unwrap_shadow_uvs.bl_idname, text="Unwrap", icon="UV")
        size = settings.atlas_size
        value(ui, "Atlas Size", f"{size} × {size}")
        stale = [
            image.name
            for t in TintSet
            if (image := existing_image(t)) is not None
            and tuple(image.size) != (size, size)
        ]
        if stale:
            Checks(errors=[f"{', '.join(stale)} isn't {size} × {size}"]).draw(ui)
        ui.operator(
            RBR_OT_create_shadow_images.bl_idname,
            text="Create Images",
            icon="IMAGE_DATA",
        )

    def draw_setup(ui: bpy.types.UILayout) -> None:
        ui.operator(
            RBR_OT_add_shadow_readback.bl_idname,
            text="Set Up Geometry Node Samplers",
            icon="MODIFIER",
        )
        ui_split(ui, "Linked").prop(
            settings, "localise_linked_materials", text="Make Local"
        )
        ui_split(ui, "Inputs").prop(
            settings, "replace_material_inputs", text="Replace Existing"
        )
        ui.operator(
            RBR_OT_wire_shadow_materials.bl_idname,
            text="Set Up Materials",
            icon="NODE_MATERIAL",
        )

    def draw_bake(ui: bpy.types.UILayout) -> None:
        tint_set = scene.rbr_scene_settings.get_active_tint_set()
        value(ui, "Tint Set", tint_set.name.title())
        if str(scene.render.engine) != "CYCLES":
            row = ui.row()
            row.alignment = "CENTER"
            row.alert = True
            row.label(text="Baking needs the Cycles render engine", icon="ERROR")
        checking = checking_exposure(context)
        ui.operator(
            RBR_OT_toggle_exposure_check.bl_idname,
            icon="SHADING_RENDERED",
            depress=checking,
        )
        ui_split(ui, "Margin").prop(settings, "bake_margin", text="")
        row = ui.row(align=True)
        row.enabled = not checking
        row.operator(RBR_OT_prepare_for_shadow_texture_bake.bl_idname, text="Prepare")
        bake = row.operator("object.bake", text="Bake", icon="RENDER_STILL")
        bake.type = "DIFFUSE"
        bake.pass_filter = {"DIRECT", "INDIRECT"}
        bake.use_selected_to_active = False
        bake.target = "IMAGE_TEXTURES"
        bake.use_clear = True
        bake.margin_type = "ADJACENT_FACES"
        bake.margin = settings.bake_margin

    panel(ui, "shadow_atlas", "Set Up Texture Atlas", draw_atlas)
    panel(ui, "shadow_setup", "Set Up Geometry", draw_setup)
    panel(ui, "shadow_bake", "Bake", draw_bake)


@bpy.app.handlers.persistent  # type: ignore
def repack_shadow_atlases(*args: object) -> None:
    """Packed images keep what they held when packed, so a bake since then is
    packed again on save."""
    for image in bpy.data.images:
        if image.get(IMAGE_TAG) and image.library is None and image.is_dirty:
            image.pack()


def register() -> None:
    bpy.app.handlers.save_pre.append(repack_shadow_atlases)
    bpy.utils.register_class(RBRShadowBakeSettings)
    bpy.types.Scene.rbr_shadow_bake = bpy.props.PointerProperty(
        type=RBRShadowBakeSettings
    )
    for stage in STAGES:
        bpy.utils.register_class(stage)
    bpy.utils.register_class(RBR_OT_toggle_exposure_check)


def unregister() -> None:
    bpy.utils.unregister_class(RBR_OT_toggle_exposure_check)
    for stage in reversed(STAGES):
        bpy.utils.unregister_class(stage)
    del bpy.types.Scene.rbr_shadow_bake
    bpy.utils.unregister_class(RBRShadowBakeSettings)
    if repack_shadow_atlases in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(repack_shadow_atlases)
