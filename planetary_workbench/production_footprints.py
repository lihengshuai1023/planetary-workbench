"""Read-only fallback when a registered camera has no usable footprint."""
from .domain import ValidationError
from .production_inputs import check_source


def sample_missing(report, images, missing):
    from .camera_diagnostic import (prepare_cube, probe_workspace, isis_scratch,
                                    isolated_environment, check_tool)
    from .camera_sampling import measure
    from .pair_inputs import _outline
    prefix = report["selected_prefix"]
    data = next((item["path"] for item in report.get("auxiliary", []) if item["name"] == "ISISDATA"), None)
    outlines = {}
    for image in images:
        if image["id"] not in missing or not image.get("attached_camera"):
            continue
        # Read geometric samples only. No spiceinit, image copies or network queries.
        path = check_source(image)
        cube, label, tool = prepare_cube(path, prefix)
        if label["sha256"] != image["label_sha256"]:
            raise ValidationError("相机标签已变化，请刷新本地输入后重新检查范围")
        before = tool.stat()
        scratch_info = {}
        width, height = image["samples"], image["lines"]
        with (probe_workspace(cube, scratch_info, None) as (scratch, source, fds),
              isis_scratch(isolated_environment(prefix, data, scratch, scratch_info), scratch) as env):
            samples = measure("grid", source, tool, scratch, env, width, height, fds)
        check_tool(tool, before)
        check_source(image)
        outline = _outline(samples, width, height)
        if not outline:
            raise ValidationError(f"{image['name']} 的相机边界采样不完整，请核对相机和地形，或切回按研究区裁切。")
        outlines[image["id"]] = outline
    return outlines
