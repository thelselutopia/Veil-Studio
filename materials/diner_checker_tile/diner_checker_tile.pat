# Diner floor. Sixty-four 250 mm squares in a 2 m repeat, cut at the joints.
ink = "#252629"           # carbon black cement
custard = "#dacdb4"       # warm cream cement
wear = 0.17               # nicks on once square edges
wax = 0.235               # intact floor polish roughness

t = tiles(count=(8, 8), align="edge", gap=0.0019, bevel=0.0017, corner=0.0015,
          wear=wear, height_var=0.09, size_var=0.004, seed=8)
batch = tile_random(t.id, seed=48).value
cement = mix(ink, custard, t.parity) * (0.87 + 0.21 * batch)
grit = fine_detail(id=t.id, size=0.023, specks=0.37, pits=0.052, cracks=0.015, seed=22)

# A different mix of ground marble for each background. Reject pieces too
# close to larger chips so each piece has a little cement around it.
coarse = worley(scale=103, bend=0.26, seed=5)
fine = worley(scale=231, bend=0.17, seed=4)
a = tile_random(coarse.id, seed=13).value
b = tile_random(fine.id, seed=19).value
big = (coarse.border - 0.42 * tile_random(coarse.id, seed=14).value).smoothstep(0.13, 0.17)
small = (fine.border - 0.4 * tile_random(fine.id, seed=20).value).smoothstep(0.12, 0.2) * (1 - big.blur(0.0011)).smoothstep(0.7, 1.0)
mix1 = [(0, "#151719"), (0.35, "#3b4043"), (0.8, "#656462"), (0.94, "#9a7958"), (0.98, "#d4cabb")]
mix2 = [(0, "#f0e6d2"), (0.51, "#c5b79f"), (0.77, "#b99a7b"), (0.93, "#998573"), (0.975, "#454443")]
fragments = mix(ramp(a, mix1, interpolation="constant"), ramp(a, mix2, interpolation="constant"), t.parity)
chips = mix(ramp(b, mix1, interpolation="constant"), ramp(b, mix2, interpolation="constant"), t.parity)
face = mix(mix(cement, chips, 0.76 * small), fragments, 0.91 * big) * (0.83 + 0.32 * grit.tone)

# Feet wear through the wax in patches. Chair legs score the exposed polish.
traffic = fbm(freq=4, octaves=6, gain=0.66, seed=24).levels(0.34, 0.64)
circles = scratches(count=72, bundle_size=6, bundle_width=0.013, fan=3, length=(0.022, 0.105),
                    width=0.001, width_var=0.42, angle_spread=360, curve=0.94, breakup=0.61, seed=26)
heel = scratches(count=31, length=(0.016, 0.076), width=0.006, width_var=0.63, profile="round",
                 angle_spread=360, curve=0.5, taper=0.82, breakup=0.5, seed=25)
split = crack_line(count=(8, 8), align="edge", start=(-0.1, 0.5), end=(0.29, 1.11), chance=0.03,
                   branches=1, branch_length=0.029, width=0.00145, jagged=0.92, rough=0.26, seed=10)
face = mix(face, "#ab9f88", 0.095 * traffic + 0.19 * circles)
face = mix(face, "#3a3329", max(0.58 * heel, 0.86 * split.depth, 0.54 * grit.pits))

# A dark sanded joint stays rough even right after waxing.
joint = t.edge.smoothstep(0.33, 0.88)
sand = fine_detail(size=0.016, specks=0.58, pits=0.34, seed=37)
grout = mix("#302922", "#786853", sand.tone) * (0.74 + 0.41 * sand.tint)
polish = wax + 0.17 * traffic + 0.072 * grit.tint - 0.067 * max(big, small) + 0.24 * circles
height = 0.72 * t.height + mix(0.039 * grit.height, 0.12 * sand.height, joint) - 0.041 * circles - 0.28 * split.depth
material(tile_size=2, relief=0.00335, ao_radius=0.015,
         base=surface(albedo=mix(face * (1 - 0.21 * t.edge), grout, joint),
                      roughness=mix(polish + 0.11 * heel + 0.21 * split.depth, 0.78 + 0.14 * sand.tint, joint),
                      height=height))
