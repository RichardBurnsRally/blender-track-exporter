# Shadows

RBR stages carry baked shadows, either into textures or into mesh vertex
colours. The addon gives you helpers to bake them per tint set, and an
export-time pass to keep the shadow data small.

## Blending vertex and texture shadows

A Geom Block's **Shadows** setting picks how its **Color** and **Shadow
Texture** combine:

- **Multiply** (the default) multiplies them, as the game does. Imported
  stages use it.
- **Blend** splits the light in **Color** into its value (brightest channel)
  and its hue and saturation. **Shadow Strength** blends from that value to
  the shadow texture: 0 uses only the colour's value, 1 only the shadow
  texture, which then supplies the light's value. The hue and saturation tint
  either way, for coloured lighting the greyscale shadows can't carry. Keep
  strength high close to the road, where shadows need detail, and let it fall
  to 0 further away, where vertex colours are enough.

The game has no such blend, so export bakes it in:

- Triangles with strength 0 at every corner get no shadow map; their colour
  is exported as it is.
- Other triangles keep the colour's hue and saturation in the vertex colour,
  and get the blend of its value and the shadow texture baked into their
  shadow map.

Strength itself isn't exported (the game doesn't use it). Specular is only
shadowed where a triangle has a shadow map, as in game.

## Setting up a shadow bake

**Scene Settings ▸ Tint Sets ▸ Baking Tools** sets up every Near Geom Block
for baking its shadows, and bakes them, in five steps grouped in three
sections: **Set Up Texture Atlas** (Unwrap and Create Images, done together),
**Set Up Geometry** (Set Up Geometry Node Samplers and Set Up Materials, done
once) and **Bake**. Run them in order; you can run any of them again on its
own. The settings at the top apply to every step: the **UV Map** to unwrap into
(default `shadow-uv`), the **Strength Attribute**, and **Geom Blocks ▸ Include
Any Distance** to set up Geom Blocks of type Any too (Far Geom Blocks are never
set up).

1. **Unwrap** unwraps the faces using those materials into the **UV Map**.
   Each face gets about **Pixels per Metre ▸ Full Strength** times its
   **Shadow Strength** of resolution, with **Margin** pixels between islands.
   The ground beside the **Centreline** curve is unrolled into straight rows,
   which pack tightly. Leave it empty to use the driveline, or pick the curve
   your road was built along, which follows the road more closely. Bends
   tighter than **Corner Radius** (default 10 m), steep or overhanging ground,
   ground too far round a bend and anything past the curve's ends are
   unwrapped as usual instead; a smaller **Corner Radius** straightens more of
   the tight bends. There, nearby faces of similar
   strength are unwrapped together, so islands keep the shape of the ground.
   Wherever the strength changes by more than half again, a new island starts.
   Faces with little or no strength still get **Pixels per Metre ▸ Minimum**
   (default 0.5), unwrapped with the rest, so their lighting reads back
   smoothly; it isn't exported. Where that leaves a piece of mesh under 16
   pixels, such as a stray face, each face gets a tiny island of its own
   around the others instead. Islands are packed by their shapes, so smaller
   ones fill the gaps around and inside bigger ones. The atlas is square,
   sized to fit, at most 16384×16384; past that, everything gets less
   resolution. Islands only form where faces share vertices, so merge your
   ground mesh's vertices by distance first if it's split into separate
   faces.

   Where **Shadow Strength** isn't fed by anything, it's read from the
   **Strength Attribute** (default `shadow-strength`, the one imported stages
   have), added to meshes without one, filled with **Missing Strength**; paint
   it to say where shadows need detail. It's read after the object's
   modifiers, so a geometry nodes modifier can write it, for example fading
   it with distance from the driveline, as long as no modifier changes the
   faces.
2. Then **Atlas Size** shows the size the unwrap chose. **Create Images**
   makes a blank atlas of that size, `RBR Shadow <Tint Set>`, for each
   exported tint set that has none. Atlases already that size are kept, with
   their bakes. Ones of another size, for example after unwrapping again, no
   longer fit, and are replaced wherever they're used, after asking. Atlases
   are packed into the .blend when you save, so a bake is kept without any
   files on disk.
3. **Set Up Geometry Node Samplers** adds an `RBR Shadow Readback` geometry nodes
   modifier to each unwrapped object. It reads each tint set's atlas back at
   the face corners into `rbr-light-<m|n|e|o>`. It updates as soon as you
   bake, and you can build on those attributes in your own geometry nodes.
4. **Set Up Materials** wires each material's **Shadow Texture** to
   the atlases and its **Color** to the readback attribute, through RBR Tint
   Set nodes, and its **Shadow Strength** to the **Strength Attribute**, and
   sets its **Shadows** to **Blend**. The RBR Shader's output is set to EEVEE,
   and Cycles, which bakes, gets a Diffuse BSDF of the shader's **Unlit
   Color** unless the material already has a Cycles output in use. Linked
   materials are made local first, unless **Linked ▸ Make Local** is off.
5. **Bake** bakes the **active tint set**, shown at the top of the step.
   *Prepare* finds materials whose RBR shader takes its **shadow texture**
   from the active tint set, selects those objects, and makes the shadow image
   the active bake target. *Bake* runs Cycles' bake into those images: diffuse
   lighting only (direct and indirect, no colour), with a margin filled from
   adjacent faces wide enough for the unwrap's **Margin** and the small cells.
   It needs the Cycles render engine; the step says so otherwise. Bake each
   tint set you support by switching the **Active Tint Set** and repeating.

   Before baking, *Check Exposure* shows whether your lights are too bright.
   The viewport renders every surface white, so it shows the light the bake
   would store, and turns magenta wherever that's over 1, which the bake
   clips. Turn it off again to bake.

Every step skips materials whose **Shadow Texture** is already fed by
something else, and wiring leaves **Color** and **Shadow Strength** alone
where something else feeds them. Turn on **Inputs ▸ Replace Existing** (under
Set Up Geometry) to disconnect those and wire the bake in instead (handy on
imported stages); unwrapping follows it too, to know which materials get set
up. Objects with a non-UV attribute of the **UV Map**'s name, such as imported
stages' `shadow-uv`, are skipped unless **UV Attribute ▸ Replace Non-UV**
(under Set Up Texture Atlas) is on. Linked objects are skipped too. Hidden objects, such as other tint sets' after switching the **Active
Tint Set**, are set up all the same, as every tint set shares the one UV map;
only **Bake** works on the active tint set alone.

Unwrapping again moves every face, so create the images again and rebake.

## What gets exported

Shadow images are only the source of the shadows: export repacks the texels
every exported triangle reads into new shadow maps, however many shadow images
they came from. Triangles that are close together in the world share a shadow
map, so they can be drawn together. Each shadow map is greyscale, taking the
brightest of each pixel's red, green and blue, has power-of-two sides of at
most 4096, and goes in the tint set's textures archive (`.rbz`). A shadow image
that can't be read (for example, its file is missing) is an export error.

## Simplifying shadows on export

Shadow maps are bulky. **Scene Settings ▸ Export Settings ▸ Simplify shadows
(experimental)** (off by default) makes the exporter deduplicate and atlas them
for each tint set, on top of the repacking. It's slower, and the result should
be checked in game.

While it's on, two thresholds appear, both as a fraction of full brightness:

- **Dedup Threshold** (default `0.08`) — how different two shadow triangles may
  be and still share one patch.
- **Gradient Threshold** (default `0.04`) — how far a shadow triangle may stray
  from a smooth gradient and still be collapsed to one.

The remaining patches are packed into atlases of at most 4096×4096; anything
beyond that spills into further atlases.

See [Exporting](./exporting.md).
