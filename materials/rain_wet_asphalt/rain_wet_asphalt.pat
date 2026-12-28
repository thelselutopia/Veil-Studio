# Rain-wet NYC asphalt • 4 m square, traffic travels along X.
# Shallow depressions collect water before the crowns of the aggregate submerge.
chip   = 0.0046      # largest chip, about 18 mm
opened = 0.00165     # split width before edge loss
water  = 0.485       # height of pooled rain relative to the aggregate bed
traffic = 0.92       # polish in the wheel paths

# Half a metre of lateral drift in each path over years of traffic. Wheel centres ~1.56 m apart.
lanes = layout(units=100, wrap="both", edge=0, parts="box 0 24 100 37\nbox 0 63 100 76").mask
striations = aniso_noise(scale=(3, 174), octaves=3, gain=0.58, seed=71)
polish = lanes.blur(0.022).warp(amount=0.019, freq=3, octaves=4, seed=72)
wheels = (polish * (0.57 + 0.83 * striations) * traffic).clamp(0, 1)
dust = fbm(freq=21, octaves=7, gain=0.66, seed=73)
grain = fbm(freq=84, octaves=4, gain=0.78, seed=74)

# A frost heave splits at a fork and a shorter patch breaks up by the kerb.
splits = layout(units=100, wrap="both", edge=0, parts="""
curve -7 57 0 54 9 53 16 48 21 49 27 45 39 47 48 42 63 43 70 50 82 52 93 57 100 54 109 53 w=0.08 h=1
curve 27 45 30 37 28 30 30 24 27 16 31 9 w=0.08 h=0.67
curve 30 24 37 20 42 21 47 16 w=0.08 h=0.61
curve 63 43 63 34 71 22 72 15 w=0.08 h=0.4
curve 82 52 78 58 79 67 72 74 74 86 69 91 w=0.08 h=0.92
curve 74 86 82 89 93 87 105 92 118 90 w=0.08 h=0.75
curve 8 72 16 77 25 76 29 81 27 88 32 98 41 103 w=0.08 h=0.6
""").height
frost = crack_open(splits, width=opened, crumb=chip * 0.45, rough=0.64, crooked=0.57,
                   web=0.87, reach=0.075, seed=75)
ravel = (1.74 * (dust - 0.55) + 1.2 * (grain - 0.54)).clamp(0, 0.57) * (1 - 0.74 * wheels)
a = aggregate(size=chip, smallest=0.001, amount=0.97, large=0.31, proud=0.64, rough=0.77,
              expose=1 - 0.81 * wheels, gone=max(ravel, frost.gone), seed=76)
stone = ramp(tile_random(a.id, seed=77).value, [(0,"#313338"), (0.3,"#464b50"),
             (0.68,"#656661"), (0.95,"#87867c"), (1,"#ccc0a7")])
bitumen = mix("#303237", stone, a.stone) * (0.43 + 0.62 * dust + 0.55 * grain)
basecoat = mix(bitumen, "#24262b", wheels * 0.36) * (1 - 0.62 * a.hole)

# The same low points take up water, darken and then flatten when rain submerges a stone.
basin = fbm(freq=5, octaves=5, gain=0.48, seed=78)
rift = 1 - frost.dist.smoothstep(0, 0.015)
bed = 0.97 * (basin - 0.50) + 0.25 * (dust - 0.50) - 0.127 * polish - 0.13 * rift
road = a.height + bed
damp = (water - bed).smoothstep(0.30, 0.71)
pool = (water - road).smoothstep(-0.026, 0.044)
rain = 0.012 * (aniso_noise(scale=(27, 43), octaves=3, seed=79) - 0.5)
top = mix(road, water + rain, pool)
shine = 0.676 - 0.327 * wheels - 0.264 * damp + 0.13 * (grain - 0.5)
material(tile_size=4, relief=2 * chip, base=surface(metallic=0, height=top,
    albedo=basecoat * (1 - 0.31 * damp - 0.14 * pool),
    roughness=mix(shine.clamp(0.145, 0.81), 0.068 + 0.042 * dust, pool)))
