from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import bpy


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []

    parser = argparse.ArgumentParser(description="Build AR-ready exports from a Meshy OBJ.")
    parser.add_argument("--obj-path", required=True, type=Path)
    parser.add_argument("--base-color", required=True, type=Path)
    parser.add_argument("--roughness-map", required=True, type=Path)
    parser.add_argument("--metallic-map", required=True, type=Path)
    parser.add_argument("--normal-map", type=Path, default=None)
    parser.add_argument("--glb-path", required=True, type=Path)
    parser.add_argument("--usdc-path", required=True, type=Path)
    parser.add_argument("--plate-diameter", type=float, default=0.28)
    parser.add_argument("--glb-decimate-ratio", type=float, default=0.3)
    return parser.parse_args(argv)


def select_only(obj: bpy.types.Object) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def import_obj(obj_path: Path) -> bpy.types.Object:
    if hasattr(bpy.ops.wm, "obj_import"):
        bpy.ops.wm.obj_import(filepath=str(obj_path))
    else:
        bpy.ops.import_scene.obj(filepath=str(obj_path))

    meshes = [obj for obj in bpy.context.selected_objects if obj.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh objects were imported from {obj_path}")

    if len(meshes) == 1:
        return meshes[0]

    select_only(meshes[0])
    for mesh in meshes[1:]:
        mesh.select_set(True)
    bpy.ops.object.join()
    return bpy.context.active_object


def orient_plate_upright(obj: bpy.types.Object) -> None:
    dimensions = obj.dimensions
    smallest_axis = min(range(3), key=lambda axis: dimensions[axis])
    if smallest_axis == 0:
        obj.rotation_euler[1] = math.pi / 2
    elif smallest_axis == 1:
        obj.rotation_euler[0] = -math.pi / 2


def load_image(path: Path, colorspace: str) -> bpy.types.Image:
    image = bpy.data.images.load(str(path), check_existing=True)
    image.colorspace_settings.name = colorspace
    return image


def create_material(
    base_color_path: Path,
    roughness_path: Path,
    metallic_path: Path,
    normal_path: Path | None,
) -> bpy.types.Material:
    material = bpy.data.materials.new(name="SpaghettiMaterial")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()

    output = nodes.new(type="ShaderNodeOutputMaterial")
    output.location = (700, 0)
    bsdf = nodes.new(type="ShaderNodeBsdfPrincipled")
    bsdf.location = (350, 0)
    bsdf.inputs["Roughness"].default_value = 0.7
    bsdf.inputs["Metallic"].default_value = 0.0
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])

    base_tex = nodes.new(type="ShaderNodeTexImage")
    base_tex.location = (-550, 250)
    base_tex.image = load_image(base_color_path, "sRGB")
    links.new(base_tex.outputs["Color"], bsdf.inputs["Base Color"])

    roughness_tex = nodes.new(type="ShaderNodeTexImage")
    roughness_tex.location = (-550, -25)
    roughness_tex.image = load_image(roughness_path, "Non-Color")
    roughness_math = nodes.new(type="ShaderNodeMath")
    roughness_math.location = (-200, -25)
    roughness_math.operation = "MULTIPLY"
    roughness_math.inputs[1].default_value = 0.7
    links.new(roughness_tex.outputs["Color"], roughness_math.inputs[0])
    links.new(roughness_math.outputs["Value"], bsdf.inputs["Roughness"])

    metallic_tex = nodes.new(type="ShaderNodeTexImage")
    metallic_tex.location = (-550, -275)
    metallic_tex.image = load_image(metallic_path, "Non-Color")
    metallic_math = nodes.new(type="ShaderNodeMath")
    metallic_math.location = (-200, -275)
    metallic_math.operation = "MULTIPLY"
    metallic_math.inputs[1].default_value = 0.0
    links.new(metallic_tex.outputs["Color"], metallic_math.inputs[0])
    links.new(metallic_math.outputs["Value"], bsdf.inputs["Metallic"])

    if normal_path is not None and normal_path.exists():
        normal_tex = nodes.new(type="ShaderNodeTexImage")
        normal_tex.location = (-550, -500)
        normal_tex.image = load_image(normal_path, "Non-Color")
        normal_map = nodes.new(type="ShaderNodeNormalMap")
        normal_map.location = (-200, -500)
        links.new(normal_tex.outputs["Color"], normal_map.inputs["Color"])
        links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])

    return material


def assign_material(obj: bpy.types.Object, material: bpy.types.Material) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(material)


def scale_to_plate(obj: bpy.types.Object, plate_diameter: float) -> None:
    horizontal_span = max(obj.dimensions.x, obj.dimensions.y)
    if horizontal_span == 0:
        raise RuntimeError("Imported mesh has zero width and cannot be scaled.")
    factor = plate_diameter / horizontal_span
    obj.scale = tuple(component * factor for component in obj.scale)


def center_at_origin(obj: bpy.types.Object) -> None:
    select_only(obj)
    bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
    obj.location = (0.0, 0.0, 0.0)


def apply_all_transforms(obj: bpy.types.Object) -> None:
    select_only(obj)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def export_usdc(usdc_path: Path, obj: bpy.types.Object) -> None:
    usdc_path.parent.mkdir(parents=True, exist_ok=True)
    select_only(obj)
    bpy.ops.wm.usd_export(
        filepath=str(usdc_path),
        selected_objects_only=True,
        export_uvmaps=True,
        export_normals=True,
        export_materials=True,
        evaluation_mode="RENDER",
        generate_preview_surface=True,
        export_textures=True,
        export_textures_mode="NEW",
        overwrite_textures=True,
        relative_paths=True,
        usdz_downscale_size="KEEP",
    )


def decimate_for_web(obj: bpy.types.Object, ratio: float) -> None:
    modifier = obj.modifiers.new(name="WebDecimate", type="DECIMATE")
    modifier.ratio = ratio
    select_only(obj)
    bpy.ops.object.modifier_apply(modifier=modifier.name)


def export_glb(glb_path: Path, obj: bpy.types.Object) -> None:
    glb_path.parent.mkdir(parents=True, exist_ok=True)
    select_only(obj)
    bpy.ops.export_scene.gltf(
        filepath=str(glb_path),
        export_format="GLB",
        export_image_format="AUTO",
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
        use_selection=True,
        export_yup=True,
        export_apply=True,
    )


def main() -> int:
    args = parse_args()

    bpy.ops.wm.read_factory_settings(use_empty=True)
    obj = import_obj(args.obj_path)
    obj.name = "SpaghettiHighPoly"

    orient_plate_upright(obj)
    material = create_material(
        base_color_path=args.base_color,
        roughness_path=args.roughness_map,
        metallic_path=args.metallic_map,
        normal_path=args.normal_map,
    )
    assign_material(obj, material)

    scale_to_plate(obj, args.plate_diameter)
    center_at_origin(obj)
    apply_all_transforms(obj)

    select_only(obj)
    bpy.ops.object.shade_smooth()

    export_usdc(args.usdc_path, obj)
    decimate_for_web(obj, args.glb_decimate_ratio)
    export_glb(args.glb_path, obj)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
