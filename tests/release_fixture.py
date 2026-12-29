"""Produce controller evidence through an approved build using an in-process recording double."""
import hashlib
import io
import json
import os
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build
from mod_orchestra.fabric import mod_version


@contextmanager
def fake_jdk():
    """Inert input for toolchain fingerprinting only. No test should execute this file."""
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"JAVA_HOME": tmp}):
        home = Path(tmp)
        (home / "bin").mkdir()
        java = home / "bin" / ("java.exe" if os.name == "nt" else "java")
        java.write_bytes(b"fake java")
        yield java


LIBRARIES = {"dev-launch-injector": "0.2.1+build.8", "fabric-log4j-util": "1.0.2"}


def synthetic_jar(name):
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr(zipfile.ZipInfo("net/fabricmc/Example.class"), name.encode())
    return content.getvalue()


JARS = {name: synthetic_jar(name) for name in LIBRARIES}
KEYS = {name: hashlib.sha1(data, usedforsecurity=False).hexdigest().lstrip("0") or "0" for name, data in JARS.items()}


def library_path(root, name):
    version = LIBRARIES[name]
    base = root / ".gradle/blockminion-home/caches/modules-2/files-2.1/net.fabricmc"
    return base / name / version / KEYS[name] / f"{name}-{version}.jar"


def seed_game_files(root):
    assets = root / ".gradle/blockminion-home/caches/fabric-loom/assets"
    (assets / "indexes").mkdir(parents=True, exist_ok=True)
    (assets / "objects/aa").mkdir(parents=True, exist_ok=True)
    (assets / "indexes/1.21.1-17.json").write_text(json.dumps({"objects": {"dummy": {"hash": "a"*40, "size": 1}}}))
    (assets / "objects/aa" / ("a"*40)).write_bytes(b"a")
    for name in LIBRARIES:
        jar = library_path(root, name)
        jar.parent.mkdir(parents=True, exist_ok=True)
        jar.write_bytes(JARS[name])


def synthetic_build(store, pid, exit_code=0, *, warm=False):
    version = mod_version(store.project(pid))
    metadata = json.dumps({"id": pid, "version": version})

    def runner(cmd, *, cwd, log, **kwargs):
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("error: cannot find symbol" if exit_code else "Synthetic build", encoding="utf8")
        result = {"pid": 123, "exit_code": exit_code, "duration_s": 1, "killed": False, "timeout_s": 60}
        if exit_code:
            return result
        if warm:
            seed_game_files(cwd)
        libs = cwd / "build/libs"
        libs.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(libs / f"{pid}-{version}.jar", "w") as jar:
            jar.writestr("fabric.mod.json", metadata)
            jar.writestr("ModMain.class", b"synthetic")
        for path, content in [("resources/main/fabric.mod.json", metadata.encode()), ("classes/java/main/ModMain.class", b"synthetic")]:
            output = cwd / "build" / path
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
        return result

    approval = build.request_build(store, pid)
    store.decide_approval(approval["id"], True)
    with patch.object(build, "run_logged", side_effect=runner):
        return build.build_project(store, pid, approval["id"])
