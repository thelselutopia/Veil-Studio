# Precinct service corridor. A bay of cast concrete, 4 m wide from one form joint to the next.
slurry = "#888e8b"             # cool grey cement
soot = "#343536"               # carbon on damp surfaces
run = 0.64                     # seepage over the upper lip
pour = 0.38                    # cold joint, measured from the ceiling
scuff = 0.79                   # top of the cart and boot band

v = tiles(count=(1, 1), gap=0, bevel=0, align="edge").uv.y
form = planks(count=(4, 1), direction="y", joints=False, width_var=0, gap=0.0014, bevel=0.0018,
              wear=0.1, height_var=0.34, seed=21)
c = cast_concrete(size=0.007, holes=0.47, patchy=0.68, ties=[(0.5, 0.5)], repeat=(4, 3),
                  tie_size=0.012, joint_at=pour, crumbled=0.57, sandy=0.58, rough=0.71, cloudy=0.45, seed=6)
d = fine_detail(size=0.026, pits=0.08, specks=0.45, bumps=0.09, patchy=0.68, seed=9)
# Slight raised fins where paste crept between the shutter boards.
fins = form.edge * (0.35 + 0.65 * d.tint)
body = mix(slurry, "#aa9980", c.sand * 0.43) * (0.5 + c.tone) * (0.86 + 0.27 * d.tone)
body = body * (0.93 + 0.14 * tile_random(form.id, seed=35).value) * (1 - 0.21 * fins)
body = mix(body, "#34312d", 0.9 * c.holes)

# The drain seeps along the ceiling. Condensation below form ties picks up iron.
rain = water_stains(surface=c.tone, length=0.36, width=0.115, strength=run, streaky=0.65,
                    uneven=0.81, grain=0.53, wander=0.11, seed=3)
seam = water_stains(source=c.drips, surface=c.tone, length=0.15, width=0.025, strength=0.82,
                    streaky=0.7, grain=0.48, uneven=0.66, seed=19)
iron = water_stains(source=c.ties, surface=c.tone, length=0.076, width=0.012, strength=0.72, seed=29)
damp = max(rain.out, seam.out)
stained = mix(body, soot, 0.88 * damp)
stained = mix(stained, "#75432c", 0.59 * iron.out * (1 - c.holes))
rough = 0.75 + 0.12 * d.tint + 0.08 * c.sand - 0.36 * damp - 0.08 * iron.out

# Cart rims scrape sideways along the wall. Rubber transfers on the high spots.
film = fbm(freq=9, octaves=6, gain=0.69, seed=41)
kick = (v + (film - 0.5) * 0.09).smoothstep(scuff, scuff + 0.09)
track = scratches(density=kick, count=188, bundle_size=4, bundle_width=0.019, fan=3,
                  length=(0.038, 0.16), width=0.005, width_var=0.65, angle_spread=18,
                  breakup=0.63, curve=0.11, taper=0.51, profile="round", seed=11)
boot = scratches(density=kick, count=129, length=(0.013, 0.074), width=0.009, width_var=0.57,
                 angle_spread=94, curve=0.7, breakup=0.3, profile="round", seed=13)
soiled = kick * (0.37 + 0.46 * film.levels(0.36, 0.69))
close = mix(stained, "#414038", soiled)
abrasion = track * (1 - c.holes)
rubber = boot * (1 - c.holes)
wall = c.height + 0.088 * d.height + 0.073 * fins - 0.09 * abrasion
material(tile="x", tile_size=4, relief=0.0085, ao_radius=0.023,
         base=surface(albedo=close, roughness=rough - 0.12 * soiled, height=wall), layers=[
    layer("cart scrapes", surface(albedo="#b4ab93", roughness=0.89), mask=0.68 * abrasion, small=True),
    layer("rubber", surface(albedo="#282729", roughness=0.57), mask=0.92 * rubber, small=True),
])
