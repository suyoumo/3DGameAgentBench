# Tideglass Bastion 3D — CP2 Model Input

## Task

Continue developing the existing game from the previous checkpoint. Preserve every previously implemented requirement unless this checkpoint explicitly changes or removes it.

Keep all first-checkpoint functionality, and strictly standardize the tide phases as follows: low tide from 0–4 seconds, rising tide from 4–6 seconds, high tide from 6–9 seconds, and falling tide from 9–12 seconds. If the existing implementation differs, correct these boundaries first. Then add a cyclic road network on a 2m grid. Its nodes are n/e/s/w, ne/se/sw/nw, and N/E/S/W: respectively the four main-direction cells at 2m, the four diagonal cells, and the four anchors at 4m. A floor costs 2 driftwood and can only be built adjacent to the survival pod or an existing floor. A pillar costs 1 driftwood and 1 salt crystal and can only be built on a floor. The completed road, including r0, has 13 nodes, 16 edges, and 4 cycles.

To build a road, press B directly to pick up a floor blueprint or G to pick up a pillar blueprint; no other menu must be opened first. Each time a blueprint is picked up, the build cursor begins at the survival pod, r0. The Up/Down/Left/Right arrow keys move the cursor one 2m cell north/south/west/east respectively. Press Enter to place at the current cell and Escape to cancel. After each placement attempt, the blueprint is put away, and the player must press B or G again before the next build. Teach this interaction through a natural in-game tutorial, the cursor, and explanations for invalid actions.

Exactly 8 water cells require pillars during high tide: the four diagonal connectors ne/se/sw/nw and the four anchors N/E/S/W. The four main-direction cells n/e/s/w are land and do not require pillars. The high-tide offline and blocking rules apply only to water cells on which a floor has actually been built and which have therefore become road nodes. Unbuilt seabed remains open ground, and the player must still be able to cross it normally and collect resources. Any of the 8 built water cells without a pillar must show clear offline feedback and block the character. Duplicate cells, disconnected cells, off-grid positions, and insufficient materials must all be rejected atomically. The player must ultimately be able to reach all four anchors along online roads.

## Shared Implementation Constraints

- Delivery: The primary application file is `index.html`. The workspace already contains the read-only Three.js r185 runtime files `three.module.min.js` and `three.core.min.js`. In a `type=module` script, import it directly with `import * as THREE from './three.module.min.js'`. Do not inline, copy, modify, or repackage either runtime through a Blob, and do not depend on network resources.
- Determinism: Use a fixed timestep. `Math.random` and all other random sources are prohibited. The same initial page and input sequence must produce the same result.
- Input and viewport: The viewport is fixed at 1280×800. All keyboard and mouse events are received by `window` and drive the game through one unified input path.
- Real objects: Rendering, collision, interaction, inventory, timers, graph structures, combat, and the HUD must all come from the same live game objects. Do not maintain shadow state detached from the real world.
- Playability and tolerance: Use procedural geometry or the provided open-source assets to maintain a coherent art style. Keep the survival pod low or partially transparent so it does not obscure the character or the northern road. Tutorials, shortcut hints, and construction panels must not cover the central play area. Settings must allow the HUD, tutorial, tools, and status text to switch completely between Chinese and English. Provide interaction prompts, reasons for invalid actions, danger warnings, and countdowns. Distance and timing checks must allow normal human operating tolerance, and scene interactions must use the three-dimensional objects and camera view currently visible to the player.

## Delivery

Complete the implementation in the existing workspace and keep `index.html` as the primary application file.
