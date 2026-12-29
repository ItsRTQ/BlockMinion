"""Prepare a verified build for offline play without granting a build or a game launch."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zipfile
from functools import lru_cache
from pathlib import Path

from . import build, runtime_storage
from .broker import run_logged
from .execution import execution, files_under, safe_path
from .redact import redact
from .state import StateError, Store

ASSET_KIND = "prepare_minecraft_assets"
ASSET_TASK = "downloadAssets"
_LOG_LIMIT = 1024 * 1024
_CLIENT_DIRECTORY = re.compile(r"blockminion-runClient-[1-9][0-9]{0,4}")
_ASSET_FAILURE = re.compile(r"^> Task :downloadAssets FAILED\s*$", re.M)
# Loom 1.18.4's two additional launch libraries. Never build dependency requests from logs.
_RUNTIME = {"dev-launch-injector": "0.2.1+build.8", "fabric-log4j-util": "1.0.2"}
_MODULES = "caches/modules-2/files-2.1/net.fabricmc"
_ASSETS = ".gradle/blockminion-home/caches/fabric-loom/assets"
_INDEX = f"{_ASSETS}/indexes/1.21.1-17.json"
_OFFLINE_MISS = re.compile(r"^[ \t]*> No cached version of (\S+) available for offline mode\.\s*$", re.M)
_RENDER = re.compile(r"\[Render thread/INFO\][^\n]{0,100}(?:Sound engine started|Created: \d+x\d+.*-atlas)")


def client_log(path: Path) -> str:
    """Keep both startup evidence and the last error without exporting the log."""
    with path.open("rb") as stream:
        head = stream.read(_LOG_LIMIT)
        if stream.seek(0, os.SEEK_END) > _LOG_LIMIT:
            stream.seek(-_LOG_LIMIT, os.SEEK_END)
            head += b"\n" + stream.read(_LOG_LIMIT)
    return head.decode("utf-8", errors="replace")


def rendered(text: str, pid: str, version: str) -> bool:
    from .smoke import _loaded
    return _loaded(text, pid, version) and bool(_RENDER.search(text))


def startup_failure(text: str) -> str:
    # Never offer online recovery for an unrelated crash, even if a mod prints
    # something that looks like a Gradle error after startup.
    if re.search(r"Loading \d+ mods|\[Render thread/", text):
        return "CLIENT_FAILED"
    if (_ASSET_FAILURE.search(text) and "Execution failed for task ':downloadAssets'" in text
            and not re.search(r"^> Task :runClient\b", text, re.M)):
        return "DOWNLOAD_ASSETS"
    if (re.search(r"^> Task :runClient FAILED\s*$", text, re.M)
            and "Execution failed for task ':runClient'" in text
            and "Could not resolve all files for configuration ':runtimeClasspath'." in text):
        missing = set(_OFFLINE_MISS.findall(text))
        if missing and missing <= {f"net.fabricmc:{name}:{version}" for name, version in _RUNTIME.items()}:
            return "DOWNLOAD_RUNTIME"
    return "CLIENT_FAILED"


def _state(phase="idle", reason="NONE", attempt=None):
    return {"phase": phase, "reason": reason, "attempt": attempt}


def live_status(root: Path, pid: str, lock: dict | None) -> dict:
    if not lock:
        return _state()
    if lock.get("operation") == ASSET_TASK:
        return _state("preparing")
    if lock.get("operation") == "runClient":
        directory = lock.get("client_dir", "")
        if _CLIENT_DIRECTORY.fullmatch(directory) and lock.get("version"):
            try:
                log = safe_path(root, f"run/{directory}/controller.log")
                if rendered(client_log(log), pid, lock["version"]):
                    return _state("running")
            except (OSError, StateError):
                pass
        return _state("starting")
    return _state()


def client_status(store: Store, pid: str, source: dict, outputs: dict, tools: dict, *, fresh=False) -> dict:
    """Preflight a verified build. For launch failures require matching controller evidence.

    The old controller recorded redacted log paths but no revision on CLIENT_RUN.
    Reconstruct the consumed offline grant using the old directory, never the next one.
    """
    last_build = store.events_of(pid, "BUILD_RESULT")[-1]
    root = Path(source["root"])

    status = _preflight(root, last_build["id"], outputs["revision"], fresh=fresh)
    if status["phase"] == "blocked":
        return status
    attempt = next((e for e in reversed(store.events_of(pid, "LAUNCH_ATTEMPT"))
                    if e["actor"] == "controller" and e["payload"].get("task") == "runClient"), None)
    # A cold-cache preparation has a build anchor, even after an unrelated
    # crash. A failed task can leave files on disk without proving readiness.
    preparations = store.events_of(pid, "ASSET_RESULT")
    anchor = max(last_build["id"], attempt["id"] if attempt else 0)
    if preparations and preparations[-1]["id"] > anchor and preparations[-1]["actor"] == "controller":
        prep = preparations[-1]["payload"]
        if prep.get("revision") == outputs["revision"] and prep.get("attempt") == last_build["id"]:
            if prep.get("status") == "ASSETS_READY":
                return status
            return _state("assets_required", prep.get("reason", "ASSETS_FAILED"), last_build["id"])
    if status["phase"] != "idle" or not attempt or attempt["id"] <= last_build["id"]:
        return status
    entry = attempt["payload"]
    failed = _state("failed", "CLIENT_FAILED", attempt["id"])
    directory = Path(str(entry.get("log", ""))).parent.name
    if not _CLIENT_DIRECTORY.fullmatch(directory):
        return failed
    target = root / "run" / directory
    log = target / "controller.log"
    if entry.get("log") != redact(str(log)):
        return failed
    approval = next((a for a in store.approvals(pid) if a["id"] == entry.get("approval_id")), None)
    args = build._launch_payload(source, outputs, tools, target, "runClient")
    if "rehearsal" in entry:
        args["rehearsal"] = entry["rehearsal"]
    if not approval or approval["kind"] != build.OPERATIONS["runClient"] or approval["state"] != "CONSUMED":
        return failed
    if approval["digest"] != Store.digest(approval["kind"], args):
        return failed
    runs = store.events_of(pid, "CLIENT_RUN")
    if not runs or runs[-1]["id"] <= attempt["id"] or runs[-1]["actor"] != "controller":
        return failed
    result = runs[-1]["payload"]
    if result.get("log") != entry["log"] or result.get("target") != redact(str(target)):
        return failed
    if result.get("status") == "CLIENT_CLOSED":
        return status
    if result.get("status") != "CLIENT_FAILED":
        return failed
    reason = result.get("reason")
    if (reason in (None, "CLIENT_FAILED") and result.get("mod_loaded") is False
            and not result.get("mods_loaded") and result.get("exit_code")):
        try:
            reason = startup_failure(client_log(safe_path(root, log.relative_to(root))))
        except (StateError, OSError):
            pass
    if reason not in ("DOWNLOAD_ASSETS", "DOWNLOAD_RUNTIME"):
        if reason in ("CLIENT_TIMEOUT", "CLIENT_EARLY_EXIT"):
            failed["reason"] = reason
        return failed
    if preparations and preparations[-1]["id"] > runs[-1]["id"] and preparations[-1]["actor"] == "controller":
        prep = preparations[-1]["payload"]
        if prep.get("revision") == outputs["revision"] and prep.get("attempt") == attempt["id"]:
            if prep.get("status") == "ASSETS_READY":
                return status
            return _state("assets_required", prep.get("reason", "ASSETS_FAILED"), attempt["id"])
    return _state("assets_required", reason, attempt["id"])


# Loom 1.18.4 registers :downloadAssets with no prerequisites. Restrict the
# graph before execution. Gradle configuration itself is still unsandboxed.
_GUARD = """def isolated = new File(System.getProperty("blockminion.target")).canonicalFile
def required = [@RUNTIME@]
def modules = new File(gradle.gradleUserHomeDir, "@MODULES@")
gradle.beforeProject { project ->
    if (project != gradle.rootProject) throw new GradleException("Unexpected subproject")
    project.afterEvaluate {
        project.extensions.getByName("loom").runs.getByName("client").runDir(project.relativePath(isolated))
        // Loom may register this task later in afterEvaluate. Attach a lazy input
        // in the owning project, without adding a task or declaring dependencies.
        project.tasks.configureEach { candidate ->
            if (candidate.path == ":downloadAssets") {
                def runtime = project.configurations.getByName("runtimeClasspath")
                def libraries = runtime.incoming.artifactView { view ->
                    view.componentFilter { id ->
                        id instanceof org.gradle.api.artifacts.component.ModuleComponentIdentifier &&
                            id.group == "net.fabricmc" && required[id.module] == id.version
                    }
                }.files
                candidate.inputs.files(libraries).withPropertyName("blockminionClientLibraries")
                candidate.outputs.upToDateWhen { false }
                candidate.doFirst {
                    def jars = libraries.files
                    if (jars.size() != required.size()) throw new GradleException("Missing Fabric launch libraries")
                    required.each { name, version ->
                        def jar = jars.find { it.name == name + "-" + version + ".jar" }
                        def expected = new File(modules, name + "/" + version)
                        if (!jar || !jar.isFile() || jar.canonicalFile != jar.absoluteFile ||
                            jar.parentFile.parentFile != expected || !(jar.parentFile.name ==~ /[0-9a-f]{1,40}/))
                            throw new GradleException("Unexpected Fabric launch library location")
                        candidate.logger.lifecycle("BLOCKMINION_RUNTIME " + name + " " + jar.parentFile.name)
                    }
                }
            }
        }
    }
}
gradle.taskGraph.whenReady { graph ->
    def task = gradle.rootProject.tasks.getByName("downloadAssets")
    if (graph.allTasks.size() != 1 || !graph.hasTask(task) || task.path != ":downloadAssets" ||
        task instanceof JavaExec || !(task.class.name in ["net.fabricmc.loom.task.DownloadAssetsTask",
        "net.fabricmc.loom.task.DownloadAssetsTask_Decorated"]))
        throw new GradleException("Expected only the reviewed Loom asset task")
    def expected = new File(gradle.gradleUserHomeDir, "caches/fabric-loom/assets")
    if (task.getMinecraftVersion().get() != "1.21.1" ||
        task.getResourcesBaseUrl().get() != "https://resources.download.minecraft.net/" ||
        task.getAssetsDirectory().get().asFile.canonicalFile != expected.absoluteFile ||
        task.getLegacyResourcesDirectory().get().asFile.canonicalFile != new File(isolated, "resources"))
        throw new GradleException("Unexpected game version, resource host or asset directory")
}
""".replace("@RUNTIME@", ", ".join(f"'{k}': '{v}'" for k, v in _RUNTIME.items())).replace("@MODULES@", _MODULES)


def _cache_root(root: Path) -> Path:
    """Use extended Windows paths for cache I/O only. Keep the reviewed Gradle paths unchanged."""
    if os.name != "nt" or not root.is_absolute():
        return root
    path = str(root)
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return root
    if path.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path[2:])
    return Path("\\\\?\\" + path)


def _check_cache(root: Path) -> None:
    root = _cache_root(root)
    home = ".gradle/blockminion-home"
    for name in ("daemon", f"daemon/{build.PROFILE['gradle']}", "wrapper/dists"):
        directory = safe_path(root, f"{home}/{name}")
        if directory.exists():
            if not directory.is_dir():
                raise StateError("Expected a project-local Gradle directory.")
            for entry in directory.iterdir():
                safe_path(root, entry.relative_to(root))
    for rel in ("gradle.properties", "settings.gradle", "build.gradle"):
        text = safe_path(root, rel).read_text(encoding="utf8")
        if re.search(r"(?i)loom_(resources_base|version_manifests|experimental_versions|libraries_base|fabric_repository)|"
                     r"gradle\.(daemon\.registry\.base|user\.home)|(?:proxyHost|proxyPort)\b", text):
            raise StateError("Custom download or registry settings require a separate review.")
    # Neither a hash-named object nor its ancestors may alias another cache.
    for directory in ["caches/fabric-loom/assets", *(f"{_MODULES}/{name}/{v}" for name, v in _RUNTIME.items())]:
        for _ in files_under(root, f"{home}/{directory}"):
            pass


def _runtime_materialized(root: Path, text: str) -> bool:
    """Check the actual files selected by Gradle, never an arbitrary older file in the cache."""
    for name, version in _RUNTIME.items():
        keys = re.findall(rf"^BLOCKMINION_RUNTIME {re.escape(name)} ([0-9a-f]{{1,40}})\r?$", text, re.M)
        if len(keys) != 1 or not _valid_runtime_jar(root, name, version, keys[0]):
            return False
    return True


def _valid_runtime_jar(root: Path, name: str, version: str, key: str) -> bool:
    cache = f".gradle/blockminion-home/{_MODULES}/{name}/{version}/{key}"
    jar = safe_path(_cache_root(root), f"{cache}/{name}-{version}.jar")
    try:
        with jar.open("rb") as stream:
            # Gradle files-2.1 uses SHA-1 as a local cache key, sometimes
            # without leading zeros. This does not authenticate a publisher.
            checksum = hashlib.sha1(usedforsecurity=False)
            while chunk := stream.read(64 * 1024):
                checksum.update(chunk)
            if checksum.hexdigest() != key.zfill(40):
                return False
            with zipfile.ZipFile(stream) as archive:
                return any(entry.filename.endswith(".class") and entry.file_size for entry in archive.infolist())
    except (OSError, zipfile.BadZipFile):
        return False


def _materialized(root: Path) -> bool:
    """Loom validates hashes. Also require the index and its referenced objects on disk."""
    # This profile uses Minecraft asset index 17 and Loom's <version>-<id> naming.
    root = _cache_root(root)
    file = safe_path(root, _INDEX)
    if not file.is_file() or file.stat().st_size > 16 * 1024 * 1024:
        return False
    try:
        data = json.loads(file.read_bytes())
    except (ValueError, UnicodeError):
        return False
    entries = data.get("objects") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        return False
    buckets = {}
    for info in entries.values():
        key = info.get("hash") if isinstance(info, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{40}", key):
            return False
        if key[:2] not in buckets:
            buckets[key[:2]] = safe_path(root, f"{_ASSETS}/objects/{key[:2]}")
        path = safe_path(buckets[key[:2]], key)
        if not path.is_file() or path.stat().st_size != info.get("size"):
            return False
    return True


@lru_cache(maxsize=12)
def _asset_hint(root: Path, build_id: int, revision: str, signature: tuple) -> bool:
    """UI polling only. Approval and execution always inspect the files again."""
    return _materialized(root)


def _preflight(root: Path, build_id: int, revision: str, *, fresh: bool) -> dict:
    """Use the build event as the review anchor before any launch has happened."""
    root = _cache_root(root)
    missing = _state("assets_required", "GAME_FILES_MISSING", build_id)
    try:
        index = safe_path(root, _INDEX)
        objects = safe_path(root, f"{_ASSETS}/objects")
        if not index.is_file() or not objects.is_dir():
            return missing
        # Invalidate on index changes and additions/removals in the 256 hash buckets.
        # Expire periodically for in-place edits without stat'ing ~3900 files per poll.
        if fresh:
            ready = _materialized(root)
            if not ready:
                # A launch recheck can discover an in-place edit before the next UI poll.
                _asset_hint.cache_clear()
        else:
            info = index.stat()
            with os.scandir(objects) as children:
                buckets = sorted((e.name, e.stat(follow_symlinks=False).st_mtime_ns) for e in children
                                 if re.fullmatch("[0-9a-f]{2}", e.name))
            signature = (info.st_mtime_ns, info.st_size, tuple(buckets), int(time.monotonic() // 60))
            ready = _asset_hint(root, build_id, revision, signature)
        if not ready:
            return missing
        # Gradle's full resolution is only known after preparation. Check for a
        # usable cached JAR for each launch dependency, ignoring POM-only entries.
        for name, version in _RUNTIME.items():
            folder = f".gradle/blockminion-home/{_MODULES}/{name}/{version}"
            keys = [path.parent.name for path in files_under(root, folder)
                    if path.name == f"{name}-{version}.jar" and re.fullmatch("[0-9a-f]{1,40}", path.parent.name)]
            if not any(_valid_runtime_jar(root, name, version, key) for key in keys):
                return missing
        return _state()
    except (OSError, StateError):
        return _state("blocked", "UNSAFE")


def asset_args(store: Store, pid: str, *, held=False) -> dict:
    source, outputs = build._verified(store, pid, held=held)
    root = Path(source["root"])
    tools = build.toolchain(root)
    status = client_status(store, pid, source, outputs, tools, fresh=True)
    if status["phase"] != "assets_required":
        raise StateError("Game file preparation is unavailable. Review this version again.")
    _check_cache(root)
    target = build._target(root, ASSET_TASK)
    args = ["--no-daemon", "--console=plain", "--no-configuration-cache", "--no-build-cache",
            "-Dblockminion.target=" + str(target), "--init-script", str(target / "prepare.gradle"), ":downloadAssets"]
    return {"source": source, "outputs": outputs, "toolchain": tools, "target": str(target),
            "args": args, "guard": _GUARD, "attempt": status["attempt"]}


def request_assets(store: Store, pid: str, *, version: str, revision: str) -> dict:
    args = asset_args(store, pid)
    source, outputs, tools = args["source"], args["outputs"], args["toolchain"]
    if version != source["version"] or revision != outputs["revision"]:
        raise StateError("The selected release changed. Review it again.")
    review = (f"Prepare Minecraft 1.21.1 game files once for {pid} {version} at {redact(source['root'])}.\n"
              f"Reviewed JAR SHA256 {outputs['artifact_sha256']}, revision {revision}.\n"
              f"JDK 25 required: {redact(tools['java'])}. Gradle wrapper SHA256 {tools['launcher_hash']}.\n"
              "Online Gradle runs project configuration without a sandbox. Loom :downloadAssets also resolves "
              "the project's Fabric launch libraries (" + ", ".join(f"{k} {v}" for k, v in _RUNTIME.items()) +
              ") from runtimeClasspath. This may contact "
              "Minecraft servers and dependency repositories and download data into this project's isolated "
              "Gradle cache. One attempt including failure. No build or game launch is authorized.")
    return store.request_approval(pid, ASSET_KIND, args, review)


def prepare_assets(store: Store, pid: str, approval_id: str) -> dict:
    with execution(store, pid, ASSET_TASK) as active:
        args = asset_args(store, pid, held=True)
        root, target = Path(args["source"]["root"]), Path(args["target"])
        env = build.gradle_env(root)
        for key in list(env):
            if key.lower().endswith("_proxy"):
                env.pop(key)
        if not store.consume_approval(approval_id, pid, ASSET_KIND, args):
            raise StateError("Review and approve one online game file preparation.")
        result = {"status": "ASSETS_FAILED", "reason": "ASSETS_FAILED", "attempt": args["attempt"],
                  "revision": args["outputs"]["revision"]}
        try:
            target.mkdir(parents=True, exist_ok=False)
            safe_path(root, target.relative_to(root))
            with (target / "prepare.gradle").open("x", encoding="utf8") as script:
                script.write(_GUARD)
            log = target / "controller.log"
            seed = runtime_storage.run_seed(root, target, ASSET_TASK)
            rec = active.run(run_logged, [args["toolchain"]["launcher"], *args["args"]], cwd=root, log=log,
                             env=env, timeout=1800, max_output_bytes=4 * _LOG_LIMIT)
            runtime_storage.finish_run(store, pid, root, ASSET_TASK, target, seed)
            result.update(exit_code=rec["exit_code"], duration_s=rec["duration_s"])
            _check_cache(root)
            _, current = build._verified(store, pid, held=True)
            if current != args["outputs"]:
                raise StateError("Release changed during game file preparation.")
            if rec.get("killed") or rec.get("timed_out"):
                result["reason"] = "ASSETS_TIMEOUT"
            else:
                text = client_log(safe_path(root, log.relative_to(root)))
                if (rec["exit_code"] == 0 and re.search(r"^> Task :downloadAssets(?: UP-TO-DATE)?\s*$", text, re.M)
                        and re.search(r"^BUILD SUCCESSFUL\b", text, re.M) and _materialized(root)):
                    if _runtime_materialized(root, text):
                        result.update(status="ASSETS_READY", reason="NONE")
                    else:
                        result["reason"] = "RUNTIME_FAILED"
                elif "':runtimeClasspath'" in text or "Fabric launch librar" in text:
                    result["reason"] = "RUNTIME_FAILED"
            return result
        finally:
            _asset_hint.cache_clear()
            store.add_event(pid, "controller", "ASSET_RESULT", result)
