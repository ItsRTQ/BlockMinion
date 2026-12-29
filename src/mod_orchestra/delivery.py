"""Offline installation kit for the exact controller-built release."""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from . import build, compatibility, evidence
from .execution import execution
from .state import Store, StateError


def _requirements(source: dict, data: bytes) -> dict:
    # Use the release's own pins. An older workspace need not match today's generator.
    text = build._release_properties(source)
    with zipfile.ZipFile(io.BytesIO(data)) as jar:
        depends = json.loads(jar.read("fabric.mod.json")).get("depends", {})
    names = {"minecraft": "Minecraft Java Edition", "loader": "Fabric Loader",
             "fabric_api": "Fabric API", "geckolib": "GeckoLib"}
    if not isinstance(depends, dict) or set(depends) - {"minecraft", "java", "fabricloader", "fabric-api", "geckolib"}:
        raise StateError("This mod declares dependencies outside the supported installation guide.")
    result = {"Java": str(source["profile"]["java_major"])}
    for key, label in names.items():
        values = re.findall(rf"(?m)^{key}_version=([A-Za-z0-9.+_-]{{1,80}})\r?$", text)
        if key == "geckolib" and not values and key not in depends:
            continue
        if len(values) != 1:
            raise StateError(f"Cannot verify the release version of {label}.")
        result[label] = values[0]
    return result


def _previous_build(store: Store, pid: str, version: str) -> dict | None:
    """Link to the release pinned at draft creation, without exporting draft or world metadata."""
    draft = store.get_setting(pid, "update_draft")
    if not isinstance(draft, dict) or draft.get("version") != version:
        return None
    base = draft.get("base_version")
    if (not isinstance(base, str) or base == version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,79}", base)
            or not all(isinstance(draft.get(k), str) and re.fullmatch(r"[a-f0-9]{64}", draft[k])
                       for k in ("base_revision", "base_jar"))):
        return None
    starts = store.events_of(pid, "UPDATE_STARTED")
    if not starts or starts[-1]["actor"] != "user" or starts[-1]["payload"] != draft:
        return None
    return {"version": base, "revision": draft["base_revision"], "sha256": draft["base_jar"]}


def _observations(store: Store, pid: str, source: dict, outputs: dict) -> dict:
    """Export bounded facts, never notes, file paths, logs, or player identifiers."""
    rows = store.evidence(pid)
    current = evidence.current_evidence_ids(store, pid, Path(source["root"]), rows)
    observations = {e["level"]: e for e in rows if e["id"] in current
                    and e["artifact_sha256"] in (None, outputs["artifact_sha256"])}
    if "BUILD_PASS" not in observations:
        raise StateError("Build evidence changed during packaging. Review this release again.")

    def checked(level):
        row = observations.get(level)
        if row and row["actor"] in ("user", "controller"):
            return {"by": row["actor"], "evidence_id": row["id"]}
        return None

    release = {"package": {"enabled": True}, "version": source["version"], **outputs}
    verdict = compatibility.compatibility(store, pid, release, rows)
    return {
        "generated": True,
        "build": checked("BUILD_PASS"),
        "server_boot": checked("SERVER_BOOT_PASS"),
        "client_boot": checked("CLIENT_BOOT_PASS"),
        "game_tests": checked("GAMETEST_PASS"),
        "gameplay": checked("CONTENT_VERIFIED"),
        "appearance": None,  # A gameplay report or a render is not a visual sign-off.
        "verified_update_from": verdict["source_version"] if verdict["compatible"] else None,
    }


def _guide(report: dict, language: str) -> str:
    filename, checks = report["file"], report["checks"]
    pins = "\n".join(f"  {name} {version}" for name, version in report["requires"].items())
    title = f"{report['mod']}  ·  {report['version']}\n{filename}\nSHA-256  {report['sha256']}"
    base = checks["verified_update_from"]
    spanish = language == "es"
    labels = {
        "build": ("Build", "Compilación"),
        "server_boot": ("Server startup", "Inicio del servidor"),
        "client_boot": ("Client startup", "Inicio del cliente"),
        "game_tests": ("Automated game tests", "Pruebas automáticas del juego"),
        "gameplay": ("Gameplay", "Jugabilidad"),
        "appearance": ("Appearance", "Aspecto visual"),
    }
    status = []
    for key, label in labels.items():
        entry = checks[key]
        if not entry:
            result = "sin confirmar" if spanish else "unconfirmed"
        elif entry["by"] == "user":
            result = "confirmado por el creador" if spanish else "confirmed by the creator"
        else:
            result = "verificado por BlockMinion" if spanish else "checked by BlockMinion"
        status.append(f"  {label[spanish]} — {result}")
    verification = "\n".join(status)
    if spanish:
        update = f"Actualización verificada desde {base} solo en la copia probada." if base else "Compatibilidad con mundos anteriores sin verificar."
        return f"""{title}

Requisitos para el cliente y el servidor · se obtienen por separado
{pins}

Instalación en un perfil nuevo
1. Extrae el ZIP. Prepara un perfil de Minecraft con Fabric Loader y las versiones indicadas arriba.
2. Abre la carpeta del perfil. Copia {filename} y los JAR de las bibliotecas indicadas en mods. Crea la carpeta si falta.
3. Inicia el perfil de Fabric y prueba el mod en un mundo nuevo.

Servidor
Usa un servidor Fabric de prueba con las mismas versiones. Con el servidor apagado, pon los mismos JAR en su carpeta mods. Inicia el servidor y entra con el cliente preparado. Prueba cada cambio y vuelve a entrar después de reiniciar.

Actualización
{update}
1. Cierra los clientes y detén el servidor. Conserva una copia completa de la instancia, incluidos el mundo, los datos de jugadores, la configuración y los mods anteriores.
2. Trabaja primero sobre otra copia. Sustituye el JAR anterior en el servidor y los clientes. Deja una sola versión del mod y de cada biblioteca.
3. Revisa inventarios, progreso y habilidades. Reinicia y vuelve a entrar. Si algo falta o aparece duplicado, conserva la versión original.

Recuperación
Detén la instancia y guarda aparte el estado actual. Restaura la copia completa en una carpeta limpia, con las versiones originales del cliente y servidor. Cambiar solo el JAR puede dañar el mundo. Revisa el progreso antes de seguir jugando. Se vuelve al momento de la copia.

Verificaciones de esta versión · release.json
{verification}
"""
    update = f"Update from {base} verified only on the rehearsed copy." if base else "Compatibility with previous worlds is unverified."
    return f"""{title}

Requirements for both client and server · obtain separately
{pins}

Fresh client install
1. Extract the ZIP. Set up a new Minecraft profile with Fabric Loader using the versions above.
2. Open the profile folder. Put {filename} and the listed library JARs in its mods folder. Create the folder if missing.
3. Launch the Fabric profile and try the mod in a new world.

Dedicated server
Use a test Fabric server with matching versions. With the server stopped, put the same JARs in its mods folder. Start the server and join with the prepared client. Try each change, restart the server and reconnect.

Update
{update}
1. Close clients and stop the server. Back up the entire instance, including the world, player data, configuration and previous mods.
2. Try the update on another copy first. Replace the old JAR on server and clients. Keep only one version of this mod and each library.
3. Check inventories, progress and abilities. Restart and reconnect. If anything is missing or duplicated, keep the original version.

Rollback
Stop the instance and save its current state separately. Restore the full backup into a clean folder with the original server and client versions. Swapping back only the JAR can damage a world. Check progress before continuing. Restoring returns you to the backup point.

Checks for this version · release.json
{verification}
"""


def package_bundle(store: Store, pid: str, version: str, revision: str, language: str) -> tuple[str, bytes]:
    if language not in ("en", "es"):
        raise StateError("Choose English or Spanish for the installation guide.")
    with execution(store, pid, "package"):
        source, outputs, filename, data = build._package_contents(store, pid, version, revision)
        report = {"mod": pid, "version": version, "revision": revision, "file": filename,
                  "sha256": outputs["artifact_sha256"], "requires": _requirements(source, data),
                  "previous_build": _previous_build(store, pid, version),
                  "checks": _observations(store, pid, source, outputs)}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(filename, data)
            archive.writestr("INSTALAR.txt" if language == "es" else "INSTALL.txt", _guide(report, language))
            archive.writestr("release.json", json.dumps(report, indent=2) + "\n")
        return filename[:-4] + ".zip", buffer.getvalue()
