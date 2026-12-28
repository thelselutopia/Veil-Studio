# Brooklyn walk-up. One 4 m bay, upright, once painted around a row of framed photos.
sage = "#758c80"             # old eggshell enamel
slate = "#506966"            # original green, still rich in places
lost = 0.135                 # proportion of top coat gone
hooks = [(0.154, 0.418), (0.274, 0.419), (0.511, 0.406), (0.533, 0.39), (0.704, 0.37), (0.845, 0.37)]

# Patchy condensation and a rising tide of damp attack the paint first.
v = tiles(count=(1, 1), gap=0, bevel=0, align="edge").uv.y
mottle = fbm(freq=4, octaves=6, gain=0.62, seed=48)
moisture = water_stains(width=0.125, length=0.28, strength=0.55, grain=0.33, uneven=0.79, seed=47)
blister = (0.68 * mottle + 0.31 * moisture.out + 0.17 * v.smoothstep(0.66, 0.95)).levels(0.23, 0.72)
lime = fine_detail(size=0.027, specks=0.41, pits=0.15, cracks=0.11, bumps=0.17, patchy=0.7, seed=2)
coat = fine_detail(size=0.018, specks=0.24, pits=0.01, cracks=0.02, bumps=0.23, seed=49)
bed = 0.25 * mottle + 0.24 * lime.height
flake = peel_off(bed, density=blister, amount=lost, size=0.028, rough=0.57, edges=0.68,
                 curl=0.97, stretch=1.35, direction="y", seed=77)
primer = peel_off(bed, density=blister, amount=lost * 0.21, size=0.028, rough=0.57, edges=0.68,
                  curl=0.18, stretch=1.35, direction="y", seed=77)

# Curl catches a chalky lip. Where both coats have failed the plaster powders away.
chalk = mix("#ab9d87", "#d0bfa2", lime.tint) * (0.65 + 0.67 * lime.tone)
ash = mix("#787979", "#c0bfbb", 0.64 * lime.tint + 0.36 * tile_random(flake.piece, seed=13).value)
basecoat = mix(ash, chalk, primer.gone) * (1 - 0.48 * lime.pits)
paint = mix(slate, sage, 0.39 + 0.51 * mottle) * (0.82 + 0.35 * coat.tone)
paint = mix(paint, "#d0d1b6", 0.50 * flake.edge * (1 - flake.gone))
finish = mix(paint, basecoat, flake.gone)
h = 0.39 * bed + 0.46 * flake.height + 0.088 * primer.height + 0.049 * coat.height
gloss = mix(0.51 + 0.17 * coat.tint, 0.77 + 0.14 * lime.tone, flake.gone)

# Knife-smeared filler with a centre dimple. The holes form deliberate pairs.
putty = points(hooks, shape="chip", scale=(0.55, 1), size=0.02, angle_spread=140,
               outline="natural", rough=0.73, softness=0.66, seed=8)
plug = points(hooks, size=0.0038, profile="dome", scale=(0.71, 1), seed=9)
patch = max(putty.height * (0.5 + 0.55 * lime.tint), plug.height)
material(tile="x", tile_size=4, relief=0.0095, ao_radius=0.017,
         base=surface(albedo=finish, roughness=gloss, height=h + 0.102 * patch - 0.29 * plug.height), layers=[
    layer("old damp", surface(albedo="#464837", roughness=0.79), mask=0.38 * moisture.out),
    layer("filler", surface(albedo="#c4bca4", roughness=0.86), mask=0.64 * patch, small=True),
    layer("hook divots", surface(albedo="#4b4239", roughness=0.93), mask=0.94 * plug.height, small=True),
])
