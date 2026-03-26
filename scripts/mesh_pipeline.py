from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageStat
from pxr import Usd, UsdGeom, UsdUtils


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_USDZ_PATH = (
    Path.home()
    / "Downloads"
    / "Meshy_AI_Spaghetti_Bolognese_w_0326095530_texture.usdz"
)
DEFAULT_EXTRACT_DIR = REPO_ROOT / "spaghetti_3d"
DEFAULT_DIST_DIR = REPO_ROOT / "dist"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract a Meshy USDZ, convert the mesh to OBJ, and drive Blender exports.",
    )
    parser.add_argument("--usdz-path", type=Path, default=DEFAULT_USDZ_PATH)
    parser.add_argument("--extract-dir", type=Path, default=DEFAULT_EXTRACT_DIR)
    parser.add_argument("--dist-dir", type=Path, default=DEFAULT_DIST_DIR)
    parser.add_argument("--blender-exe", type=Path, default=None)
    parser.add_argument("--skip-blender", action="store_true")
    parser.add_argument("--plate-diameter", type=float, default=0.28)
    parser.add_argument("--glb-decimate-ratio", type=float, default=0.3)
    return parser.parse_args()


def ensure_repo_path(path: Path) -> None:
    path.resolve().relative_to(REPO_ROOT)


def clean_directory(path: Path) -> None:
    if path.exists():
        ensure_repo_path(path)
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def extract_usdz(usdz_path: Path, extract_dir: Path) -> None:
    clean_directory(extract_dir)
    with zipfile.ZipFile(usdz_path) as archive:
        archive.extractall(extract_dir)


def mean_rgb(path: Path) -> tuple[float, float, float]:
    with Image.open(path).convert("RGB") as image:
        stat = ImageStat.Stat(image)
        return tuple(float(channel) for channel in stat.mean[:3])


def looks_like_normal_map(path: Path) -> bool:
    red, green, blue = mean_rgb(path)
    return blue > red + 40 and blue > green + 40 and blue > 180


def food_texture_score(path: Path) -> float:
    red, green, blue = mean_rgb(path)
    return (red * 1.25) + green - (blue * 1.4)


def choose_base_color_texture(extract_dir: Path) -> Path:
    candidates = [
        extract_dir / "extracted_image_0.jpg",
        extract_dir / "extracted_image_2.jpg",
    ]
    existing = [candidate for candidate in candidates if candidate.exists()]
    if not existing:
        raise FileNotFoundError("No extracted base color candidates were found in the USDZ.")

    safe_candidates = [candidate for candidate in existing if not looks_like_normal_map(candidate)]
    ranked = safe_candidates or existing
    return max(ranked, key=food_texture_score)


def write_obj_from_usd(usd_path: Path, obj_path: Path) -> tuple[int, int]:
    stage = Usd.Stage.Open(str(usd_path))
    if stage is None:
        raise RuntimeError(f"Unable to open USD stage: {usd_path}")

    mesh_prims = [prim for prim in stage.Traverse() if prim.IsA(UsdGeom.Mesh)]
    if not mesh_prims:
        raise RuntimeError(f"No mesh prims found in {usd_path}")

    xform_cache = UsdGeom.XformCache()
    vertex_offset = 0
    texcoord_offset = 0
    total_vertices = 0
    total_faces = 0

    obj_path.parent.mkdir(parents=True, exist_ok=True)
    with obj_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("# Exported from Meshy USD via pxr\n")

        for mesh_index, prim in enumerate(mesh_prims, start=1):
            mesh = UsdGeom.Mesh(prim)
            points = mesh.GetPointsAttr().Get()
            face_counts = list(mesh.GetFaceVertexCountsAttr().Get())
            face_indices = list(mesh.GetFaceVertexIndicesAttr().Get())
            transform = xform_cache.GetLocalToWorldTransform(prim)

            handle.write(f"\no mesh_{mesh_index}\n")
            for point in points:
                transformed = transform.Transform(point)
                handle.write(
                    f"v {transformed[0]:.9f} {transformed[1]:.9f} {transformed[2]:.9f}\n",
                )

            uv_primvar = None
            primvars_api = UsdGeom.PrimvarsAPI(prim)
            for name in ("uv", "st"):
                candidate = primvars_api.GetPrimvar(name)
                if candidate and candidate.HasValue():
                    uv_primvar = candidate
                    break

            uv_corner_indices: list[int] | None = None
            if uv_primvar is not None:
                uv_values = list(uv_primvar.Get())
                uv_indices = uv_primvar.GetIndicesAttr().Get()
                interpolation = uv_primvar.GetInterpolation()

                if interpolation in {"vertex", "varying"}:
                    uv_corner_indices = [
                        uv_indices[point_index] if uv_indices else point_index
                        for point_index in face_indices
                    ]
                elif interpolation == "faceVarying":
                    uv_corner_indices = list(uv_indices) if uv_indices else list(range(len(uv_values)))
                elif interpolation == "uniform":
                    uv_corner_indices = []
                    source_indices = list(uv_indices) if uv_indices else list(range(len(uv_values)))
                    for face_index, count in enumerate(face_counts):
                        uv_corner_indices.extend([source_indices[face_index]] * count)
                elif interpolation == "constant":
                    uv_corner_indices = [0] * len(face_indices)

                for uv in uv_values:
                    handle.write(f"vt {uv[0]:.9f} {1.0 - uv[1]:.9f}\n")

            cursor = 0
            for count in face_counts:
                refs: list[str] = []
                for _ in range(count):
                    vertex_index = vertex_offset + face_indices[cursor] + 1
                    if uv_corner_indices is not None:
                        texcoord_index = texcoord_offset + uv_corner_indices[cursor] + 1
                        refs.append(f"{vertex_index}/{texcoord_index}")
                    else:
                        refs.append(str(vertex_index))
                    cursor += 1
                handle.write("f " + " ".join(refs) + "\n")

            vertex_offset += len(points)
            total_vertices += len(points)
            total_faces += len(face_counts)

            if uv_primvar is not None:
                texcoord_offset += len(list(uv_primvar.Get()))

    return total_vertices, total_faces


def find_blender_executable(explicit_path: Path | None) -> Path | None:
    if explicit_path:
        return explicit_path if explicit_path.exists() else None

    candidates = [
        REPO_ROOT / "tools" / "blender" / "blender.exe",
        *sorted((REPO_ROOT / "tools").glob("blender-*/blender.exe")),
        Path("C:/Program Files/Blender Foundation/Blender 4.5/blender.exe"),
        Path("C:/Program Files/Blender Foundation/Blender 4.4/blender.exe"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def run_blender(
    blender_exe: Path,
    obj_path: Path,
    base_color_path: Path,
    roughness_path: Path,
    metallic_path: Path,
    normal_path: Path | None,
    dist_dir: Path,
    plate_diameter: float,
    decimate_ratio: float,
) -> None:
    script_path = REPO_ROOT / "scripts" / "blender_pipeline.py"
    stage_dir = dist_dir / "usdz_stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    glb_path = dist_dir / "spaghetti_final.glb"
    usdc_path = stage_dir / "spaghetti_final.usdc"

    command = [
        str(blender_exe),
        "--background",
        "--factory-startup",
        "--python",
        str(script_path),
        "--",
        "--obj-path",
        str(obj_path),
        "--base-color",
        str(base_color_path),
        "--roughness-map",
        str(roughness_path),
        "--metallic-map",
        str(metallic_path),
        "--glb-path",
        str(glb_path),
        "--usdc-path",
        str(usdc_path),
        "--plate-diameter",
        str(plate_diameter),
        "--glb-decimate-ratio",
        str(decimate_ratio),
    ]
    if normal_path is not None and normal_path.exists():
        command.extend(["--normal-map", str(normal_path)])

    subprocess.run(command, check=True)


def package_usdz(usdc_path: Path, usdz_path: Path) -> None:
    if usdz_path.exists():
        usdz_path.unlink()
    if not usdc_path.exists():
        raise FileNotFoundError(f"Missing staged USD export: {usdc_path}")
    UsdUtils.CreateNewUsdzPackage(str(usdc_path), str(usdz_path))


def print_file_report(path: Path) -> None:
    size_mb = path.stat().st_size / (1024 * 1024)
    print(f"{path.name}: {size_mb:.2f} MB")


def main() -> int:
    args = parse_args()
    usdz_path = args.usdz_path.expanduser().resolve()
    extract_dir = args.extract_dir.resolve()
    dist_dir = args.dist_dir.resolve()
    obj_path = extract_dir / "spaghetti.obj"
    roughness_path = extract_dir / "extracted_image_1.jpg_roughness.png"
    metallic_path = extract_dir / "extracted_image_1.jpg_metallic.png"
    normal_path = extract_dir / "extracted_image_2.jpg"
    usd_mesh_path = extract_dir / "temp.usdc"

    if not usdz_path.exists():
        raise FileNotFoundError(f"USDZ input not found: {usdz_path}")

    print(f"Extracting {usdz_path.name} -> {extract_dir}")
    extract_usdz(usdz_path, extract_dir)

    base_color_path = choose_base_color_texture(extract_dir)
    print(f"Selected base color texture: {base_color_path.name}")

    print(f"Converting {usd_mesh_path.name} -> {obj_path.name}")
    vertex_count, face_count = write_obj_from_usd(usd_mesh_path, obj_path)
    print(f"OBJ export complete: {vertex_count:,} vertices, {face_count:,} faces")

    if args.skip_blender:
        print("Skipping Blender stage by request.")
        return 0

    blender_exe = find_blender_executable(args.blender_exe)
    if blender_exe is None:
        raise FileNotFoundError(
            "Blender 4.x was not found. Pass --blender-exe or install a portable copy at tools/blender/blender.exe.",
        )

    dist_dir.mkdir(parents=True, exist_ok=True)
    print(f"Running Blender headless via {blender_exe}")
    run_blender(
        blender_exe=blender_exe,
        obj_path=obj_path,
        base_color_path=base_color_path,
        roughness_path=roughness_path,
        metallic_path=metallic_path,
        normal_path=normal_path if normal_path.exists() else None,
        dist_dir=dist_dir,
        plate_diameter=args.plate_diameter,
        decimate_ratio=args.glb_decimate_ratio,
    )

    staged_usdc = dist_dir / "usdz_stage" / "spaghetti_final.usdc"
    final_usdz = dist_dir / "spaghetti_final.usdz"
    print(f"Packaging {staged_usdc.name} -> {final_usdz.name}")
    package_usdz(staged_usdc, final_usdz)

    glb_path = dist_dir / "spaghetti_final.glb"
    print_file_report(glb_path)
    print_file_report(final_usdz)

    if glb_path.stat().st_size < 5 * 1024 * 1024:
        print("WARNING: spaghetti_final.glb is under 5 MB. Texture embedding likely failed.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
