"""Render a character action guide video (frames) from a Mixamo-style FBX pair.

Frozen guide spec (SKILL.md §6.3/§6.5/§6.6/§9):
- Textured by default (keep original materials); --clay only for legacy comparison.
- World LightPath: camera ray = pure green, diffuse ray = grey ambient 0.9.
- SUN aligned with camera axis (rotation copied from camera), energy 0.7, angle 12 deg.
  Intensity values are frozen; do not retune here.
- Modulo cycle mapping src = fs + (i % loop_len); exactly 2 cycles by default.
- Ortho portrait 768x1024; ortho_scale auto = height/0.69 unless --ortho given.

Usage (run inside Blender on the GPU box):
  blender -b --factory-startup --python render_action_guide.py -- \
    --character Ch37_nonPBR.fbx --animation Running.fbx --out-dir guide_run

Segment rendering: --seg-start/--seg-len render one sub-cycle of a long
action (e.g. a breathing segment of Idle) by modulo within the segment;
defaults preserve full-range behaviour (segment = whole action range).
The cycle-count flag is --loops, not --cycles: Blender's own CLI parser
prefix-matches --cycles/--cyc and dies before this script starts.
"""
import bpy, math, os, sys
from mathutils import Vector

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
opts = {}
i = 0
while i < len(argv):
    a = argv[i]
    if a.startswith('--'):
        key = a[2:]
        if key == 'clay':
            opts[key] = True
            i += 1
        else:
            opts[key] = argv[i + 1]
            i += 2
    else:
        i += 1

CHAR = opts['character']
ANIM = opts['animation']
OUT = opts['out-dir']
CYCLES = int(opts.get('loops', opts.get('cycles', '2')))
SAMPLES = int(opts.get('samples', '32'))
CLAY = bool(opts.get('clay'))
ROT_DEG = float(opts.get('rot', '90'))
os.makedirs(OUT, exist_ok=True)

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete()

bpy.ops.import_scene.fbx(filepath=CHAR)
bpy.context.view_layer.update()
arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
meshes = [o for o in list(bpy.data.objects) if o.type == 'MESH']

before_act = set(bpy.data.actions)
before_obj = set(bpy.data.objects)
bpy.ops.import_scene.fbx(filepath=ANIM)
bpy.context.view_layer.update()
new_acts = [a for a in bpy.data.actions if a not in before_act]
act = new_acts[0]
print("ACTION:", act.name, tuple(round(v, 1) for v in act.frame_range))
for o in list(bpy.data.objects):
    if o not in before_obj and o.type == 'ARMATURE':
        bpy.data.objects.remove(o, do_unlink=True)

if not arm.animation_data:
    arm.animation_data_create()
arm.animation_data.action = act

fs, fe = act.frame_range
loop_len = int(fe - fs) + 1
print("LOOP_LEN:", loop_len)
SEG_START = int(opts.get('seg-start', str(int(round(fs)))))
SEG_LEN = int(opts.get('seg-len', str(loop_len)))
print("SEGMENT: start=", SEG_START, "len=", SEG_LEN, "cycles=", CYCLES)

# measure height at mid-cycle for auto ortho
scene = bpy.context.scene
scene.render.fps = 24
scene.frame_set(SEG_START + SEG_LEN // 2)
bpy.context.view_layer.update()
mins = Vector((1e9, 1e9, 1e9)); maxs = Vector((-1e9, -1e9, -1e9))
for o in meshes:
    for c in o.bound_box:
        w = o.matrix_world @ Vector(c)
        mins = Vector((min(mins.x, w.x), min(mins.y, w.y), min(mins.z, w.z)))
        maxs = Vector((max(maxs.x, w.x), max(maxs.y, w.y), max(maxs.z, w.z)))
height = maxs.z - mins.z
ortho_scale = float(opts['ortho']) if 'ortho' in opts else height / 0.69
print("HEIGHT:", round(height, 3), "ORTHO_SCALE:", round(ortho_scale, 3))

if CLAY:
    mat = bpy.data.materials.new("Clay")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (0.92, 0.92, 0.92, 1.0)
    bsdf.inputs["Roughness"].default_value = 1.0
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.0
    for o in meshes:
        o.data.materials.clear()
        o.data.materials.append(mat)
    print("CLAY override applied (legacy)")
else:
    print("TEXTURED: original materials kept")

root = bpy.data.objects.new("Root", None)
bpy.context.collection.objects.link(root)
bpy.ops.object.select_all(action='DESELECT')
arm.select_set(True); root.select_set(True)
bpy.context.view_layer.objects.active = root
bpy.ops.object.parent_set(type='OBJECT', keep_transform=True)
root.rotation_euler = (0, 0, math.radians(ROT_DEG))

scene.render.engine = 'CYCLES'
scene.cycles.samples = SAMPLES
scene.cycles.use_denoising = True
scene.cycles.device = 'GPU'
scene.render.resolution_x = 768
scene.render.resolution_y = 1024
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'PNG'
scene.frame_start = 1
scene.frame_end = SEG_LEN * CYCLES

world = scene.world or bpy.data.worlds.new("W")
scene.world = world
world.use_nodes = True
wnt = world.node_tree
for n in list(wnt.nodes):
    if n.type not in ('OUTPUT_WORLD',):
        wnt.nodes.remove(n)
out_w = wnt.nodes.get("World Output") or wnt.nodes.new("ShaderNodeOutputWorld")
bg = wnt.nodes.new("ShaderNodeBackground")
bg.inputs[0].default_value = (0.85, 0.85, 0.85, 1.0)
bg.inputs[1].default_value = 0.9
green_bg = wnt.nodes.new("ShaderNodeBackground")
green_bg.inputs[0].default_value = (0.0, 1.0, 0.0, 1.0)
green_bg.inputs[1].default_value = 1.0
lp = wnt.nodes.new("ShaderNodeLightPath")
mix = wnt.nodes.new("ShaderNodeMixShader")
for l in list(wnt.links):
    if l.to_node == out_w:
        wnt.links.remove(l)
wnt.links.new(lp.outputs['Is Camera Ray'], mix.inputs[0])
wnt.links.new(bg.outputs[0], mix.inputs[1])
wnt.links.new(green_bg.outputs[0], mix.inputs[2])
wnt.links.new(mix.outputs[0], out_w.inputs[0])

cam_data = bpy.data.cameras.new("Cam")
cam_data.type = 'ORTHO'
cam_data.ortho_scale = ortho_scale
cam = bpy.data.objects.new("Cam", cam_data)
bpy.context.collection.objects.link(cam)
cam.location = (0, -8, height * 0.53)
cam.rotation_euler = (math.radians(90), 0, 0)
scene.camera = cam

sd = bpy.data.lights.new("DaySun", 'SUN'); sd.energy = 0.7
try:
    sd.angle = math.radians(12)
except Exception:
    pass
so = bpy.data.objects.new("DaySun", sd); bpy.context.collection.objects.link(so)
so.rotation_euler = tuple(cam.rotation_euler)  # SUN along camera axis; intensity frozen

for i in range(SEG_LEN * CYCLES):
    src = SEG_START + (i % SEG_LEN)
    scene.frame_set(src)
    scene.render.filepath = os.path.join(OUT, "frame_%04d.png" % (i + 1))
    bpy.ops.render.render(write_still=True)
    print("FRAME_DONE", i + 1, "src", src)
print("GUIDE_RENDER_DONE total=", SEG_LEN * CYCLES)
