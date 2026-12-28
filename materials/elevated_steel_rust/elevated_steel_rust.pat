# Brooklyn El • 960 mm of a riveted splice on the weather side of a plate girder.
# Twin files of 38 mm button heads on a 120 mm pitch flank the lap.
uv = tiles(count=(1,1), gap=0, bevel=0, align="edge").uv
row = tiles(count=(1,8), gap=0, bevel=0, align="edge").uv
xx = abs(uv.x - 0.5)
dx = xx - 0.06
dy = (row.y - 0.5) / 8
rr = (dx * dx + dy * dy) * 2500
cap = (1 - rr.smoothstep(0.0,1.10)) * (1 - 0.12 * rr.clamp(0,1))
toe = rr.smoothstep(0.58,0.96) * (1 - rr.smoothstep(1.07,1.56))
lap = 1 - xx.smoothstep(0.103,0.109)
joint = xx.smoothstep(0.099,0.107) * (1 - xx.smoothstep(0.107,0.116))
steel = 0.34 * lap + 0.47 * cap - 0.05 * toe - 0.031 * joint

# A rolled finish under layers of brushed enamel. Water sits around the rivet feet.
mill = aniso_noise(scale=(10,317), octaves=3, gain=0.61, seed=1121)
wash = aniso_noise(scale=(56,5), octaves=4, gain=0.66, seed=1122)
cloud = fbm(freq=6, octaves=7, gain=0.58, seed=1123)
grain = fine_detail(size=0.009, specks=0.44, bumps=0.42, pits=0.31, cracks=0.14, seed=1124)
damp = max(toe, joint, (cloud + 0.32 * (wash - 0.5)).smoothstep(0.47,0.73))
film = peel_off(steel, density=damp, amount=0.155, size=0.044, rough=0.76, edges=0.27, curl=0.83, seed=1125)
scab = colonies(density=max(toe, joint, film.gone), amount=0.56, size=0.027, levels=4,
                stretch=1, direction="y", follow=0.84, edge=0.67, grain=0.004, rim_width=0.002, seed=1126)
bleed = trickle(max(scab.mask, 0.88 * toe), length=0.34, width=0.006, spacing=0.012, chance=0.40,
                rough=0.64, variation=0.74, meander=0.003, halo=4.8, seed=1127)
run = max(bleed.out, 0.44 * bleed.halo)
score = scratches(count=42, length=(0.01,0.15), width=0.0024, width_var=0.57,
                  taper=0.68, angle_spread=287, curve=0.12, breakup=0.45, seed=1128)
chip = max(film.gone, scab.mask)
bare = max(score, (1 - scab.mask) * film.edge * grain.tone).smoothstep(0.41,0.55)

green = mix("#103129", "#39634e", 0.58 * cloud + 0.42 * wash) * (0.54 + 0.83 * grain.tone + 0.13 * mill)
paint = mix(green, "#5a8066", 0.41 * film.edge)
primer = mix("#59291a", "#984420", grain.tint)
crust = mix(primer, "#d07831", scab.interior) * (0.35 + 1.18 * grain.tone)
face = mix(paint, crust, chip) * (1 - 0.44 * max(joint, toe, grain.pits))
height = steel + 0.007 * mill + 0.018 * grain.height + 0.039 * film.height + 0.056 * scab.height - 0.015 * score
finish = mix(0.29 + 0.18 * grain.tint + 0.11 * mill, 0.71 + 0.18 * grain.tone, chip)
material(tile_size=0.96, relief=0.024, ao_radius=0.026,
         base=surface(albedo=face, roughness=finish, height=height, metallic=0),
         layers=[
    layer("rain trails", surface(albedo="#884222", roughness=0.36), mask=0.57 * run * (1 - chip), small=True),
    layer("bright iron", surface(albedo="#a7acaa", roughness=0.32, metallic=1), mask=bare, small=True),
])
