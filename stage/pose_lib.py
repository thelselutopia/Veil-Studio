"""Static cast poses. Character axes in metres: left +X, forward -Y, up +Z.

Use joint-to-joint directions, never the imported bones' roll or tail length.
Keep in sync with viewer/poses.js. Importing the names for validation needs no bpy.
"""
from math import radians

POSES = (
    "standing_idle", "standing_menacing", "sitting_upright", "sitting_leaning",
    "sitting_slouched", "lying_down", "holding_cig", "holding_phone", "pointing",
)


def apply_pose(armature, pose="standing_idle", head_yaw_deg=0, head_pitch_deg=0):
    """Apply before scene placement. Repeated calls always start from bind pose."""
    from mathutils import Matrix, Quaternion, Vector

    if pose not in POSES:
        raise ValueError(f"Unknown pose: {pose}")
    world = armature.matrix_world
    bones = {b.name.split(":")[-1]: b for b in armature.pose.bones}
    points = {k: world @ b.bone.head_local for k, b in bones.items()}
    delta = {}

    def rx(deg):
        return Quaternion((1, 0, 0), radians(deg))

    def look(fraction):
        return (Quaternion((0, 0, 1), radians(head_yaw_deg * fraction))
                @ rx(-head_pitch_deg * fraction))

    def aim(start, end, direction):
        return (points[end] - points[start]).rotation_difference(Vector(direction))

    def frame(axis, pole):
        # Construct an orthogonal frame with the elbow hinge as the third axis.
        n = axis.cross(pole).normalized()
        return Matrix((axis, n.cross(axis), n)).transposed().to_quaternion()

    body = rx(-90 if pose == "lying_down" else 0)
    if "Hips" in bones:
        lean = {"sitting_leaning": 26, "sitting_slouched": -14, "standing_menacing": 7}.get(pose, 0)
        nod = {"sitting_leaning": 4, "sitting_slouched": 9, "standing_menacing": 6}.get(pose, 0)
        delta["Hips"] = body
        for i, name in enumerate(("Spine", "Spine1", "Spine2"), 1):
            delta[name] = body @ rx(lean * (0.45 + i * 0.18))
        delta["Neck"] = body @ look(0.36) @ rx((nod + lean) * 0.5)
        delta["Head"] = body @ look(1) @ rx(nod)
        for side, s in (("Left", 1), ("Right", -1)):
            thigh, leg, foot = (side + name for name in ("UpLeg", "Leg", "Foot"))
            if pose.startswith("sitting_"):
                # The thigh centre sits a soft-tissue radius above a 46 cm seat.
                # Adapt the knee height to the shin and boot, keeping feet level.
                shin = Vector((0.05*s, -0.27 if pose == "sitting_slouched" else 0.10, -1)).normalized()
                knee_z = points[foot].z - shin.z * (points[foot] - points[leg]).length
                length = (points[leg] - points[thigh]).length
                slope = max(-0.35, min(0.28, (knee_z - 0.46) / length - 0.31))
                delta[thigh] = aim(thigh, leg, (0.12*s, -1, slope))
                delta[leg] = aim(leg, foot, shin)
                delta[foot] = Quaternion()
            elif pose == "standing_menacing":
                delta[thigh] = aim(thigh, leg, (0.26*s, -0.09, -1))
                delta[leg] = aim(leg, foot, (0.24*s, 0.14, -1))
                delta[foot] = Quaternion((0, 0, 1), radians(6*s))

            # Upper arm, forearm and palm directions, followed by pronation.
            up, fore, palm, roll = (0.21, 0.07, -1), (0.03, -0.32, -1), (0, -0.26, -1), 0
            if pose == "standing_menacing":
                up = (0.03, -0.94, -0.57 if s == 1 else -0.92)
                fore, palm, roll = (-1, 0, 0.24), (-1, 0.62, 0.18), 42
            elif pose == "sitting_upright":
                up, fore, palm, roll = (0.21, -0.31, -1), (-0.32, -1, -0.24), (-0.08, -1, -0.18), 65
            elif pose == "sitting_leaning":
                up, fore, palm, roll = (0.39, -1, -0.98), (-0.51, -1, -0.02), (-0.63, -1, -0.03), 56
            elif pose == "sitting_slouched":
                up, fore, palm, roll = (0.33, -0.38, -1), (-0.35, -1, -0.30), (-0.23, -1, -0.05), 56
            elif pose == "lying_down":
                up, fore, palm, roll = (0.26, 0.08, -1), (0.12, -0.02, -1), (0.11, -0.02, -1), -48
            elif s == -1 and pose == "holding_cig":
                up, fore, palm = (0.28, -0.81, -1), (-0.62, -0.39, 1), (-0.38, 0.45, 1)
            elif s == -1 and pose == "holding_phone":
                up, fore, palm = (0.30, -1, -0.39), (-0.51, 0.63, 1), (-0.04, 0.42, 1)
            elif s == -1 and pose == "pointing":
                up, fore, palm, roll = (0.09, -1, -0.23), (0, -1, 0.08), (0, -1, 0.06), 48

            def mirror(v):
                return Vector((s*v[0], v[1], v[2])).normalized()

            arm, elbow, hand = (side + name for name in ("Arm", "ForeArm", "Hand"))
            u, f, p = map(mirror, (up, fore, palm))
            rest = (points[elbow] - points[arm]).normalized()
            upper = frame(u, f) @ frame(rest, Vector((0, -1, 0))).inverted()
            lower = (Quaternion(f, radians(s*roll))
                     @ (upper @ (points[hand] - points[elbow])).rotation_difference(f) @ upper)
            wrist = (lower @ (points[hand+"Middle1"] - points[hand])).rotation_difference(p) @ lower
            delta[arm], delta[elbow], delta[hand] = body @ upper, body @ lower, body @ wrist
            if s == -1 and pose in ("holding_cig", "holding_phone", "pointing"):
                for finger in ("Index", "Middle", "Ring", "Pinky"):
                    if pose == "pointing" and finger == "Index":
                        continue
                    angle = 36 if pose == "pointing" else 14
                    axis = wrist @ Vector((0, -1, 0))
                    for i in range(1, 4):
                        delta[hand+finger+str(i)] = Quaternion(axis, radians(angle*i)) @ wrist
    else:
        # Rigs without hip chains use root motion and optional head rotation.
        root = next(k for k, b in bones.items() if b.parent is None)
        delta[root] = body
        for head in ("Head", "Head_0"):
            if head in bones:
                delta[head] = body @ look(1)

    # Convert absolute changes from bind to bone-local deltas. Intermediate
    # bones (collarbones, extra root etc.) inherit the nearest driven parent.
    for key, b in bones.items():
        b.matrix_basis = Matrix.Identity(4)
        if key not in delta:
            continue
        parent = next((delta[p.name.split(":")[-1]] for p in b.parent_recursive
                       if p.name.split(":")[-1] in delta), Quaternion())
        basis = (world @ b.bone.matrix_local).to_quaternion()
        b.rotation_mode = "QUATERNION"
        b.rotation_quaternion = basis.inverted() @ parent.inverted() @ delta[key] @ basis
