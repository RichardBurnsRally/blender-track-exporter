# Unreleased

## Fixed

- **UV Velocity on other object types.** UV Velocity is now only exported for
  Geom Blocks and Water Objects. Export warns and drops it elsewhere, as the
  game crashes with it on a Super Bowl.
- **Scrolling water without specular.** A Water Object's UV Velocity animation
  only runs in game with a specular texture, so one without gets a blank
  specular texture on export.
