# Exporting

Export writes your scene to RBR's native track files in the chosen directory.

## Running an export

Either:

- **Scene Properties ▸ RBR Scene Settings ▸ Export Settings ▸ Export**, or
- **File ▸ Export ▸ RBR Track (.trk, .lbs, ...)**.

Before it will run you need to set **Export To** to one of the directories
registered in the [preferences](./installation.md#setting-up-export-directories),
and that directory must exist on disk.

Export always uses the evaluated scene, so modifiers are applied. Objects
hidden in the viewport are still exported; to leave an object out, put it in a
collection that is excluded from the view layer. Export also sets the scene's
colour management view transform to **Standard**.

## Options

These sit above the **Export** button in Export Settings:

- **Compress textures** (on by default) — turn off for a faster export and a
  bigger textures archive. See [Scene Settings](./scene-settings.md).
- **Split LBS for NGP** (on by default) — writes the stage's geometry (its
  visible objects, geom blocks and object blocks) to a `.lb2` next to the
  `.lbs`, as NGP's `splitlbs` tool does. NGP then loads big stages without
  needing one huge block of memory. The game can't load a split stage without
  NGP. With this off, any `.lb2` left from an earlier export is deleted,
  because NGP would otherwise load the old geometry from it.
- **Centre stage** (on by default) — moves the stage across the ground so the
  middle of the driveline's bounding box is at the origin of the exported
  files, rounded to whole metres. Far from the origin, the physics loses
  precision. Only the exported files move, not the scene.
- **Keep existing pacenotes** (off by default) — takes the pacenotes from the
  `.dls` files already in the export folder instead of the driveline. Use this
  after editing pacenotes in another tool. Start, splits, finish and end of
  stage still come from the driveline, as does everything else in the `.dls`.
  The export warns if there's no `.dls` to keep them from, if the driveline
  changed since the last export (kept pacenotes are placed by distance along
  it, so they may have shifted), or if kept pacenotes are past the end of the
  driveline.
- **Simplify shadows (experimental)** (off by default) — makes the stage
  smaller at the cost of a slower export. See [Shadows](./shadows.md).

## What gets written

Export creates a folder named `<Track ID>-<Track Name>` in the export
directory, and writes into it:

- `Tracks<ID>.ini`, `TrackSettings<ID>.ini` and `TextureFilenameMap<ID>.ini`.
- For each enabled tint set, `track-<ID>_<M|N|E|O>` with the extensions `.trk`,
  `.dls`, `.fnc`, `.lbs`, `.col`, `.mat` and `.ini` (and `.lb2` when **Split
  LBS for NGP** is on), plus the textures archive
  `track-<ID>_<M|N|E|O>_textures.rbz`.
- A `CustomData` folder, only if fences use custom textures.

Re-exporting overwrites these files.

## Errors and warnings

The result is reported in the status bar, and any messages are collected into
**Errors** and **Warnings** sub-panels under Export Settings (they only appear
when there is something to show):

- **Errors** mean the export failed — fix them and re-export.
- **Warnings** are non-fatal; the export still completes.

Each message has a **magnifier** button. Clicking it jumps the viewport to the
offending object (selecting it and framing it) and, where relevant, selects the
faces, vertices or curve points involved, the material, and the specific shader
node in the Shader Editor. If the object only exists as an instance, it jumps
to the instancer instead. This is the fastest way to track down what a message
refers to.

After a clean export, load the track in-game to test it.

If you come across a case where the exported stage causes the game to crash,
please report it.
