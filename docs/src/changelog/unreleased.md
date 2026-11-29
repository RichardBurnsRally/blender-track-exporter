# Unreleased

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
