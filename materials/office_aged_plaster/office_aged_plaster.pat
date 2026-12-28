# Office plaster. One bay across, ceiling at the top of the map.
taupe = "#bdab91"          # distemper over a lime skim
smoke = 0.41               # years of nicotine, strongest near the ceiling
leak = 0.37                # strength of dried tea-coloured stains
fissure = 0.004          # hairline width at the widest break

v = tiles(count=(1, 1), gap=0, bevel=0, align="edge").uv.y
cloud = fbm(freq=4, octaves=6, gain=0.58, seed=19)
floatwork = aniso_noise(scale=(13, 28), octaves=4, seed=12)
lime = fine_detail(size=0.034, specks=0.3, pits=0.084, cracks=0.13, bumps=0.23, patchy=0.74, seed=8)
skim = 0.30 * cloud + 0.23 * floatwork + 0.39 * lime.height

# Settlement at the lintel and skirting. A little dust collects in either lip.
a = crack_line(start=(0.21, -0.03), end=(0.357, 0.446), width=fissure, branches=4,
               branch_length=0.105, jagged=0.74, wiggle=0.62, taper=0.56, seed=61)
b = crack_line(start=(0.74, 1.02), end=(0.82, 0.723), width=fissure * 0.86, branches=2,
               branch_length=0.068, jagged=0.67, wiggle=0.72, seed=43)
c = crack_line(start=(0.694, 0.247), end=(0.943, 0.14), width=fissure * 0.7, branches=2,
               jagged=0.82, branch_length=0.064, seed=92)
fracture = max(a.depth, b.depth, c.depth)
dust = max(fracture, 0.3 * lime.cracks, 0.45 * lime.pits)

# Slow water wicking into a porous coat leaves a narrow ochre rim as it dries.
seepage = water_stains(surface=lime.tone, length=0.19, width=0.19, strength=0.62,
                       streaky=0.31, grain=0.17, uneven=0.84, wander=0.45, seed=65)
reach = seepage.wet + (cloud - 0.5) * 0.16 + (lime.tint - 0.5) * 0.08
rim = reach.smoothstep(0.14, 0.19) * (1 - reach.smoothstep(0.19, 0.22))
tea = leak * (seepage.out * 0.91 + rim * 0.45)
haze = smoke * (0.64 * (1 - v.smoothstep(0.0, 0.56)) + 0.36 * cloud.levels(0.27, 0.71))
body = mix(taupe, "#8e6538", haze) * (0.68 + 0.31 * cloud + 0.21 * lime.tone + 0.12 * floatwork)
body = mix(mix(body, "#7c4c27", tea), "#524034", 0.83 * dust)
burnish = max(reach.smoothstep(0.12, 0.78), 0.45 * haze)
material(tile_size=4, tile="x", relief=0.008, ao_radius=0.015,
         base=surface(albedo=body, roughness=0.78 + 0.15 * lime.tint + 0.062 * dust - 0.193 * burnish,
                      height=skim - 0.45 * fracture))
