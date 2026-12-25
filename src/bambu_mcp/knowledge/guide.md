# Bambu Studio: slicing and control guide for the {{PRINTER}}

This guide is for choosing settings when slicing for the user's **{{PRINTER}}** ({{NOZZLE}} mm nozzle, {{SIZE}}).

Each section lists its setting keys on a `keys:` line. Pass those exact keys in `slice_model(overrides=...)`. Values are strings or numbers; booleans are `0`/`1`. The default values given here are for a 0.4 mm nozzle; `lookup_setting` shows the real value for this printer.

**Defaults:**
- Process: `{{PROCESS}}`
- Filament: `{{FILAMENT}}`
- Plate: {{PLATE}}

---

### Orientation
keys: (use `orient` in slice_model, and `analyze_model`)

Choose orientation before anything else. It decides strength, supports, finish and success rate. Priorities, roughly in order:

1. **A large flat face on the bed.** More contact means fewer adhesion failures.
2. **Fewest overhangs steeper than ~45° from vertical**, so supports can be avoided or minimised. Bridges up to ~10–15 mm are usually fine without support.
3. **Strength.** Layers are the weak direction. Parts break *between* layers, so orient so the main load runs *along* layers, not pulling them apart. Example: a hook or bracket printed lying flat is much stronger than one printed standing up.
4. **Cosmetics.** The top surface is the smoothest face; the bottom takes the plate's texture (textured PEI leaves a matte, grainy finish). Supported faces come out rough.
<!-- if bed-y -->
5. **Tall and thin is risky on this printer.** The bed moves front to back and shakes the part, which wobbles tall, narrow ones. Above roughly 4:1 height-to-base, lay the part down, or add a brim and slow down.
<!-- end -->
<!-- if bed-z -->
5. **Tall and thin parts** still need a good footing, though the bed only moves up and down. Above roughly 6:1 height-to-base, add a brim or lay the part down.
<!-- end -->

`analyze_model` scores candidate rotations by overhang area and bed contact. `orient="auto"` lets Bambu Studio choose. Pass an explicit `(x, y, z)` rotation in degrees when you have a reason.

### Supports
keys: enable_support, support_type, support_threshold_angle, support_on_build_plate_only, support_top_z_distance, support_object_xy_distance, support_interface_top_layers, support_style, tree_support_branch_angle, support_base_pattern, independent_support_layer_height, enable_support_ironing

**Turning supports on:**
- `enable_support` (default `0`): set `1` when there are overhangs flatter than the threshold, or unsupported islands that start mid-air.
- `support_type`:
  - `tree(auto)` (default) is best for organic shapes, figurines, and overhangs scattered around the model. It touches the model less, removes easily and uses less filament.
  - `normal(auto)` is better for large flat overhangs (shelves, ceilings), where it gives a flatter underside.
  - The `(manual)` variants only support areas painted in Studio's GUI; they're not useful headless.

**Where supports go:**
- `support_threshold_angle` (default `30`): faces closer to horizontal than this get support. Raise to 40–45 to support less. Bambu printers handle 45° overhangs well with PLA.
- `support_on_build_plate_only`: `1` stops supports from starting on top of the model. Use it when supports on the model would scar a visible surface.

**How easily supports come off:**
- `support_top_z_distance` (default `0.2`): the gap between support and model. Larger gaps make supports easier to remove but leave a rougher underside.
- `support_object_xy_distance` (default `0.35`): the sideways gap between support and the model's walls.
- `support_interface_top_layers` (default `2`): dense layers under the model. More layers give a nicer underside but harder removal.

**Material notes:**
- PETG fuses strongly to PLA-style supports. Increase `support_top_z_distance` to 0.25–0.3, or use a support material such as `Bambu Support For PLA-PETG` in a second AMS slot.

### Brim, skirt and raft (bed adhesion)
keys: brim_type, brim_width, brim_object_gap, skirt_loops, raft_layers, elefant_foot_compensation

**Brim:**
- `brim_type` options:
  - `auto_brim` (default): Studio adds a brim when it thinks one is needed (small footprints, warping-prone materials).
  - `outer_only`: always adds a brim around the outside.
  - `brim_ears`: small discs at sharp corners only; good for boxy parts that lift at the corners.
  - `no_brim`
  - `outer_and_inner` / `inner_only`: also brim the holes.
- `brim_width` (default `5` mm): 3–5 for small parts, 8–10 for tall or thin parts and warping materials.
- `brim_object_gap` (default `0.1`): increase to ~0.15–0.2 if the brim is hard to peel off cleanly.

**When to force a brim (`outer_only`):**
- Tall, narrow parts.
- Small contact area (< ~3 cm²).
- Sharp corners on long parts.
- PETG, TPU, ABS or ASA.

**Other adhesion settings:**
- `skirt_loops` (default `0`): a priming outline that doesn't touch the part; it only shows whether the first layer is good.
- `raft_layers` (default `0`): prints a sacrificial base. Rarely needed. Last resort for very warping materials or poor bottoms; it leaves a rough underside.
- `elefant_foot_compensation`: shrinks the first layer slightly to counter squish. Raise it a little if the bottom edge flares.

<!-- if eject -->
### Auto-eject (pushing the part off the bed)
keys: (use `eject` in slice_model), brim_type, brim_width

The user switched this on for every print, unless they say no for one. After the print, the heaters go off, the bed cools for 20 minutes (25 with a brim), and the nozzle comes down behind the parts and pushes them off the front.

**Brims:**
- A brim holds the part down harder, so use one only when the print needs it: `brim_ears` or a 3–5 mm `outer_only` rather than 8–10 mm. Never drop a brim a tall or thin part needs, because a failed print is worse than a part that stays put.
- The nozzle passes above the brim (0.2 mm thick), so the brim has to leave with the part. Bits that tear off stay on the plate. Look for them in the next `check_build_plate`.

**Short parts:**
- Under 1 mm tall: no eject, because the nozzle would scrape the plate.
- 1–5 mm: only the nozzle tip pushes, at half the part's height (at most 1 mm). Large thin flat parts hold on hardest and may not release; tell the user.

**When it isn't added** (the summary's `eject.why`):
- Plates other than Textured PEI, TPU, parts over 240 mm tall, or end G-code that isn't the stock one.
- Parts too far back: the head needs 73 mm of free bed behind anything taller than about 4 mm. Parts are moved forward automatically if there's room; otherwise try `orient` with the long side left to right.

**Before printing:** the space in front of the printer must be clear, since the bed moves out over it and the part drops there. The purge line at the front edge stays on the plate.

**Try it first:** `eject="dry_run"` makes every move above the part without touching it.

<!-- end -->
### Print sequence (by layer vs by object)
keys: print_sequence, extruder_clearance_height_to_rod, extruder_clearance_max_radius

**The two modes:**
- `by layer` (default) prints every object one layer at a time.
- `by object` finishes each object completely before starting the next.

**Why use `by object`:**
- One failure doesn't ruin the whole plate.
- Fewer stringing travels between parts.
- On multi-colour jobs, it avoids per-layer swaps across all parts.

**Limits for `by object` on this printer:**
- The toolhead needs clearance. Objects must be at least `extruder_clearance_max_radius` ({{RADIUS}} mm) apart from each other's printed area.
- Every object except the last printed must be shorter than `extruder_clearance_height_to_rod` ({{ROD}} mm), or the gantry hits it.
- Studio refuses to slice if these aren't met. Then use by layer, fewer objects, or shorter objects.
- Best for several small, short parts.

### Layer height and quality presets
keys: layer_height, initial_layer_print_height

Pick a process preset rather than changing `layer_height` alone. The presets tune speeds and cooling to match.

For this printer: {{PRESETS}}.

- **Extra Fine / Fine / High Quality** (thin layers): miniatures and fine detail; very slow.
- **Optimal**: visible curved surfaces, a nicer finish; somewhat slower than Standard.
- **Standard**: most parts.
- **Strength**: functional parts; more walls and infill.
- **Draft / Extra Draft** (thick layers): big, simple parts; fast, with visible layer lines.

`initial_layer_print_height` (default `0.2`): keep it. A thicker first layer is more forgiving of bed unevenness.

### Walls, top and bottom shells
keys: wall_loops, top_shell_layers, bottom_shell_layers, wall_generator, wall_sequence, precise_outer_wall, detect_thin_wall

**Walls:**
- `wall_loops` (default `2`): walls add strength more efficiently than infill. Use 3–4 for functional or mechanical parts, 4–6 for parts that will be screwed, threaded or sanded.

**Shells:**
- `top_shell_layers` (default `5`) and `bottom_shell_layers` (default `3`): raise the top count if the top surface shows infill through it ("pillowing"), especially with low infill.

**Wall generation:**
- `wall_generator`:
  - `classic` (default) uses fixed-width walls.
  - `arachne` varies the line width; better for thin features, lettering and tapered walls.
- `wall_sequence`: `inner wall/outer wall` (default) is best for overhangs; `outer wall/inner wall` gives better dimensional accuracy.
- `precise_outer_wall`: `1` improves dimensional accuracy of outer walls.
- `detect_thin_wall`: helps very thin walls print at all.

### Infill
keys: sparse_infill_density, sparse_infill_pattern, infill_wall_overlap

**Density** (`sparse_infill_density`, default `15%`):
- 10–15% for display parts.
- 20–30% for general functional parts.
- 40%+ only for parts under compression.
- Beyond that, add walls instead.

**Pattern** (`sparse_infill_pattern`, default `grid`):
- `gyroid`: strong in every direction and good for flexible materials; slightly slower.
- `cubic` / `adaptivecubic`: good all-round.
- `lightning`: minimal, only supports the top surfaces; for display parts only.
- `grid` crosses itself, which can occasionally cause nozzle bumps.

### Top surface finish and seams
keys: ironing_type, top_surface_pattern, bottom_surface_pattern, seam_position, seam_slope_type, fuzzy_skin, enable_support_ironing

**Ironing** (`ironing_type`, default `no ironing`):
- `top` makes flat top faces glassy smooth by re-passing the hot nozzle.
- Adds time; only worth it for visible flat tops.

**Seams:**
- `seam_position`: where each layer's loop starts and ends.
  - `aligned` (default) makes one visible seam line.
  - `back` puts the seam on the back of the part.
  - `random` scatters it, which looks fuzzy.
  - `nearest` is fastest.
- `seam_slope_type`: `external` or `all` gives a "scarf" seam that hides the seam bump on smooth cylinders.

**Texture:**
- `fuzzy_skin`: `none` / `external` / `all`. A rough textured surface; good for hiding layer lines on grips.

### Speed and cooling
keys: outer_wall_speed, inner_wall_speed, sparse_infill_speed, initial_layer_speed, travel_speed, default_acceleration, filament_max_volumetric_speed, fan_min_speed, fan_max_speed, close_fan_the_first_x_layers, enable_overhang_bridge_fan, overhang_fan_speed, slow_down_layer_time

Bambu's presets are already tuned for speed. Change them only for a reason.

**Speed:**
- **Tall or thin parts** can wobble. Lower `outer_wall_speed` (e.g. 120) and `default_acceleration` (e.g. 4000) for a better finish and fewer knock-overs.
- `filament_max_volumetric_speed` caps flow, and is the real speed limiter for each material. Lower it if the nozzle under-extrudes (Bambu PLA Basic is 21 mm³/s; generic or silk PLA is lower).

**Cooling:**
- `slow_down_layer_time`: small layers slow down so they can cool. Raise it for tiny parts that melt into blobs.
- Fan: PLA wants strong cooling. PETG wants less (around 30–60%) for better layer bonding. ABS and ASA want very little.

### Prime tower and multi-colour (AMS)
keys: enable_prime_tower

- With more than one filament, Studio purges into a prime tower and/or "flush into infill".
- `enable_prime_tower`: keep `1` for multi-colour; it prevents colour bleeding and ooze on the part.
- Single-colour prints don't need it (Studio skips it automatically).
- AMS slots are matched to the filaments when the print is sent. TPU and very brittle or wet filaments shouldn't go through an AMS unless the filament and the AMS both say they support it; use the external spool holder.

### Materials
keys: nozzle_temperature, nozzle_temperature_initial_layer, textured_plate_temp, hot_plate_temp, cool_plate_temp, eng_plate_temp, curr_bed_type

**Plate (`plate` / `curr_bed_type`):**
- Options: `Textured PEI Plate`, `Cool Plate`, `Engineering Plate`, `High Temp Plate`, `Cool Plate (SuperTack)`.
- The plate type sets the bed temperature from the filament profile. Choosing the wrong one gives the wrong bed temperature.

**Materials:**
- **PLA**: easiest. Bed 55–65 °C on textured PEI, no glue needed.
<!-- if enclosed -->
  - In an enclosed printer, open the door or take the lid off for PLA: trapped heat softens the filament and clogs the nozzle.
<!-- end -->
- **PETG**: stronger and more heat-resistant.
  - Bed 70 °C.
  - Less fan.
  - Strings more.
  - Sticks *too* well to smooth PEI, so use textured PEI or glue stick.
- **TPU**: flexible.
  - External spool, unless the filament and the AMS both say otherwise.
  - Slow.
  - No or minimal retraction.
<!-- if open -->
- **ABS / ASA / PC / nylon / CF**: warp badly without an enclosure. This printer is open, so expect corner lifting and cracking on anything bigger than a few cm.
  - If attempted: big brim, no drafts, raised bed temperature.
<!-- end -->
<!-- if enclosed -->
- **ABS / ASA / PC / nylon / CF**: this printer is enclosed, which helps a lot. Keep the door shut, use a brim on big parts, and let the chamber warm up first.
  - ABS and ASA smell and give off fumes: good ventilation.
  - Nylon and other damp-prone filaments need drying first.
<!-- end -->
  - Carbon or glass fibre filaments wear out brass and stainless nozzles: they need a hardened nozzle, 0.4 mm or larger.

### Printer controls (through Bambu Studio's Device tab)
keys: (control tools: get_status, pause_and_hold, resume_print, stop_print, set_temperature)

**Status the printer reports:**
- State, progress %, current/total layer, remaining time
- Nozzle and bed temperature and their targets
- Error messages Bambu Studio shows

**Controls:**
- **Pause** parks the toolhead and stops extrusion. On resume, it continues at the same layer. Keep the bed heated during a pause: if the bed cools, the part can release or shift, and the resumed layers won't line up.
- **Stop** cancels the print permanently. It can't be resumed.
- **Temperatures** can be changed mid-print. This printer's limits: nozzle {{NOZZLE_MAX}} °C, bed {{BED_MAX}} °C.
- **Bed levelling** (in the send dialog): runs automatic mesh levelling before the print. Left as the user has it in Bambu Studio unless they ask.
- **Timelapse**: left as the user has it in Bambu Studio unless they ask.

### Spotting print failures from the camera
keys: (monitoring: check_print)

Compare the camera frame with the expected render at the same layer:

| What you see | Means | Action |
|---|---|---|
| Tangled loose strands, no defined part ("spaghetti") | Part detached, or a support failed | Pause |
| Part missing or shifted from its expected spot on the bed | Knocked loose | Pause |
| Layers offset sideways partway up (a step) | Layer shift | Pause |
| Part height stopped growing while progress advances; nozzle moving with no new material | Clog or out of filament | Pause |
| A blob of plastic around the nozzle | Blob of death | Pause |
| Minor stringing, small cosmetic blemishes, slight colour or lighting difference | Not a failure | Leave it |

The camera view and the render won't match perfectly. The render is an approximation and the bed moves. Only act on clear, structural differences.
