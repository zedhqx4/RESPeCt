# RESPeCt - DOOR_00 Blender 2.79 quick import/setup
# Compatible with Blender 2.79's bundled Python (no f-strings / pathlib).
# Run from Blender's Text Editor, or:
#   blender.exe --python open_DOOR_00_in_blender279.py -- DOOR_00.glb

import bpy
import os
import sys

# Optional override. Leave empty to use examples/doors/DOOR_00/DOOR_00.glb.
GLB_PATH = r""


def _script_directory():
    # Command-line execution
    script_file = globals().get('__file__')
    if script_file:
        return os.path.dirname(os.path.abspath(script_file))

    # Blender Text Editor execution
    try:
        space = bpy.context.space_data
        text_block = getattr(space, 'text', None)
        if text_block and text_block.filepath:
            return os.path.dirname(bpy.path.abspath(text_block.filepath))
    except Exception:
        pass

    # Any open text datablock with a filepath
    try:
        for text_block in bpy.data.texts:
            if text_block.filepath and 'open_DOOR_00_in_blender279' in text_block.name:
                return os.path.dirname(bpy.path.abspath(text_block.filepath))
    except Exception:
        pass

    # Current .blend directory, if already saved
    if bpy.data.filepath:
        return os.path.dirname(bpy.data.filepath)
    return os.getcwd()


def _get_glb_path():
    path = GLB_PATH.strip()

    # Blender command-line arguments after -- take precedence.
    if '--' in sys.argv:
        args = sys.argv[sys.argv.index('--') + 1:]
        if args:
            path = args[0]

    if not path:
        script_dir = _script_directory()
        bundled = os.path.join(script_dir, 'examples', 'doors', 'DOOR_00', 'DOOR_00.glb')
        beside_script = os.path.join(script_dir, 'DOOR_00.glb')
        path = bundled if os.path.isfile(bundled) else beside_script

    path = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
    if not os.path.isfile(path):
        raise RuntimeError(
            'No encuentro DOOR_00.glb en: ' + path +
            '\nPon el GLB junto al script o edita GLB_PATH al principio.'
        )
    return path


def _ensure_gltf_addon():
    try:
        if hasattr(bpy.ops.import_scene, 'gltf'):
            return
    except Exception:
        pass

    try:
        import addon_utils
        addon_utils.enable('io_scene_gltf2', default_set=True)
    except Exception as exc:
        raise RuntimeError(
            'No pude activar io_scene_gltf2. Instala y habilita la version 2.79 ' \
            'del complemento oficial Khronos glTF-Blender-IO. Detalle: ' + str(exc)
        )

    if not hasattr(bpy.ops.import_scene, 'gltf'):
        raise RuntimeError(
            'No aparece bpy.ops.import_scene.gltf. Instala la etiqueta 2.79 del ' \
            'complemento Khronos y habilitala en User Preferences > Add-ons.'
        )


def _find_imported_camera():
    for obj in bpy.data.objects:
        if obj.type != 'CAMERA':
            continue
        data_name = obj.data.name if obj.data else ''
        if ('DOOR_00_FIXCamera' in data_name or
                'GameCamera' in obj.name or
                'DOOR_00' in obj.name):
            return obj
    # Fallback: first camera in the imported scene.
    for obj in bpy.data.objects:
        if obj.type == 'CAMERA':
            return obj
    return None


def main():
    glb_path = _get_glb_path()
    _ensure_gltf_addon()

    scene = bpy.context.scene

    # Set the timing BEFORE import: the Khronos importer converts glTF seconds
    # into Blender frames using the scene FPS at import time.
    scene.render.fps = 30
    scene.render.fps_base = 1.0
    scene.frame_start = 0
    scene.frame_end = 320

    # Avoid making a duplicate if the scene is already imported.
    already_imported = any(
        obj.name.startswith('DOOR_00_Root') or
        obj.name.startswith('DoorPivot_Node_01')
        for obj in bpy.data.objects
    )

    if not already_imported:
        print('[RESPeCt] Importing: ' + glb_path)
        bpy.ops.import_scene.gltf(filepath=glb_path)
    else:
        print('[RESPeCt] DOOR_00 already exists; skipping duplicate import.')

    # The source animation was sampled at one update per 1/30 second.
    # If it was imported manually at Blender's default 24 FPS, the Khronos
    # importer will have placed its final key at frame 256. Rescale only the
    # GLB's OpenDoor actions to the source's 320-update timeline.
    if already_imported:
        door_actions = [a for a in bpy.data.actions if a.name.startswith('OpenDoor_')]
        max_frame = 0.0
        for action in door_actions:
            for fcurve in action.fcurves:
                for point in fcurve.keyframe_points:
                    if point.co.x > max_frame:
                        max_frame = point.co.x
        if max_frame > 0.0 and abs(max_frame - 320.0) > 0.01:
            scale = 320.0 / max_frame
            for action in door_actions:
                for fcurve in action.fcurves:
                    for point in fcurve.keyframe_points:
                        point.co.x *= scale
                        point.handle_left.x *= scale
                        point.handle_right.x *= scale
                    fcurve.update()
            print('[RESPeCt] Retimed OpenDoor actions by factor {0:.6f}.'.format(scale))
    # Keep the original game's 4:3 camera aperture (320x240). Render at
    # double resolution without changing the projection's aspect ratio.
    scene.render.resolution_x = 640
    scene.render.resolution_y = 480
    scene.render.resolution_percentage = 100

    camera_obj = _find_imported_camera()
    if camera_obj is not None:
        scene.camera = camera_obj

    # Start at the exact initial pose and enter the original FIX camera view.
    scene.frame_set(0)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                try:
                    area.spaces.active.region_3d.view_perspective = 'CAMERA'
                except Exception:
                    pass

    root = bpy.data.objects.get('DOOR_00_Root')
    if root is not None:
        for obj in scene.objects:
            obj.select = False
        root.select = True
        scene.objects.active = root

    animated = []
    for obj in scene.objects:
        ad = getattr(obj, 'animation_data', None)
        if ad and ad.action:
            animated.append(obj.name + ' -> ' + ad.action.name)

    print('[RESPeCt] DOOR_00 listo.')
    print('[RESPeCt] Playback: 0-320, 30 FPS (10.67 s). Pulsa ESPACIO.')
    print('[RESPeCt] Camera: ' + (camera_obj.name if camera_obj else 'no encontrada'))
    print('[RESPeCt] FIX projection: 400 @ 320x240 = H-FOV 43.6028 deg, V-FOV 33.3985 deg.')
    print('[RESPeCt] Objetos con Action activa: ' + str(len(animated)))
    for item in animated:
        print('  ' + item)
    print('[RESPeCt] Usa Numpad 0 para alternar la vista de camara.')


main()
