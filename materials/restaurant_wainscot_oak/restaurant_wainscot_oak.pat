# Beaded bar wall, 2 m wide, upright grain from the skirting to the chair rail.
boards = 10               # 200 mm oak boards
rings = 15                # growth rings across a typical board
satin = 0.345             # cured varnish
patina = 0.22             # abrasion of the polished high spots

b = planks(count=(boards, 1), direction="y", joints=False, gap=0.0016, bevel=0.0031,
           height_var=0.08, width_var=0.06, wear=0.125, seed=7)
oak = wood_grain(uv=b.uv, id=b.id, direction="y", ring_scale=rings, ring_warp=0.58,
                 ring_strength=0.58, fiber_scale=335, fiber_strength=0.59, splinters=0.065,
                 knots=0.115, knot_size=0.01, checks=0.08, seed=17)
cut = tile_random(b.id, seed=22).value
body = ramp(oak.grain, [(0, "#45291d"), (0.34, "#533321"), (0.56, "#603b29"),
                        (0.79, "#754b30"), (1, "#945e39")])
body = body * (0.64 + 0.69 * cut) * mix("#f7dfd1", "#fff9ef", tile_random(b.id, seed=19).value)
body = mix(body, "#432b21", max(0.76 * oak.knots, 0.83 * oak.checks))

# A small moulded bead follows the left stile of each board. The dark quirk
# behind it collects old wax.
u = b.uv.x
bead = u.smoothstep(0.008, 0.03) * (1 - u.smoothstep(0.03, 0.055))
quirk = u.smoothstep(0.038, 0.058) * (1 - u.smoothstep(0.058, 0.077))
groove = max(b.edge, 0.65 * quirk)
h = 0.67 * b.height + (0.21 * bead - 0.25 * quirk + 0.078 * oak.height) * (1 - b.gap)
age = weather(h, id=b.id, amount=0.17, wear=patina, settle=1.74, scale=0.004, gravity="none", seed=14)
wax = fbm(freq=6, octaves=6, seed=9)
grazes = scratches(count=36, bundle_size=2, bundle_width=0.004, length=(0.012, 0.073),
                   width=0.0012, width_var=0.66, angle_spread=110, breakup=0.67, curve=0.18, seed=12)
wear = max(age.worn * (0.04 + 0.14 * wax), grazes * 0.38) * (1 - groove)
oakwood = mix(body * (0.91 + 0.19 * age.drift), "#30211a", groove.smoothstep(0.06, 0.94))
oakwood = mix(oakwood, "#b27c47", wear) * (1 - 0.2 * age.grime)
shine = satin + 0.074 * (wax - 0.5) + 0.12 * (0.5 - oak.grain) + 0.27 * groove + 0.11 * age.grime
material(tile="x", tile_size=2, relief=0.004,
         base=surface(albedo=oakwood, roughness=shine + 0.19 * wear - 0.05 * bead,
                      height=h - 0.042 * grazes * (1 - b.gap)))
