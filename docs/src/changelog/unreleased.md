# Unreleased

## New

- **Blended shadows.** Geom Blocks' **Shadows** setting can **Blend** from
  the vertex colour's value to the shadow texture by **Shadow Strength**,
  keeping the colour's hue and saturation. Export bakes the blend into the
  vertex colours and shadow maps.
- **Shadow bake setup.** **Baking Tools** has five steps to set up near geom
  blocks for baking and bake them: unwrap them into a square shadow atlas,
  sized by shadow strength (which geometry nodes can write), create an atlas
  per tint set, add a geometry nodes modifier reading the bake back onto the
  vertices, wire the materials to them, and bake. **Check Exposure** shows
  where your lights are bright enough for the bake to clip.
- **Split LBS for NGP** export option, on by default. It writes the stage's
  geometry to a `.lb2` next to the `.lbs`, as NGP's `splitlbs` tool does, so
  NGP can load big stages. See [Exporting](../exporting.md#options).
- **Centre stage** export option, on by default. It moves the exported stage
  across the ground, never up or down, so the driveline is centred on the
  origin, which keeps the physics precise. See
  [Exporting](../exporting.md#options).
- **Altitude Marker.** An Empty assigned under **Track Objects**, with an
  **Altitude**. Export moves the stage up or down so the marker is at that
  height, which NGP shows as the altitude. See
  [Scene Settings](../scene-settings.md#track-objects).
- **Custom Clouds.** Image slots under **World Settings ▸ Track Settings**
  for the stage's own cloud textures, per surface type. Export writes them
  with the stage, so they don't replace the game's clouds on other stages.
  See [World Settings](../world-settings.md#custom-clouds).

## Changed

- **Shadow maps are repacked on export.** The texels each exported triangle
  reads are packed into new shadow maps, with nearby triangles sharing one,
  whatever shadow images they came from. Each tint set only carries the
  shadows its own geometry uses.

## Fixed

- **Too many collision meshes.** Export now reports an error when a stage has
  more than 8192 shape collision meshes, the most the game takes.
- **Scaled interactive objects.** An interactive object with a scale other
  than 1 is now an export error, as the game resets the scale to 1 as soon as
  the car touches it.
- **UV Velocity on other object types.** UV Velocity is now only exported for
  Geom Blocks and Water Objects. Export warns and drops it elsewhere, as the
  game crashes with it on a Super Bowl.
- **Scrolling water without specular.** A Water Object's UV Velocity animation
  only runs in game with a specular texture, so one without gets a blank
  specular texture on export.
