from typing import Optional

import bpy

from ..gpu.clouds import draw_clouds
from ..shaders import sky
from ..types import CloudName, OperatorReturn, SurfaceType

# The textures of a clouds ini, in the order the game reads them.
CLOUD_TEXTURES = [
    ("clear", "Clear"),
    ("clouded", "Clouded"),
    ("overcast", "Overcast"),
    ("partly_clouded", "Partly Clouded"),
    ("precipitation", "Precipitation"),
    ("clear02", "Clear 02"),
    ("precipitation_pc", "Precipitation PC"),
]


def refresh_sky(context: bpy.types.Context) -> None:
    scene = context.scene
    if scene is None or scene.world is None:
        return
    surface_type = scene.rbr_scene_settings.get_active_surface_type()
    cloud_name = CloudName[scene.world.rbr_world_settings.cloud_name]
    draw_clouds(surface_type, cloud_name)
    sky.set_clouds_images()


def _update_cloud_image(
    _self: bpy.types.PropertyGroup, context: bpy.types.Context
) -> None:
    refresh_sky(context)


def _cloud_image(label: str) -> bpy.props.PointerProperty:  # type: ignore
    return bpy.props.PointerProperty(
        name=label, type=bpy.types.Image, update=_update_cloud_image
    )


class RBRCloudTextures(bpy.types.PropertyGroup):
    clear: _cloud_image("Clear")  # type: ignore
    clouded: _cloud_image("Clouded")  # type: ignore
    overcast: _cloud_image("Overcast")  # type: ignore
    partly_clouded: _cloud_image("Partly Clouded")  # type: ignore
    precipitation: _cloud_image("Precipitation")  # type: ignore
    clear02: _cloud_image("Clear 02")  # type: ignore
    precipitation_pc: _cloud_image("Precipitation PC")  # type: ignore


class RBRCustomClouds(bpy.types.PropertyGroup):
    """The stage's own cloud textures. An empty damp or wet slot uses the dry
    image, and an empty dry slot the game's own texture."""

    dry: bpy.props.PointerProperty(type=RBRCloudTextures)  # type: ignore
    damp: bpy.props.PointerProperty(type=RBRCloudTextures)  # type: ignore
    wet: bpy.props.PointerProperty(type=RBRCloudTextures)  # type: ignore

    def textures(self, surface_type: SurfaceType) -> RBRCloudTextures:
        textures: RBRCloudTextures = getattr(self, surface_type.to_string())
        return textures

    def has_images(self) -> bool:
        return any(
            getattr(self.textures(s), attr) is not None
            for s in SurfaceType
            for attr, _ in CLOUD_TEXTURES
        )

    def image(
        self, surface_type: SurfaceType, cloud_name: CloudName
    ) -> Optional[bpy.types.Image]:
        slot = cloud_name.texture_name().removeprefix("US_").lower()
        image: Optional[bpy.types.Image] = getattr(self.textures(surface_type), slot)
        if image is None and surface_type is not SurfaceType.DRY:
            image = getattr(self.dry, slot)
        return image


class RBR_OT_refresh_sky(bpy.types.Operator):
    """Redraw the sky's clouds, after editing or reloading a cloud image"""

    bl_idname = "rbr.refresh_sky"
    bl_label = "Refresh Sky"

    def execute(self, context: bpy.types.Context) -> OperatorReturn:
        refresh_sky(context)
        return {"FINISHED"}


def register() -> None:
    bpy.utils.register_class(RBRCloudTextures)
    bpy.utils.register_class(RBRCustomClouds)
    bpy.utils.register_class(RBR_OT_refresh_sky)


def unregister() -> None:
    bpy.utils.unregister_class(RBR_OT_refresh_sky)
    bpy.utils.unregister_class(RBRCustomClouds)
    bpy.utils.unregister_class(RBRCloudTextures)
