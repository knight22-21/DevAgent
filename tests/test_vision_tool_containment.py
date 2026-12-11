"""read_image must keep its paths inside the project root, like the other file tools."""

from __future__ import annotations

import base64

from devagent.tools.registry import ToolRegistry
from devagent.tools.vision_tools import register_vision_tools

# A 1x1 PNG: enough for the tool to treat the file as an image.
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00"
    b"\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18"
    b"\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _registry(project_root) -> ToolRegistry:
    registry = ToolRegistry()
    register_vision_tools(registry, str(project_root), provider="anthropic")
    return registry


def test_relative_traversal_is_refused_and_the_file_is_never_read(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    secret = tmp_path / "secret.png"
    secret.write_bytes(_PNG)

    result = _registry(project).call("read_image", {"path": "../secret.png"})

    assert result == "[error] Path '../secret.png' escapes project root and all extra dirs", result
    # the refusal happens before the read: no bytes of the file reach the result
    assert base64.standard_b64encode(_PNG).decode() not in result


def test_absolute_path_outside_the_project_is_refused(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(_PNG)

    result = _registry(project).call("read_image", {"path": str(outside)})

    assert result.startswith("[error] Path "), result
    assert "escapes project root" in result, result


def test_an_image_inside_the_project_still_loads(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "shot.png").write_bytes(_PNG)

    result = _registry(project).call("read_image", {"path": "shot.png"})

    assert "Image loaded: shot.png" in result, result
    expected = ":" + base64.standard_b64encode(_PNG).decode()
    assert result.endswith(expected), "the image bytes are missing"


def test_a_missing_file_inside_the_project_still_says_not_found(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()

    result = _registry(project).call("read_image", {"path": "missing.png"})

    assert result == "[error] File not found: missing.png", result
