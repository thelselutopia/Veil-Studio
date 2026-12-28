# 1940s station house. One 42-inch-high wall from the floor to the chair rail.
# Tile across the room. The cap and the kickboard have their own horizontal grain.
sage = "#84917b"        # aged oil enamel
railpaint = "#596e5a"   # deeper trim colour
sheen = 0.29            # intact enamel
lifting = 0.022         # share chipped away
scum = 0.65             # dirt left by boots and the mop

panel = planks(count=(14,1), direction="y", joints=False, gap=0.00145,
               bevel=0.0037, width_var=0.06, height_var=0.065, wear=0.21, seed=601)
grain = wood_grain(uv=panel.uv, id=panel.id, ring_scale=9, direction="y", ring_warp=0.47,
                   fiber_scale=277, knots=0.15, splinters=0.16, checks=0.15, seed=602)
trimgrain = wood_grain(ring_scale=22, direction="x", ring_warp=0.43,
                       fiber_scale=328, knots=0.08, checks=0.12, seed=603)
# A bead proud of the face with a second, shallow groove on its right.
u = panel.uv.x
bead = u.smoothstep(0.012,0.069) * (1 - u.smoothstep(0.069,0.126))
groove = u.smoothstep(0.089,0.133) * (1 - u.smoothstep(0.133,0.172))
join = max(panel.edge, 0.51 * groove)
front = 0.31 * panel.height + (0.08 * bead - 0.14 * groove) * (1 - panel.gap)

# Ogee moulding under the top cap. The lower rail has a rolled lip above
# a flat kick plate. End grain and panel seams stop underneath both rails.
v = tiles(count=(1,1), align="edge", gap=0, bevel=0).uv.y
cap = 1 - v.smoothstep(0.066,0.071)
kick = v.smoothstep(0.857,0.862)
trim = max(cap,kick)
lip = v.smoothstep(0.858,0.866) * (1 - v.smoothstep(0.866,0.875))
capheight = 0.91 - 0.25 * v.smoothstep(0.019,0.037) + 0.18 * v.smoothstep(0.037,0.045) - 0.44 * v.smoothstep(0.045,0.069)
skirt = 0.38 + 0.27 * lip + 0.36 * v.smoothstep(0.873,0.894)
h = mix(mix(front, capheight, cap), skirt, kick)
fibres = mix(grain.height, trimgrain.height, trim)
bristle = mix(aniso_noise(scale=(310,13),seed=604), aniso_noise(scale=(11,331),seed=605), trim)
brush = fine_detail(size=0.013, cracks=0.04, pits=0.07, bumps=0.18, specks=0.26, seed=606)
knock = scatter(shape="chip", size=0.013, scale=(0.31,1), count=79,
                value=(0.36,1), rough=0.51, density=0.38 + 0.6 * v, seed=607)
boots = scratches(count=157, bundle_size=2, bundle_width=0.004, length=(0.012,0.087),
                  width=0.0021, width_var=0.64, angle_spread=61, curve=0.24, breakup=0.57,
                  density=0.07 + 0.91 * v.smoothstep(0.71,0.93), seed=608)
dent = max(knock.height, 0.48 * boots)
h = h + 0.018 * fibres + 0.016 * bristle + 0.014 * brush.height - 0.145 * dent
worn = peel_off(h, amount=lifting, size=0.014, stretch=1.68, direction="y",
                density=0.09 + 0.54 * v + 0.3 * trim, rough=0.71, edges=0.67, seed=609)
chip = max(worn.gone, dent.smoothstep(0.29,0.77))
pine = mix("#483022", "#ae7e50", mix(grain.grain, trimgrain.grain, trim))
paint = sage * (0.91 + 0.16 * tile_random(panel.id, seed=610).value)
paint = mix(paint, railpaint, trim) * (0.7 + 0.2 * brush.tone + 0.23 * bristle + 0.15 * fibres)
paint = mix(paint, "#c4b591", 0.47 * worn.edge)
body = mix(paint, pine, chip)

# Dirty water wicks up the bead. A band of old wax catches on the skirting.
stain = fbm(freq=7, octaves=7, gain=0.63, seed=611)
muck = v.smoothstep(0.63,0.94) * (0.21 + 0.79 * stain.smoothstep(0.33,0.71))
ledge = 1 - abs(v - 0.857).smoothstep(0,0.024)
dirt = max(muck, 0.91 * ledge, 0.84 * join * (1 - trim), boots) * scum
finish = sheen + 0.15 * bristle + 0.14 * (stain - 0.5) - 0.11 * bead * (1 - trim)
material(tile="x", tile_size=1.0668, relief=0.011, ao_radius=0.018,
         base=surface(albedo=mix(body, "#302921", dirt), height=h + 0.028 * worn.height,
                      metallic=0, roughness=mix(finish,0.79,max(dirt,chip))))
