# NYC railings and fire escapes • 40 cm of sand-cast iron.
# Water enters pits and breaks in the charcoal enamel. A red primer shows at the lips.
loss = 0.148     # fraction of topcoat lifted
pitting = 0.26   # casting pores
rust = 0.78      # oxidation of the newly exposed scales

d = fine_detail(size=0.014, specks=0.28, bumps=0.49, pits=pitting, cracks=0.19,
                patchy=0.59, seed=502)
f = broken_plates(size=0.069, smallest=0.0025, stretch=1.24, stray=0.98, tilt=0.31,
                  amount=0.72, small=0.67, patchy=0.74, ragged=0.79, worn=0.22, scars=0.49, seed=503)
mottle = fbm(freq=5, octaves=7, gain=0.62, seed=504)
grain = fbm(freq=196, octaves=3, gain=0.77, seed=505)
crazing = fractures(mask=mottle.smoothstep(0.49, 0.66), scale=14, width=0.0023,
                    rough=0.63, branches=0.42, detail=13, wiggle=0.44, seed=506)
casting = 0.41 * mottle + 0.14 * d.height + 0.13 * grain - 0.066 * d.pits
casting = casting - 0.15 * crazing.depth + 0.1 * f.height
low = 1 - cavity(casting, radius=0.005, strength=16)
# Underfilm corrosion grows out from the same damp recesses as the crazing.
stain = fbm(freq=7, octaves=7, gain=0.59, seed=507).smoothstep(0.39, 0.69)
damp = max(0.53 * low, stain, 0.71 * f.gap, 0.81 * (1 - crazing.dist.smoothstep(0, 0.011)))
damp = damp * (0.35 + 0.65 * mottle.smoothstep(0.38, 0.65))
topcoat = peel_off(casting, density=damp, amount=loss, size=0.031,
                   rough=0.68, edges=0.26, curl=0.78, seed=508)
primer = peel_off(casting, density=damp, amount=loss * 0.85, size=0.031,
                  rough=0.68, edges=0.26, curl=0.17, seed=508)
cut = scratches(count=67, length=(0.018,0.15), width=0.0019, width_var=0.5,
                angle_spread=338, curve=0.19, breakup=0.54, seed=509)
exposed = max(primer.gone, 0.64 * crazing.depth, 0.49 * d.pits * stain, cut)
paint = palette(colors=["#263330","#313c36","#39463f","#283436","#222c2b"],
                size=0.16, speckle=0.18, blend=0.71, seed=510)
paint = paint * (0.71 + 0.57 * d.tone) * (1 - 0.36 * low)
enamel = mix(paint, "#5b382d", topcoat.gone)
enamel = mix(enamel, "#677466", 0.25 * topcoat.edge * (1 - topcoat.gone))
crust = palette(colors=["#5b3022","#793d23","#613526","#3a241c","#9d562c"],
                id=f.id, size=0.047, pieces=0.48, speckle=0.61, seed=511)
new = max(f.scar, 0.73 * f.lip, 0.42 * d.bumps) * mottle.smoothstep(0.37, 0.64)
oxide = mix(crust, "#b56531", new) * (0.38 + 1.14 * d.tone) * (1 - 0.65 * max(f.gap, d.pits, low))
bare = max(cut, (tile_random(f.id, seed=512).value - rust).smoothstep(0.10, 0.18) * f.lip)
bare = bare.smoothstep(0.29, 0.61) * exposed
weeps = trickle(primer.gone, length=0.13, width=0.007, spacing=0.011,
                chance=0.25, halo=3.4, variation=0.79, meander=0.005, seed=513)
run = max(weeps.out, 0.47 * weeps.halo) * (1 - exposed)
h = casting + 0.17 * topcoat.height + 0.076 * primer.height - 0.123 * cut
h = h + 0.52 * (f.height - 0.36) * exposed
coat = mix(enamel, oxide, exposed)
rough = mix(0.34 + 0.16 * d.tint - 0.12 * mottle, 0.72 + 0.17 * grain, exposed)
material(tile_size=0.4, relief=0.0061, base=surface(albedo=coat, height=h, roughness=rough, metallic=0), layers=[
    layer("rust weeps", surface(albedo="#874526", roughness=0.67), mask=run * 0.39, small=True),
    layer("exposed iron", surface(albedo="#a1a19d", metallic=1, roughness=0.35), mask=bare, small=True),
])
