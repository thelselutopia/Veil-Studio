# Brooklyn Noir • street elevation, 2 m square. Running bond, nine stretchers by 26 courses.
# The firing varies brick by brick. Winter salt wicks out through the lime after rain.
age      = 0.42     # chipped arrises and fretting of the bedding
pointing = 0.43     # low values rake the lime deeper
coal     = 0.56     # intensity of soot on the brick and mortar
salt     = 0.42     # opacity of powder beside the damp joints

m = masonry(count=(9, 26), row_offset=0.5, length_var=0.075, course_var=0.025,
            gap=0.0057, rounding=0.0016, height_var=0.19, uneven=0.36,
            wear=age, mortar=pointing, seed=185)
face = fine_detail(id=m.id, size=0.022, specks=0.48, pits=0.15, cracks=0.23,
                   bumps=0.35, vary=0.8, seed=15)
sand = fine_detail(size=0.009, specks=0.52, pits=0.11, seed=17)
fired = palette(id=m.id, colors=[(0,"#72392d"), (0.22,"#8c4232"), (0.54,"#995137"),
                (0.72,"#68342c"), (0.9,"#503132")], size=0.041, pieces=0.82, speckle=0.31, seed=19)
pock = max(m.pits, face.cracks, face.pits)
brick = mix(fired, "#b8623e", 0.26 * m.damage) * (0.56 + 0.89 * face.tone) * (1 - 0.54 * pock)
lime = palette(colors=["#847a6a","#948b7e","#736f67","#74675a"], size=0.046,
               speckle=0.32, seed=20) * (0.58 + 0.84 * sand.tone)

# The softer lime retains water along its edges. Drips carry soot down past several courses.
wall = m.height + mix(0.033 * (face.height - 0.6), 0.031 * (sand.height - 0.6), m.gap)
ageing = weather(wall, id=m.id, amount=0.43, wear=0.42, settle=0.86,
                 scale=0.008, run_length=0.26, run_width=0.005, seed=23)
wick = 1 - distance(m.gap).smoothstep(0.001, 0.021)
damp = fbm(freq=4, octaves=7, gain=0.56, seed=25).smoothstep(0.36, 0.65)
wash = trickle(m.gap * damp, width=0.006, spacing=0.016, chance=0.22,
               meander=0.003, length=0.31, halo=4, variation=0.76, seed=26)
rain = max(0.45 * wick * damp, 0.55 * ageing.runs, wash.out, 0.73 * wash.halo)
grime = max(ageing.grime, 0.83 * rain) * coal
bloom = fbm(freq=6, octaves=8, gain=0.64, seed=28).smoothstep(0.58, 0.73)
crust = bloom * (0.31 + 0.69 * wick) * (0.18 + 1.05 * sand.tint) * (1 - 0.68 * rain)
body = mix(brick, lime, max(m.gap, 0.32 * m.film)) * (0.78 + 0.4 * ageing.drift)
body = mix(body, "#211e20", grime) * (1 - 0.42 * rain)
material(tile_size=2, relief=0.014, base=surface(albedo=body, metallic=0,
    roughness=0.736 + 0.12 * face.tint + 0.03 * m.gap - 0.45 * rain - 0.12 * damp,
    height=wall + 0.007 * crust), layers=[
    layer("clinker", surface(albedo="#482924", roughness=0.61), mask=face.bumps * (1 - m.gap) * 0.55, small=True),
    layer("efflorescence", surface(albedo="#c8bda6", roughness=0.93), mask=crust * salt, small=True),
])
