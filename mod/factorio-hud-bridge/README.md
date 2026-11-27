# Factorio HUD Bridge

Tiny companion mod for the external [Factorio HUD](../../README.md). Every half-second
it writes the player's current focus to `script-output/factorio-hud/state.json`:

- `entity` — selected (or opened) crafting entity: name, type, current recipe,
  **effective** `crafting_speed` and `productivity_bonus` (already including modules,
  beacons and research), installed modules.
- `player` — surface + force (so the HUD can filter planet-specific recipes).
- `research` — current research + progress (reserved for a future "finish current
  research in N minutes" view).

The mod never draws UI inside the game. All logic is in the external HUD.

## Install

```bash
./scripts/install_mod.sh
```

That symlinks `mod/factorio-hud-bridge` into `~/Library/Application Support/factorio/mods`,
so edits to `control.lua` take effect on the next save-load (or `/c game.reload_mods()`
in a dev session with cheats enabled).

Enable the mod in-game (Mods → factorio-hud-bridge → enabled), load a save, and the
external HUD's "Follow in-game" toggle will light up when the mod starts writing state.
