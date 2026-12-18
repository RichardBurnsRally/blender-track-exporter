# Unreleased

- **Baking Tools** — the bake's **Margin** is now a setting of its own in the
  Bake step, and the unwrap's **Margin** defaults to 3 pixels rather than 2,
  to stop shadows bleeding between islands. Unwrap and bake again to pick up
  the wider margin.
- Collision meshes without the `no-auto-spawn` or `no-auto-spawn-if-flipped`
  face attributes no longer warn on export.
