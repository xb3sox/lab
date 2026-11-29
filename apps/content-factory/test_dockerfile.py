"""The runtime image copies modules by name: every app module must be in that COPY line.

A new module missing here builds fine but crashes the container at import (ModuleNotFoundError).
"""
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent


def test_every_app_module_is_copied_into_the_image():
    dockerfile = (HERE / "Dockerfile").read_text(encoding="utf-8")
    copied = set(re.findall(r"content-factory/([A-Za-z0-9_]+\.py)", dockerfile))
    modules = {p.name for p in HERE.glob("*.py") if not p.name.startswith("test_") and p.name != "conftest.py"}
    missing = sorted(modules - copied)
    assert not missing, f"add to the Dockerfile COPY line: {missing}"
