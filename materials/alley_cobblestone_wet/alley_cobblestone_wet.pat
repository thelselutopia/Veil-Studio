# Service alley, 1.68 m square. Dressed granite setts, about 21 by 12 cm.
face_size = 0.034         # scale of the broken planes
rounding = 0.81           # wheel wear on the stones
packing = 0.32            # level of the joint sand
rain = 0.66               # wetness on exposed stone
grease = 0.94             # strength of the oil film

plan = ashlar(count=(8,14), course_var=0.18, length_var=0.31, row_offset=0.5,
              gap=0.0048, bevel=0.011, corner=0.010, height_var=0.16,
              size_var=0.056, wear=0.49, seed=501)
s = stone_faces(id=plan.id, size=face_size, joint=0.0047, proud=0.41, uneven=0.37,
                broken=0.36, rough=0.37, ragged=0.83, worn=rounding, pitted=0.27,
                layered=0.19, cracks=0.15, seed=502)
j = fill_joints(s.height, id=s.id, size=face_size, fill=packing, smear=0.21, shrunk=0.57,
                sandy=0.91, grain=0.0028, cracks=0.12, film=0.29, sag=0.76, seed=503)
quartz = fine_detail(id=s.piece, size=0.017, pits=0.14, cracks=0.13, specks=0.51, seed=504)
grit = fine_detail(size=0.008, bumps=0.4, pits=0.23, specks=0.47, seed=505)
granite = palette(id=s.piece, pieces=0.89, size=0.034, speckle=0.3, seed=506,
                  colors=["#474c52","#5d5d59","#3a3d43","#796759","#717677","#4a4742"])
cut = granite * (0.43 + 0.61 * s.tone + 0.53 * quartz.tone) * (1 - 0.57 * s.holes)
fleck = mix(cut, "#948d7e", 0.17 * quartz.specks) * (1 - 0.4 * quartz.pits)
sand = mix("#40362b", "#8b7759", j.tone) * (0.41 + 1.14 * grit.tone) * (1 - 0.56 * j.holes)
# Traffic rounds the exposed corners, leaving a low sandy lip against each stone.
crown = 1 - plan.edge.smoothstep(0.68,0.97)
solid = j.stone * crown
colour = mix(sand * (0.74 + 0.32 * grit.tint), fleck, solid * (1 - 0.54 * j.film))
street = 0.59 * j.height + 0.164 * plan.height + mix(0.018 * grit.height, 0.013 * quartz.height, solid)

# The wet line climbs above the actual waterline by capillary action.
# Some joints drain. Standing water levels out the deepest cuts elsewhere.
drain = fbm(freq=4, octaves=5, gain=0.56, seed=507)
basin = 0.21 * (drain - 0.52)
ground = street + basin
pool = (0.025 - ground).smoothstep(-0.008,0.012)
wick = (0.24 - ground).smoothstep(-0.11,0.2)
mist = fbm(freq=8, octaves=6, gain=0.62, seed=508)
wet = (rain * (0.44 + 0.91 * mist) + 0.32 * wick + 0.24 * pool).clamp(0,1)
glint = mix(ground, 0.025 + 0.002 * grit.tint, pool)

# A few oil slicks spread first in the hollows and leave a bronze-blue rim.
oil = colonies(size=0.123, levels=3, amount=0.19, lobes=0.71, edge=0.22, rough=0.23,
               rim_width=0.008, grain=0.023, seed=509)
slick = oil.mask * (0.32 + 0.52 * wick + 0.23 * mist) * grease
film = mix("#283441", "#685036", oil.interior) * (0.56 + 0.42 * oil.rim)
road = colour * (1 - 0.46 * wet - 0.15 * wick)
shine = mix(0.88, 0.56 + 0.17 * quartz.tint, solid) * (1 - 0.83 * wet)
material(tile_size=1.68, relief=face_size, ao_radius=0.035,
         base=surface(albedo=road, roughness=mix(shine, 0.079 + 0.025 * mist, pool),
                      height=glint, metallic=0),
         layers=[
    layer("oil film", surface(albedo=film, roughness=0.054 + 0.05 * oil.interior), mask=slick),
])
