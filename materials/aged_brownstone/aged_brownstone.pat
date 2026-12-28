# Aged Brooklyn brownstone • 2 m square. Six courses of dressed sandstone.
# Buff mineral weeps and coal wash cross bed joints. Sediment layers stop at each cut.
dressing = 0.013  # width of the hand-cut bevel
age = 0.29        # damage to the edges of the ashlar
flaking = 0.067   # share of weather-softened face lost
stain = 0.62      # strength of soot streaks

blocks = ashlar(count=(3, 6), course_var=0.063, length_var=0.22, row_offset=0.48,
                bevel=dressing, gap=0.0042, wear=age, height_var=0.13, corner=0.003, seed=410)
s = stone_faces(id=blocks.id, size=0.052, joint=0.0038, proud=0.16, broken=0.13,
                uneven=0.17, layered=0.28, pitted=0.16, rough=0.29, ragged=0.21,
                worn=0.28, cracks=0.15, seed=411)
j = fill_joints(s.height, id=s.id, size=0.052, fill=0.41, smear=0.13, grain=0.0018,
                shrunk=0.37, sag=0.36, film=0.28, seed=412)
sand = fine_detail(id=s.piece, size=0.019, specks=0.67, pits=0.2, cracks=0.17, vary=0.83, seed=413)
# The grain of each block runs on its own bedding plane.
axis = vec2(tile_random(s.piece, seed=414).value - 0.5, tile_random(s.piece, seed=415).value - 0.5)
beds = aniso_noise(scale=(9, 179), octaves=3, gain=0.56, seed=416).warp(amount=0.008, freq=5, seed=417)
beds = beds.warp(by=axis, amount=0.37) - 0.5
flaws = max(s.holes, sand.pits, sand.cracks)
h = 0.52 * j.height + 0.36 * blocks.height + (0.018 * sand.height + 0.022 * beds - 0.024 * flaws) * j.stone
scales = peel_off(h, id=s.piece, amount=flaking, size=0.026, stretch=2.2, edges=0.76,
                  rough=0.84, curl=0.11, seed=418)
h = h + 0.054 * scales.height * j.stone

brown = palette(id=s.piece, colors=[(0,"#714a39"),(0.28,"#80533f"),(0.56,"#684738"),
                 (0.8,"#593930"),(0.94,"#905e46")], pieces=0.71, size=0.12, speckle=0.38, seed=419)
brown = brown * (0.71 + 0.59 * s.tone) * (0.68 + 0.65 * sand.tone + 0.4 * beds) * (1 - 0.55 * flaws)
mortar = "#675648" * (0.53 + j.tone) * (1 - 0.64 * j.holes)
rock = mix(mortar, mix(brown, "#ab7550", 0.33 * scales.gone), j.stone)
w = weather(h, id=s.piece, amount=0.43, wear=0.42, settle=0.96, run_length=0.29,
            run_width=0.006, scale=0.011, seed=420)
seep = fbm(freq=7, octaves=6, gain=0.62, seed=421).smoothstep(0.46, 0.62)
runs = trickle((1 - j.stone) * seep, length=0.21, width=0.0063, spacing=0.009, chance=0.49,
               variation=0.81, halo=3.8, meander=0.004, seed=422)
wash = water_stains(source=blocks.edge * (1 - seep), surface=sand.tone,
                    length=0.23, width=0.09, strength=0.85, streaky=0.67, seed=423)
wet = fbm(freq=4, octaves=6, gain=0.6, seed=424).smoothstep(0.37, 0.63)
rain = max(w.runs * (0.31 + 0.62 * wet), wash.out, 0.69 * runs.halo)
salts = max(runs.out, 0.31 * runs.halo, j.film * seep) * (0.28 + sand.tint)
soot = max(0.92 * w.grime, rain) * stain
stone = mix(rock * (0.77 + 0.42 * w.drift), "#302925", soot) * (1 - 0.33 * rain)

material(tile_size=2, relief=0.023, base=surface(albedo=stone, metallic=0, height=h,
    roughness=0.736 + 0.16 * sand.tint - 0.39 * rain), layers=[
    layer("exposed stone", surface(albedo="#ad7859", roughness=0.85), mask=w.worn * j.stone * 0.19),
    layer("mineral traces", surface(albedo="#cca87d", roughness=0.89), mask=salts * 0.57, small=True),
])
