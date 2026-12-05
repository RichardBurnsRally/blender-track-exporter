# Materials & Shading

The addon ships custom **RBR shader nodes** so that material previews in
Blender almost exactly match in-game rendering, while also carrying the extra
data the export needs.

## RBR shader nodes

In the Shader Editor, the **Add** menu has an **RBR Nodes** submenu:

- **RBR Shader** — the main node for a surface. Its **Surface** output must
  reach the material's EEVEE output (a Material Output targeting EEVEE or All).
  Materials that don't are treated as ordinary Blender materials, and faces
  using them aren't exported. **Type** picks the geometry type: Geom Block,
  Object Block, Reflection Object, Water Object, Super Bowl, Interactive Object
  Visual or Clipping Plane. Each type has its own inputs.
- **RBR Tint Set** — routes a different input per tint set (**Morning**,
  **Noon**, **Evening**, **Overcast**), for colours and values (such as the
  vertex colour) and a Geom Block's **Shadow Texture**, because tint sets are
  entirely separate stages. Every tint set you export needs its input
  connected.
- **RBR Texture** — the texture node for the shader's texture inputs (diffuse
  and specular). Its **Texture** output carries the texture's colour and alpha
  together, so each texture is one link. Also holds
  [physical material maps](./physical-materials.md).
- **UV Velocity** — scrolls a texture's UVs over time for UV animation. Put it
  between a UV Map (or Attribute) node and an RBR Texture's **UV** input and set
  **UV Velocity**; leave that socket unconnected. Exported for Geom Block and
  Water Object.
- **RBR Sky** — used on the World, wired up automatically when you set up a
  weather (see [World Settings](./world-settings.md)). Allows previewing sky
  and cloud settings directly.

Colour and value inputs on the RBR Shader take an Attribute node (type
**Geometry**), an RGB or Value node, or nothing (the socket value is used).
Reroutes and node groups are followed, so shading can live in a group shared
between materials. A Geom Block's **Shadow Texture** takes a plain Image
Texture node.

### Geometry type options

- **Geom Block** — **Geom Block Type** is **Near**, **Far** or **Any**. A Near
  geom block can **Generate Collision Mesh** (the ground the car drives on), and
  then optionally be **Collision Mesh Only**, which skips the visual geometry.
  Collision meshes get a **Collision Shading** input (default 0.5) that is
  written per vertex into the collision mesh. A Geom Block's **Shadows**
  setting multiplies its **Color** by its **Shadow Texture**, as the game
  does, or blends between them by **Shadow Strength**. The shadow bake setup
  also uses **Shadow Strength** to decide how much shadow map each face gets. See
  [Shadows](./shadows.md).
- **Object Block** — **Object Block Type** is **Near**, **Far** or **Both**.

For every type except Geom Block and Clipping Plane, the material's **Backface
Culling** setting is exported: turn it off for double-sided faces.

### Example setups

A Geom Block with one texture, the vertex colour as **Color** and the vertex
alpha as **Blend**:

![A Geom Block with one texture and vertex colour](images/shader-geom-block.png)

Every Geom Block input in use: **Texture 2** blended over **Texture 1** by
**Blend**, a specular texture with its strength from an attribute, and a
baked shadow image on its own UV map:

![A Geom Block using two textures, specular and a shadow texture](images/shader-geom-block-full.png)

An Object Block, such as a bush, with its vertex colour and alpha. The
**Vertex Sway** inputs set how it sways in the wind in game:

![An Object Block with vertex colour and sway](images/shader-object-block.png)

A different vertex colour per tint set, through an **RBR Tint Set** node:

![Vertex colour chosen per tint set](images/shader-tint-set.png)

A scrolling texture, such as water: a **UV Velocity** node between the UV map
and the RBR Texture:

![A Water Object texture scrolled by UV Velocity](images/shader-uv-velocity.png)

## RBR Texture node

The top row picks the texture: browse existing textures, rename it, see how
many materials share it (click the number to make a single-user copy), or
unlink it. Below that:

- **Format** — the DXT compression used on export: **DXT1 (opaque)** (the
  default), **DXT1 (1-bit alpha)**, **DXT3 (sharp alpha)** or **DXT5 (smooth
  alpha)**. The viewport previews alpha the way the chosen format will store it.
- **Mipmap Levels** — 0 generates a full chain down to 1×1.
- **Pass through DDS** — only shown when every image of the texture is a
  `.dds` file. Ticked, the files go into the export exactly as they are instead
  of being re-encoded. **Mipmap Levels** still applies: when the track loads,
  the game generates the levels a file lacks and drops any beyond it, so a
  `.dds` with no mipmaps works. **Format** still sets how alpha is drawn, and
  must match the files: a DXT1 Format for DXT1 files, DXT3 for DXT3, DXT5 for
  DXT5. The export reports an error if it doesn't, if the files differ in
  format or size, or if an image has unsaved changes in Blender. Swap in an image that isn't a
  `.dds` and the texture is re-encoded again.
- **Road Surface (diffuse only)** — off, the texture has a **Dry**, **Damp** and
  **Wet** image. On, it has one per surface type and age (**Dry/New** …
  **Wet/Worn**), for textures that should change as the track wears. Only the
  surface types ticked in [Scene Settings](./scene-settings.md) are exported,
  and each of them needs an image. A road texture missing some ages of a
  surface type gets a warning, and the game uses another age of that surface
  instead.
- A **Suggested size** warning appears when an image isn't a power of two.
- **Mirror** / **Clamp** **U** / **V** — texture addressing instead of repeat.
  Only shown when the texture feeds an Object Block, Super Bowl or Interactive
  Object Visual shader. A second texture must use the same settings as the
  first.
- **Edit Material Maps** — opens the
  [physical material editor](./physical-materials.md).

On export, textures whose images and settings are identical are written once.
An image whose file is missing is reported as an error. The texture name
`rbr_blend_guard` is reserved.

## Previewing conditions

The active tint set and surface drive what these nodes display, so switching
**Active Tint Set** or **Active Surface** in
[Scene Settings](./scene-settings.md) updates the preview.

## Surface (collision) materials

Visual materials are separate from the **physical** materials that determine
grip, sound and the particles the car throws up. Those are painted per texture
with the material-map editor — see
[Physical Materials (Collision)](./physical-materials.md).

## Switching shaders per instance

One material can use a different RBR Shader per instance or object, for
example Super Bowl for distant scattered trees and Object Block for near ones.
Put an **Index Switch** node (type **Shader**) between the Material Output and
the RBR Shader nodes, one RBR Shader per input. The viewport shows each
instance with the shader it picks, and the export does the same.

The switch's **Index** comes from an **Attribute** node's **Factor** or
**Alpha** output, rounded down: 0 picks the first input, 1 the second, and
so on. An index outside the inputs is an export error. Leave **Index**
unconnected to always pick one input.

The Attribute node's type decides where the value comes from, in this order:

- **Instancer** — an attribute stored on the instances by geometry nodes
  (**Store Named Attribute** on the **Instance** domain; with nested
  instancing, the innermost level that has it), then a custom property on the
  instancer object, then a custom property on the object or its mesh, then 0.
- **Object** — a custom property on the object or its mesh, then 0.

For example, to make distant trees Super Bowl: in the scatter's geometry
nodes, store a Boolean `superbowl` on the Instance domain from a distance
comparison:

![A scatter storing superbowl on its instances](images/switch-scatter.png)

Then in the tree material, connect an Instancer Attribute node named
`superbowl` to the Index Switch, with the Object Block shader on input 0 and
the Super Bowl shader on input 1:

![A tree material switching between Object Block and Super Bowl](images/switch-material.png)

The switch must come straight after the Material Output (reroutes and node
groups aside). A plain **Switch** or **Menu Switch** in front of RBR shaders is
an export error, as are particle instances and, for now, attributes stored by
objects inside an instanced collection.
