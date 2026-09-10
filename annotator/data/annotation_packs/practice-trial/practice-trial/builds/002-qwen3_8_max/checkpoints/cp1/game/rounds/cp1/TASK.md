# Tideglass Bastion 3D — CP1 Model Input

## Task

Implement Tideglass Bastion from scratch. The scene is a 48×48-meter alien reef, with the survival pod at r0=(0,0) and the yellow diver spawning at (0,3). On the first frame, the character, mask, backpack, locator ring, pod body, and all three resource types must be clearly visible. The survival pod shell has physical collision, but each of its north, east, south, and west sides has a clearly visible doorway that can be passed through directly. When the diver approaches the pod along any of the four main axes, they must be able to pass through the corresponding doorway rather than being blocked by one solid circular collider. W/S/A/D move along world -z/+z/-x/+x respectively at 4m/s. The camera follows the character from a fixed rear oblique angle.

Driftwood, salt crystal, and luminous algae are located at (-4,2), (4,2), and (0,-4), respectively. Press E within 2m to collect them; collection must also succeed while standing at the exact center of a resource. Each collection grants 60, 56, and 56 units respectively, and the resource respawns at the same location after 4 seconds. The recycler begins broken and oxygen decreases by 10 per second. Within 2.5m of the survival pod, press F and spend 2 salt crystal and 2 luminous algae to repair it. After repair, oxygen does not drain within 4m of the pod and decreases by 2 per second outside that range. Reaching zero oxygen causes failure. While paused with P, the character, oxygen, tide, day-night cycle, and resource respawn all freeze. The tide has a fixed 12-second cycle: low tide from 0–4 seconds, rising tide from 4–6 seconds, high tide from 6–9 seconds, and falling tide from 9–12 seconds. The day-night cycle lasts 9 seconds.

## Shared Implementation Constraints

- Delivery: The primary application file is `index.html`. The workspace already contains the read-only Three.js r185 runtime files `three.module.min.js` and `three.core.min.js`. In a `type=module` script, import it directly with `import * as THREE from './three.module.min.js'`. Do not inline, copy, modify, or repackage either runtime through a Blob, and do not depend on network resources.
- Determinism: Use a fixed timestep. `Math.random` and all other random sources are prohibited. The same initial page and input sequence must produce the same result.
- Input and viewport: The viewport is fixed at 1280×800. All keyboard and mouse events are received by `window` and drive the game through one unified input path.
- Real objects: Rendering, collision, interaction, inventory, timers, graph structures, combat, and the HUD must all come from the same live game objects. Do not maintain shadow state detached from the real world.
- Playability and tolerance: Use procedural geometry or the provided open-source assets to maintain a coherent art style. Keep the survival pod low or partially transparent so it does not obscure the character or the northern road. Tutorials, shortcut hints, and construction panels must not cover the central play area. Settings must allow the HUD, tutorial, tools, and status text to switch completely between Chinese and English. Provide interaction prompts, reasons for invalid actions, danger warnings, and countdowns. Distance and timing checks must allow normal human operating tolerance, and scene interactions must use the three-dimensional objects and camera view currently visible to the player.

## Delivery

Complete the implementation in the existing workspace and keep `index.html` as the primary application file.
