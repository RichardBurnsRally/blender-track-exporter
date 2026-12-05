"""Geom Block shaders gained the Shadow Strength input and the hidden Shadow
Blend one.

Detected from the node trees rather than the file's version, so it runs once
on any file still built without it."""

import bpy

from ..shaders.refresh import refresh_all_rbr_shaders
from ..shaders.shader_node import (
    SHADER_GB_SHADOW_BLEND,
    SHADER_GB_SHADOW_STRENGTH,
    mesh_type_to_shader_name,
)
from ..types import RBRMeshMaterialType


def needs_migration() -> bool:
    name = mesh_type_to_shader_name(RBRMeshMaterialType.GEOM_BLOCK)
    for tree in bpy.data.node_groups:
        if tree.library is not None:
            continue
        if tree.name != name and not tree.name.startswith(name + "."):
            continue
        names = {
            item.name
            for item in tree.interface.items_tree
            if isinstance(item, bpy.types.NodeTreeInterfaceSocket)
        }
        if not {SHADER_GB_SHADOW_STRENGTH, SHADER_GB_SHADOW_BLEND} <= names:
            return True
    return False


def migrate(context: bpy.types.Context) -> None:
    if not needs_migration():
        return
    refresh_all_rbr_shaders(context)
    print("RBR Addon: added shadow inputs to geom block shaders")
