"""Small deterministic Fabric 1.21.1 prototype generator (Mojang mappings, Loom 1.18).

No generated executable is run and no downloaded script is evaluated.
The output is SOURCE ONLY until a separate verified Gradle build occurs.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import secrets
import struct
import time
import zlib
from pathlib import Path
from .state import StateError
from .execution import UnsafePath, safe_path
from .config import PROFILE, WRAPPER_DIR, WRAPPER_FILES, GENERATOR_VERSION
from .spec import Spec, Recipe, Drop, resolve_ingredient, resolve_result
from .textures import tinted_item_png, armor_layer_png, material_colors
from .gametest_gen import gametests_java
from .worldgen import structure_files, biome_json, dimension_files, dimension_key_java, dimension_registrations
from .armor3d import armor3d_materials, armor_item_java, armor_renderer_java, armor3d_assets, cls as a3cls
from .variants import variant_java, variant_resources, variant_recipes, variant_lang, variant_tag_members, enchantment_json
from .gear import gear_registrations, gear_item_ids, gear_recipes, tier_java, cls as gear_cls, sound_registrations, sounds_json, ore_worldgen_files, ore_registrations
from .geckolib import (GECKOLIB_VERSION, gradle_dependency_lines, main_registrations, entity_java, renderer_java,
                       client_init_java, placeholder_geo, placeholder_animation, placeholder_texture_size, entity_loot, class_name)
from .validation import InputError, safe_inside, ensure_new_directory


DEFAULT_MOD_VERSION = "1.0.0"


def mod_version(project: dict) -> str | None:
    """The intended first version or, after generation, the declared Gradle version. Never execute Gradle."""
    if project["status"] in ("IDEA", "PLAN_READY"):
        return DEFAULT_MOD_VERSION
    try:
        path = safe_path(Path(project["root"]), "gradle.properties")
        if not path.is_file() or path.stat().st_size > 64 * 1024:
            return None
        properties = path.read_text(encoding="utf8")
    except (OSError, UnicodeError, UnsafePath):
        return None
    versions = re.findall(r"(?m)^[ \t]*version[ \t]*[=:][ \t]*([\w.+-]{1,80})[ \t]*$", properties)
    return versions[-1] if versions else None


def placeholder_png(name: str, size: int = 16, height: int | None = None) -> bytes:
    """Deterministic pixel art placeholder PNG using only Python stdlib (size x height, default square)."""
    width, height = size, height or size
    digest = hashlib.sha256(name.encode()).digest()
    main = (40 + digest[0] % 170, 40 + digest[1] % 170, 40 + digest[2] % 170)
    outline = tuple(max(0, c - 50) for c in main)
    shine = tuple(min(255, c + 50) for c in main)
    rows = []
    for y in range(height):
        pixels = []
        for x in range(width):
            edge = x in (0, width - 1) or y in (0, height - 1)
            alternate = ((x // 4) + (y // 4)) % 2 == 0
            color = outline if edge else shine if alternate else main
            pixels.extend([*color, 255])
        rows.append(b"\x00" + bytes(pixels))
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


STAGING_DIRNAME = ".staging"
STAGING_ORPHAN_AGE = 3600  # seconds; stagings older than this are leftovers of a dead process
_STAGE_RECEIPT = ".mod-orchestra/.staging-owner"
_MANIFEST = ".mod-orchestra/generation-manifest.json"


def staging_dir_for(spec: Spec, directory: Path) -> Path:
    """Keep the full ID and a unique suffix. Only add the name when it fits the Windows staging path budget."""
    slug = re.sub(r"[^a-z0-9]+", "_", spec.name.lower()).strip("_")
    label = f"{slug}-{spec.mod_id}"
    if not slug or slug == spec.mod_id or len(label) > 40:
        label = spec.mod_id
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(2)  # unique within a second
    return directory.parent / STAGING_DIRNAME / f"{label}-{stamp}"


def _stage_receipt(folder: Path, manifest_hash: str, written: dict) -> bytes:
    """A byte-identical replacement is no longer the file we staged."""
    info = folder.lstat()
    identities = hashlib.sha256()
    for name in sorted(written):
        if name != _STAGE_RECEIPT:
            st = safe_path(folder, name).lstat()
            identities.update(json.dumps([name, st.st_dev, st.st_ino, st.st_mtime_ns]).encode())
    return json.dumps([folder.name, info.st_dev, info.st_ino, manifest_hash, identities.hexdigest()]).encode()


def _stage_inventory(projects_root: Path, folder: Path, written: dict[str, str], *, moved=()):
    """Verify against our original writes, never a manifest reloaded from disk."""
    safe_path(projects_root, folder.relative_to(projects_root))
    dirs = {p for name in written for p in Path(name).parents}
    controller_files = {target for target, _ in moved}
    todo, seen = [folder], []
    while todo:
        for child in todo.pop().iterdir():
            safe_path(projects_root, child.relative_to(projects_root))
            if child in controller_files:
                continue
            rel = child.relative_to(folder)
            if child.is_dir():
                if rel not in dirs:
                    return None
                todo.append(child)
            elif rel.as_posix() not in written or written[rel.as_posix()] != hashlib.sha256(child.read_bytes()).hexdigest():
                return None
            else:
                seen.append(child)
    return (seen, dirs) if len(seen) == len(written) else None


def _remove_staging(projects_root: Path, folder: Path, written: dict[str, str]) -> bool:
    """Verify the entire tree before unlinking only files written by the generator."""
    inventory = _stage_inventory(projects_root, folder, written)
    if inventory is None:
        return False
    seen, dirs = inventory
    for child in seen:
        safe_path(projects_root, child.relative_to(projects_root)).unlink()
    for rel in sorted(dirs - {Path(".")}, key=lambda p: len(p.parts), reverse=True):
        safe_path(projects_root, folder.relative_to(projects_root) / rel).rmdir()
    folder.rmdir()
    return True


def sweep_orphan_stagings(projects_root: Path, max_age: int = STAGING_ORPHAN_AGE) -> list[str]:
    """An old folder name alone never authorizes deletion."""
    staging_root = safe_path(projects_root, STAGING_DIRNAME)
    removed: list[str] = []
    if not staging_root.is_dir():
        return removed
    now = time.time()
    for entry in staging_root.iterdir():
        if not re.fullmatch(r"[a-z0-9_-]+-\d{8}-\d{6}-[0-9a-f]{4}", entry.name):
            continue
        try:
            safe_path(staging_root, entry.name)
            if not entry.is_dir() or now - entry.stat().st_mtime <= max_age:
                continue
            marker = safe_path(entry, _STAGE_RECEIPT).read_bytes()
            raw = safe_path(entry, _MANIFEST).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            manifest = json.loads(raw)
            files = manifest.get("files")
            if (manifest.get("generator") != "mod-orchestra 0.1.0" or manifest.get("revisions")
                    or not isinstance(files, dict) or not WRAPPER_FILES.items() <= files.items()
                    or any(k not in WRAPPER_FILES and k not in {
                        "build.gradle", "settings.gradle", "gradle.properties", "gradle/wrapper/gradle-wrapper.properties",
                        ".gitignore", "README.md", "fabric-profile.lock.json",
                    } and not k.startswith("src/main/") for k in files)):
                continue
            known = files | {_MANIFEST: digest, _STAGE_RECEIPT: hashlib.sha256(marker).hexdigest()}
            if marker != _stage_receipt(entry, digest, known):
                continue
            if _remove_staging(projects_root, entry, known):
                removed.append(entry.name)
        except (OSError, UnsafePath, ValueError, TypeError, AttributeError):
            continue
    return removed


def _retry_windows_lock(operation) -> None:
    """Briefly tolerate access, sharing and lock violations from Windows file scanners."""
    delays = iter((0.025, 0.05, 0.1, 0.2, 0.4))
    retry = False
    while True:
        try:
            operation(retry=retry)
            return
        except OSError as exc:
            delay = next(delays, None)
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
            retry = True


def generate(spec: Spec, directory: Path) -> dict:
    """Write an entirely new workspace with a generated/UNVERIFIED status.

    SEC-001 atomic staging: files are written and hash-validated in a sibling staging
    directory, then moved into place with one os.replace(). The final path either does
    not exist or is a complete, validated workspace; a crash mid-way leaves only a
    staging directory that the next generate sweeps.
    """
    directory = Path(directory).expanduser()
    controller_dir = None
    original = None
    if directory.exists():
        original = safe_path(directory.parent, directory.name).lstat()
        # The controller may already own <workspace>/.mod-orchestra (run logs from an interpreter pass made before
        # generation). That is not user content: keep it and treat the directory as empty otherwise.
        entries = [e for e in directory.iterdir()] if not directory.is_symlink() else [None]
        if entries == [directory / ".mod-orchestra"] and not (directory / ".mod-orchestra").is_symlink():
            controller_dir = directory / ".mod-orchestra"
        else:
            ensure_new_directory(directory)  # raises on nonempty/symlink; empty dir is replaced below
    sweep_orphan_stagings(directory.parent)
    staging = staging_dir_for(spec, directory)
    staging.parent.mkdir(parents=True, exist_ok=True)
    safe_path(directory.parent, staging.relative_to(directory.parent))
    staging.mkdir()  # An existing directory, even if empty, is not this attempt's to clean.
    owned = staging.lstat()
    moved = []
    cleared = False
    written: dict[str, str] = {}
    try:
        output = _generate_into(spec, staging, written=written)
        # An interrupted validation must leave a verifiable, unpublished tree.
        marker = _stage_receipt(staging, written[_MANIFEST], written)
        with safe_path(staging, _STAGE_RECEIPT).open("xb") as record:
            record.write(marker)
        written[_STAGE_RECEIPT] = hashlib.sha256(marker).hexdigest()
        checked = validate_generated(staging)
        if checked["status"] != "PASS":
            raise StateError("Staged source failed integrity validation before install: " + str(checked["problems"][:5]))
        if original is not None and not os.path.samestat(original, safe_path(directory.parent, directory.name).lstat()):
            raise FileExistsError("The destination changed during generation.")
        if controller_dir is not None:
            # merge the controller's pre-generation files (runs/) into the staged .mod-orchestra, then clear the dir
            safe_path(directory, ".mod-orchestra")
            for item in controller_dir.iterdir():
                target = staging / ".mod-orchestra" / item.name
                if target.exists():
                    raise FileExistsError("A pre-generation file conflicts with the staging manifest.")
                item.rename(target)
                moved.append((target, item))
            controller_dir.rmdir()
        if original is not None:
            directory.rmdir()  # known empty now
            cleared = True

        def install(*, retry):
            safe_path(directory.parent, staging.relative_to(directory.parent))
            if (not os.path.samestat(owned, staging.lstat())
                    or safe_path(staging, _STAGE_RECEIPT).read_bytes() != marker):
                raise StateError("Staging ownership changed during generation.")
            if retry and (_stage_inventory(directory.parent, staging, written, moved=moved) is None
                          or _stage_receipt(staging, written[_MANIFEST], written) != marker):
                raise StateError("Staged files changed during generation.")
            if safe_path(directory.parent, directory.name).exists():
                raise FileExistsError("The destination appeared during generation.")
            os.replace(staging, directory)

        _retry_windows_lock(install)
    except Exception:
        try:
            if os.path.samestat(owned, safe_path(directory.parent, staging.relative_to(directory.parent)).lstat()):
                if moved:
                    if cleared:
                        directory.mkdir()  # Never merge into an unexpected new destination.
                    elif not os.path.samestat(original, safe_path(directory.parent, directory.name).lstat()):
                        raise FileExistsError("The destination changed during generation.")
                    safe_path(directory, ".mod-orchestra").mkdir(exist_ok=True)
                    for source, target in moved:
                        if not safe_path(directory, target.relative_to(directory)).exists():
                            safe_path(staging, source.relative_to(staging)).rename(target)
                if (_STAGE_RECEIPT not in written
                        or _stage_receipt(staging, written[_MANIFEST], written) == marker):
                    _remove_staging(directory.parent, staging, written)
        except (OSError, UnsafePath):
            pass
        raise

    def remove_marker(*, retry):
        installed_marker = safe_path(directory, _STAGE_RECEIPT)
        if os.path.samestat(owned, directory.lstat()) and installed_marker.read_bytes() == marker:
            installed_marker.unlink()

    try:
        _retry_windows_lock(remove_marker)
    except (OSError, UnsafePath):
        pass  # Installation has committed; do not turn an inaccessible marker into a failed generation.
    output["path"] = str(directory)
    output["manifest"] = str(directory / ".mod-orchestra" / "generation-manifest.json")
    output["staged_as"] = staging.name
    output["static_validation"] = checked | {"root": str(directory)}
    return output


def _generate_into(spec: Spec, directory: Path, *, written: dict[str, str] | None = None) -> dict:
    if spec.questions:
        raise InputError("Cannot generate until blocking questions are resolved: " + "; ".join(spec.questions))
    from .spec import has_content
    if not has_content(spec):
        raise InputError("Nothing to generate: the spec has no items, blocks, mobs, materials (tools/armor), foods, enchantments, structures, biomes, dimensions or sounds")
    if spec.profile != PROFILE["id"]:
        raise InputError("Unsupported target profile")
    directory = Path(directory).expanduser()
    ensure_new_directory(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if written is None:
        written = {}

    def put(relative: str, content: str | bytes) -> None:
        target = safe_inside(directory, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise InputError("No overwrite permitted: " + relative)
        raw = content.encode("utf-8") if isinstance(content, str) else content
        with target.open("xb") as f:
            f.write(raw)
        written[relative] = hashlib.sha256(raw).hexdigest()

    p = PROFILE
    put("settings.gradle", f"""pluginManagement {{
    repositories {{
        maven {{
            name = 'Fabric'
            url = 'https://maven.fabricmc.net/'
        }}
        mavenCentral()
        gradlePluginPortal()
    }}
}}

rootProject.name = '{spec.mod_id}'
""")
    put("gradle.properties", f"""org.gradle.jvmargs=-Xmx2G
org.gradle.parallel=true
org.gradle.configuration-cache=true

# Fabric Properties (profile {p['id']}; see https://fabricmc.net/develop)
minecraft_version={p['minecraft']}
loader_version={p['fabric_loader']}
loom_version={p['loom']}

# Mod Properties
version={DEFAULT_MOD_VERSION}
group={spec.package}
archives_base_name={spec.mod_id}

# Dependencies
fabric_api_version={p['fabric_api']}
{"geckolib_version=" + GECKOLIB_VERSION if needs_geckolib(spec) else ""}
""")
    gecko_repo, gecko_dep = "", ""
    if needs_geckolib(spec):
        repo_block, dep_line = gradle_dependency_lines()
        gecko_repo = "repositories {\n" + repo_block + "\n}\n\n"
        gecko_dep = dep_line + "\n"
    put("build.gradle", f"""plugins {{
    id '{p['loom_plugin']}' version "${{loom_version}}"
}}

base {{ archivesName = project.archives_base_name }}

loom {{
    mods {{
        "{spec.mod_id}" {{
            sourceSet sourceSets.main
        }}
    }}
    runs {{
        gametest {{
            server()
            name "Game Test"
            vmArg "-Dfabric-api.gametest"
            vmArg "-Dfabric-api.gametest.report-file=${{layout.buildDirectory.get()}}/gametest/junit.xml"
            runDir "build/gametest"
        }}
    }}
}}

{gecko_repo}dependencies {{
    // To change the versions see the gradle.properties file
    minecraft "com.mojang:minecraft:${{project.minecraft_version}}"
    mappings loom.officialMojangMappings()
    modImplementation "net.fabricmc:fabric-loader:${{project.loader_version}}"
    modImplementation "net.fabricmc.fabric-api:fabric-api:${{project.fabric_api_version}}"
{gecko_dep}}}

processResources {{
    def version = project.version
    inputs.property "version", version
    filesMatching("fabric.mod.json") {{
        expand "version": version
    }}
}}

tasks.withType(JavaCompile).configureEach {{
    it.options.release = {p['java_major']}
    it.options.encoding = 'UTF-8'
}}

java {{
    sourceCompatibility = JavaVersion.VERSION_{p['java_major']}
    targetCompatibility = JavaVersion.VERSION_{p['java_major']}
}}
""")
    # Official Gradle wrapper (Apache-2.0), hash-verified against resources/gradle-wrapper/PROVENANCE.md.
    for relative, expected in WRAPPER_FILES.items():
        put(relative, verified_wrapper_file(relative, expected))
    if os.name != "nt":
        gradlew = directory / "gradlew"
        gradlew.chmod(gradlew.stat().st_mode | 0o111)
    put("gradle/wrapper/gradle-wrapper.properties", f"""distributionBase=GRADLE_USER_HOME
distributionPath=wrapper/dists
distributionUrl=https\\://services.gradle.org/distributions/gradle-{p['gradle']}-bin.zip
distributionSha256Sum={p['gradle_dist_sha256']}
networkTimeout=10000
retries=0
retryBackOffMs=500
validateDistributionUrl=true
zipStoreBase=GRADLE_USER_HOME
zipStorePath=wrapper/dists
""")
    put(".gitignore", ".gradle/\nbuild/\nrun/\n.idea/\n*.class\n")
    put("README.md", f"""# {spec.name}

Generated by BlockMinion. **SOURCE GENERATED — NOT BUILD VERIFIED.**

Minecraft {p['minecraft']} / Fabric Loader {p['fabric_loader']} / Loom {p['loom']} / Mojang mappings / compile target Java {p['java_major']}.

### Build

1. Review generated source and dependencies.
2. Install JDK {p['gradle_jdk_major']} (required to run Gradle {p['gradle']} + Loom). Sources compile with `--release {p['java_major']}`, so no separate JDK {p['java_major']} is needed.
3. In BlockMinion, review the project and toolchain, then approve one build. Gradle runs without a sandbox. Each retry requires a new approval. The official Gradle {p['gradle']} wrapper (hash-verified, Apache-2.0) checks the distribution download against `distributionSha256Sum`.
4. After a successful build, use **Package** in BlockMinion to download the current JAR.
5. Use **Test** and approve one isolated Minecraft launch. Verify in person that the mod loads, the content works and the visuals look right before reporting those results.

No existing Minecraft launcher installation is needed to compile, but network access is needed on initial Gradle resolution.

Your idea: {spec.idea}
""")
    put("fabric-profile.lock.json", json.dumps(p, indent=2) + "\n")
    java_dir = "src/main/java/" + spec.package.replace(".", "/")
    # Mojang official mappings (1.21.1). Yarn names differ; keep this table in one place.
    lines = [
        f"package {spec.package};", "",
        "import net.fabricmc.api.ModInitializer;",
        "import net.fabricmc.fabric.api.itemgroup.v1.ItemGroupEvents;",
        "import net.minecraft.core.Registry;",
        "import net.minecraft.core.registries.BuiltInRegistries;",
        "import net.minecraft.resources.ResourceLocation;",
        "import net.minecraft.world.item.BlockItem;",
        "import net.minecraft.world.item.CreativeModeTabs;",
        "import net.minecraft.world.item.Item;",
        "import net.minecraft.world.level.block.Block;",
        "import net.minecraft.world.level.block.state.BlockBehaviour;",
        "import org.slf4j.Logger;",
        "import org.slf4j.LoggerFactory;",
    ] + [f"import {i};" for i in main_registrations(spec)[0]] + [f"import {i};" for i in variant_java(spec)[0]] + [f"import {i};" for i in gear_registrations(spec)[0]] + [f"import {i};" for i in sound_registrations(spec)[0]] + [f"import {i};" for i in ore_registrations(spec)[0]] + ([
        "import net.fabricmc.fabric.api.itemgroup.v1.FabricItemGroup;",
        "import net.minecraft.core.registries.Registries;",
        "import net.minecraft.network.chat.Component;",
        "import net.minecraft.resources.ResourceKey;",
        "import net.minecraft.world.item.CreativeModeTab;",
        "import net.minecraft.world.item.ItemStack;",
    ] if spec.tab else []) + [
        "",
        "public class ModMain implements ModInitializer {",
        f'    public static final String MOD_ID = "{spec.mod_id}";',
        "    public static final Logger LOGGER = LoggerFactory.getLogger(MOD_ID);",
        "",
        "    private static ResourceLocation id(String path) {",
        "        return ResourceLocation.fromNamespaceAndPath(MOD_ID, path);",
        "    }",
        "",
    ]
    for feature in spec.features:
        varname = feature.identifier.upper()
        if feature.kind == "item":
            lines.append(f'    public static final Item {varname} = Registry.register(BuiltInRegistries.ITEM, id("{feature.identifier}"), new Item(new Item.Properties()));')
        else:
            tool = feature.tool or "pickaxe"
            props = "BlockBehaviour.Properties.of().strength(3.0F)" + (".requiresCorrectToolForDrops()" if tool != "none" else "")
            lines.append(f'    public static final Block {varname} = Registry.register(BuiltInRegistries.BLOCK, id("{feature.identifier}"), new Block({props}));')
            lines.append(f'    public static final Item {varname}_ITEM = Registry.register(BuiltInRegistries.ITEM, id("{feature.identifier}"), new BlockItem({varname}, new Item.Properties()));')
    # dedupe imports (several generators may ask for the same class), keep order
    seen_imports: set[str] = set(); deduped = []
    for l in lines:
        if l.startswith("import "):
            if l in seen_imports: continue
            seen_imports.add(l)
        deduped.append(l)
    lines = deduped
    mob_imports, mob_fields, mob_init = main_registrations(spec)
    _, variant_fields, variant_init = variant_java(spec)
    if variant_fields:
        lines += ["", "    // Block variants (stairs/slab/fence/wall) of the blocks above"] + variant_fields
    lines += mob_fields
    gear_imports, gear_fields, gear_init = gear_registrations(spec)
    if gear_fields:
        lines += ["", "    // Tools, armor and food (generated from materials/foods in the spec)"] + gear_fields
    dim_fields, dim_init = dimension_registrations(spec)
    if dim_fields:
        lines += ["", "    // Dimension keys (right-click to travel)"] + dim_fields
    _, sound_fields = sound_registrations(spec)
    if sound_fields:
        lines += ["", "    // Sounds: assets/<mod>/sounds/<id>.ogg (upload your .ogg; play with level.playSound(null, pos, X_SOUND, SoundSource.NEUTRAL, 1f, 1f))"] + sound_fields
    def item_const(feature):
        return feature.identifier.upper() + ("_ITEM" if feature.kind == "block" else "")
    if spec.tab:
        icon = next((f for f in spec.features if f.identifier == spec.tab_icon), spec.features[0] if spec.features else None)
        icon_expr = f"new ItemStack({item_const(icon)})" if icon else f"new ItemStack({spec.mobs[0].identifier.upper()}_SPAWN_EGG)"
        lines += ["",
                  f'    public static final ResourceKey<CreativeModeTab> TAB_KEY = ResourceKey.create(Registries.CREATIVE_MODE_TAB, id("{tab_id(spec)}"));',
                  "    public static final CreativeModeTab TAB = FabricItemGroup.builder()",
                  f"        .icon(() -> {icon_expr})",
                  f'        .title(Component.translatable("itemGroup.{spec.mod_id}.{tab_id(spec)}"))',
                  "        .displayItems((params, output) -> {"]
        for feature in spec.features:
            lines.append(f"            output.accept({item_const(feature)});")
        for m in spec.mobs:
            lines.append(f"            output.accept({m.identifier.upper()}_SPAWN_EGG);")
        for gid in gear_item_ids(spec):
            lines.append(f"            output.accept({gid.upper()});")
        for _, _, vid in __import__("mod_orchestra.variants", fromlist=["variant_ids"]).variant_ids(spec):
            lines.append(f"            output.accept({vid.upper()}_ITEM);")
        for d in spec.dimensions:
            lines.append(f"            output.accept({(d.key_item or d.identifier + '_key').upper()});")
        lines += ["        })", "        .build();"]
    lines += ["", "    @Override", "    public void onInitialize() {"]
    if spec.tab:
        lines.append("        Registry.register(BuiltInRegistries.CREATIVE_MODE_TAB, TAB_KEY, TAB);")
    lines += mob_init
    lines += variant_init
    lines += gear_init
    lines += ore_registrations(spec)[1]
    lines += dimension_registrations(spec)[1]
    for feature in spec.features:
        group = "BUILDING_BLOCKS" if feature.kind == "block" else "INGREDIENTS"
        lines.append(f"        ItemGroupEvents.modifyEntriesEvent(CreativeModeTabs.{group}).register(entries -> entries.accept({item_const(feature)}));")
    lines += ["    }", "}"]
    put(f"{java_dir}/ModMain.java", "\n".join(lines) + "\n")
    from .model3d import support_java as _m3d_support   # 3D items and the animation contract: present from day one so the coder can build on them
    from .blocks3d import support_java as _b3d_support
    for name, src in {**_m3d_support(spec.package), **_b3d_support(spec.package)}.items():
        put(f"{java_dir}/{name}", src)
    put(f"src/main/resources/assets/{spec.mod_id}/model3d/index.json", json.dumps({"items": [], "blocks": []}, indent=2) + "\n")
    put("src/main/resources/fabric.mod.json", json.dumps({
        "schemaVersion": 1, "id": spec.mod_id, "version": "${version}", "name": spec.name,
        "description": "Generated Fabric starter from a user idea", "environment": "*",
        "entrypoints": {"main": [spec.package + ".ModMain", spec.package + ".model3d.Block3DInit"],
                        "client": ([spec.package + ".client.ModClient"] if spec.mobs else []) + [spec.package + ".client.Model3DClient", spec.package + ".client.Block3DClient"],
                        "fabric-gametest": [spec.package + ".gametest.ModGameTests"]},
        "depends": {"fabricloader": ">=" + p["fabric_loader"], "minecraft": "~1.21.1", "java": ">=21", "fabric-api": "*",
                    **({"geckolib": ">=4.7"} if needs_geckolib(spec) else {})},
        "license": "ARR",
    }, indent=2) + "\n")
    res = f"src/main/resources/assets/{spec.mod_id}"
    put("src/main/resources/pack.mcmeta", json.dumps({"pack": {"pack_format": 34, "description": spec.name + " assets"}}, indent=2) + "\n")
    lang = {}
    for feature in spec.features:
        key = feature.identifier
        lang[f"{'block' if feature.kind == 'block' else 'item'}.{spec.mod_id}.{key}"] = feature.label
        if feature.kind == "item":
            put(f"{res}/models/item/{key}.json", json.dumps({"parent": "item/generated", "textures": {"layer0": f"{spec.mod_id}:item/{key}"}}, indent=2) + "\n")
            put(f"{res}/textures/item/{key}.png", feature_texture(spec, feature))
        else:
            put(f"{res}/blockstates/{key}.json", json.dumps({"variants": {"": {"model": f"{spec.mod_id}:block/{key}"}}}, indent=2) + "\n")
            put(f"{res}/models/block/{key}.json", json.dumps({"parent": "block/cube_all", "textures": {"all": f"{spec.mod_id}:block/{key}"}}, indent=2) + "\n")
            put(f"{res}/models/item/{key}.json", json.dumps({"parent": f"{spec.mod_id}:block/{key}"}, indent=2) + "\n")
            put(f"{res}/textures/block/{key}.png", feature_texture(spec, feature))
            drop = next((d for d in spec.drops if d.block == key), None)
            put(f"src/main/resources/data/{spec.mod_id}/loot_table/blocks/{key}.json", json.dumps(loot_table_json(spec, key, drop), indent=2) + "\n")
    for m in spec.materials:
        put(f"{java_dir}/gear/{gear_cls(m.identifier)}Tier.java", tier_java(spec, m))
        base, acc = material_colors(spec.mod_id + "/" + m.identifier, m.color or None, m.accent or None)
        for kind in m.tools:
            key = f"{m.identifier}_{kind}"
            put(f"{res}/models/item/{key}.json", json.dumps({"parent": "item/handheld", "textures": {"layer0": f"{spec.mod_id}:item/{key}"}}, indent=2) + "\n")
            put(f"{res}/textures/item/{key}.png", tinted_item_png(kind, base, acc))
            lang[f"item.{spec.mod_id}.{key}"] = f"{m.label} {kind.capitalize()}"
        for kind in m.armor:
            key = f"{m.identifier}_{kind}"
            put(f"{res}/models/item/{key}.json", json.dumps({"parent": "item/generated", "textures": {"layer0": f"{spec.mod_id}:item/{key}"}}, indent=2) + "\n")
            put(f"{res}/textures/item/{key}.png", tinted_item_png("ingot" if kind in ("chestplate", "leggings") else "gem", base, acc))
            lang[f"item.{spec.mod_id}.{key}"] = f"{m.label} {kind.capitalize()}"
        if m.armor:
            put(f"{res}/textures/models/armor/{m.identifier}_layer_1.png", armor_layer_png(1, base, acc, tuple(m.armor)))
            put(f"{res}/textures/models/armor/{m.identifier}_layer_2.png", armor_layer_png(2, base, acc, tuple(m.armor)))
    for f in spec.foods:
        base, acc = material_colors(spec.mod_id + "/" + f.identifier, f.color or None)
        put(f"{res}/models/item/{f.identifier}.json", json.dumps({"parent": "item/generated", "textures": {"layer0": f"{spec.mod_id}:item/{f.identifier}"}}, indent=2) + "\n")
        put(f"{res}/textures/item/{f.identifier}.png", tinted_item_png("food", base, acc))
        lang[f"item.{spec.mod_id}.{f.identifier}"] = f.label
    for rel, data in ore_worldgen_files(spec).items():
        put("src/main/resources/" + rel, json.dumps(data, indent=2) + "\n")
    for rel, data in variant_resources(spec).items():
        put("src/main/resources/" + rel, json.dumps(data, indent=2) + "\n")
    for rel, data in structure_files(spec).items():
        put("src/main/resources/" + rel, data if isinstance(data, bytes) else json.dumps(data, indent=2) + "\n")
    for b in spec.biomes:
        put(f"src/main/resources/data/{spec.mod_id}/worldgen/biome/{b.identifier}.json", json.dumps(biome_json(spec, b), indent=2) + "\n")
        lang[f"biome.{spec.mod_id}.{b.identifier}"] = b.label
    for rel, data in dimension_files(spec).items():
        put("src/main/resources/" + rel, json.dumps(data, indent=2) + "\n")
    for d in spec.dimensions:
        key = d.key_item or f"{d.identifier}_key"
        put(f"{java_dir}/{''.join(x.capitalize() for x in d.identifier.split('_'))}KeyItem.java", dimension_key_java(spec, d))
        put(f"{res}/models/item/{key}.json", json.dumps({"parent": "item/generated", "textures": {"layer0": f"{spec.mod_id}:item/{key}"}}, indent=2) + "\n")
        put(f"{res}/textures/item/{key}.png", tinted_item_png("gem", *material_colors(spec.mod_id + "/" + key)))
        lang[f"item.{spec.mod_id}.{key}"] = f"{d.label} Key"
        lang[f"structure.{spec.mod_id}.{d.identifier}"] = d.label
    for st in spec.structures:
        lang[f"structure.{spec.mod_id}.{st.identifier}"] = st.label
    lang.update(variant_lang(spec))
    for e in spec.enchantments:
        put(f"src/main/resources/data/{spec.mod_id}/enchantment/{e.identifier}.json", json.dumps(enchantment_json(spec, e), indent=2) + "\n")
        lang[f"enchantment.{spec.mod_id}.{e.identifier}"] = e.label
    if spec.enchantments:
        table = [f"{spec.mod_id}:{e.identifier}" for e in spec.enchantments if not e.treasure]
        treasure = [f"{spec.mod_id}:{e.identifier}" for e in spec.enchantments if e.treasure]
        if table: put("src/main/resources/data/minecraft/tags/enchantment/in_enchanting_table.json", json.dumps({"replace": False, "values": table}, indent=2) + "\n")
        if treasure: put("src/main/resources/data/minecraft/tags/enchantment/treasure.json", json.dumps({"replace": False, "values": treasure}, indent=2) + "\n")
    merged_tags = block_tags(spec)
    for tag, members in variant_tag_members(spec).items():
        merged_tags.setdefault(tag, []).extend(members)
    for tag, members in merged_tags.items():
        put(f"src/main/resources/data/minecraft/tags/block/{tag}.json", json.dumps({"replace": False, "values": members}, indent=2) + "\n")
    for recipe in list(spec.recipes) + gear_recipes(spec) + variant_recipes(spec):
        put(f"src/main/resources/data/{spec.mod_id}/recipe/{recipe.id}.json", json.dumps(recipe_json(spec, recipe), indent=2) + "\n")
        put(f"src/main/resources/data/{spec.mod_id}/advancement/recipes/{recipe.id}.json", json.dumps(recipe_advancement_json(spec, recipe), indent=2) + "\n")
    if spec.tab:
        lang[f"itemGroup.{spec.mod_id}.{tab_id(spec)}"] = spec.tab
    if spec.sounds:
        put(f"{res}/sounds.json", json.dumps(sounds_json(spec), indent=2) + "\n")
        for sd in spec.sounds:
            lang[f"subtitles.{spec.mod_id}.{sd.identifier}"] = sd.label
    if spec.mobs:
        put(f"{java_dir}/client/ModClient.java", client_init_java(spec))
        for m in spec.mobs:
            put(f"{java_dir}/entity/{class_name(m)}Entity.java", entity_java(spec, m))
            put(f"{java_dir}/client/{class_name(m)}Renderer.java", renderer_java(spec, m))
            put(f"{res}/geo/entity/{m.identifier}.geo.json", json.dumps(placeholder_geo(m), indent=2) + "\n")
            put(f"{res}/animations/entity/{m.identifier}.animation.json", json.dumps(placeholder_animation(m), indent=2) + "\n")
            put(f"{res}/textures/entity/{m.identifier}.png", placeholder_png(spec.mod_id + "/entity/" + m.identifier, *placeholder_texture_size(m)))
            put(f"src/main/resources/data/{spec.mod_id}/loot_table/entities/{m.identifier}.json", json.dumps(entity_loot(spec, m), indent=2) + "\n")
            # vanilla egg model: two tinted layers coloured from the SpawnEggItem constructor
            put(f"{res}/models/item/{m.identifier}_spawn_egg.json", json.dumps({"parent": "minecraft:item/template_spawn_egg"}, indent=2) + "\n")
            lang[f"entity.{spec.mod_id}.{m.identifier}"] = m.label
            lang[f"item.{spec.mod_id}.{m.identifier}_spawn_egg"] = f"{m.label} Spawn Egg"
    put(f"{java_dir}/gametest/ModGameTests.java", gametests_java(spec))
    for m in armor3d_materials(spec):
        put(f"{java_dir}/gear/{a3cls(m.identifier)}ArmorItem.java", armor_item_java(spec, m))
        put(f"{java_dir}/client/{a3cls(m.identifier)}ArmorRenderer.java", armor_renderer_java(spec, m))
    for rel, data in armor3d_assets(spec).items():
        put("src/main/resources/" + rel, data)
    put(f"{res}/lang/en_us.json", json.dumps(lang, indent=2, sort_keys=True) + "\n")
    manifest = {"generator": "mod-orchestra 0.1.0", "generator_version": GENERATOR_VERSION, "status": "GENERATED_UNVERIFIED", "profile": p["id"], "files": written.copy(), "build_verified": False, "runtime_verified": False}
    put(".mod-orchestra/generation-manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return {"path": str(directory), "files": len(written), "status": "GENERATED_UNVERIFIED", "manifest": str(directory / ".mod-orchestra/generation-manifest.json")}


def feature_texture(spec: Spec, feature) -> bytes:
    """Tinted silhouette for a simple item/block (own masks, stable colour per identifier unless chosen)."""
    shape = feature.shape or ("block" if feature.kind == "block" else "gem")
    base, acc = material_colors(spec.mod_id + "/" + feature.identifier, feature.color or None)
    return tinted_item_png(shape, base, acc)


def needs_geckolib(spec: Spec) -> bool:
    """Every project: 3D items, blocks and the animation contract (Item3DBase, Item3DActions.event) need GeckoLib from day one."""
    return True


def block_tags(spec: Spec) -> dict[str, list[str]]:
    """Vanilla tool tags: mineable/<tool> decides which tool is effective, needs_<level>_tool which tier drops items."""
    tags: dict[str, list[str]] = {}
    for f in spec.features:
        if f.kind != "block":
            continue
        tool = f.tool or "pickaxe"
        if tool == "none":
            continue
        tags.setdefault(f"mineable/{tool}", []).append(f"{spec.mod_id}:{f.identifier}")
        level = f.mining_level or "wood"
        if level in ("stone", "iron", "diamond"):
            tags.setdefault(f"needs_{level}_tool", []).append(f"{spec.mod_id}:{f.identifier}")
        elif level == "netherite":
            tags.setdefault("needs_diamond_tool", []).append(f"{spec.mod_id}:{f.identifier}")  # vanilla has no netherite tier tag
    return tags


def tab_id(spec: Spec) -> str:
    return f"{spec.mod_id}_tab"


def recipe_json(spec: Spec, r: Recipe) -> dict:
    """Vanilla 1.21.1 recipe JSON (result as an item stack object with `id`)."""
    ids = spec.local_ids()
    result = {"id": resolve_result(ids, spec.mod_id, r.result), "count": r.count}
    if r.kind == "shaped":
        out = {"type": "minecraft:crafting_shaped", "category": "misc", "pattern": list(r.pattern),
               "key": {sym: resolve_ingredient(ids, spec.mod_id, ing) for sym, ing in r.key.items()}, "result": result}
    elif r.kind == "shapeless":
        out = {"type": "minecraft:crafting_shapeless", "category": "misc",
               "ingredients": [resolve_ingredient(ids, spec.mod_id, ing) for ing in r.ingredients], "result": result}
    else:
        out = {"type": f"minecraft:{r.kind}", "category": "misc", "ingredient": resolve_ingredient(ids, spec.mod_id, r.ingredients[0]),
               "result": {"id": result["id"]}, "experience": r.experience, "cookingtime": r.cooking_time}
    if r.group:
        out["group"] = r.group
    return out


def _recipe_inputs(spec: Spec, r: Recipe) -> list[str]:
    ids = spec.local_ids()
    raw = list(r.key.values()) if r.kind == "shaped" else list(r.ingredients)
    out = []
    for ing in raw:
        obj = resolve_ingredient(ids, spec.mod_id, ing)
        if "item" in obj and obj["item"] not in out:
            out.append(obj["item"])
    return out


def recipe_advancement_json(spec: Spec, r: Recipe) -> dict:
    """Unlock advancement so the recipe shows in the recipe book once the player has any input item."""
    inputs = _recipe_inputs(spec, r)
    rid = f"{spec.mod_id}:{r.id}"
    criteria = {"has_the_recipe": {"trigger": "minecraft:recipe_unlocked", "conditions": {"recipe": rid}}}
    requirement = ["has_the_recipe"]
    if inputs:
        criteria["has_input"] = {"trigger": "minecraft:inventory_changed", "conditions": {"items": [{"items": inputs}]}}
        requirement.append("has_input")
    return {"parent": "minecraft:recipes/root", "criteria": criteria, "requirements": [requirement], "rewards": {"recipes": [rid]}}


def loot_table_json(spec: Spec, block_key: str, drop: Drop | None) -> dict:
    """Drop-self by default; with a Drop rule, the vanilla ore shape: silk touch -> block, else item with
    optional count range, Fortune (ore_drops) and explosion decay."""
    self_id = f"{spec.mod_id}:{block_key}"
    if drop is None:
        return {"type": "minecraft:block", "pools": [{"rolls": 1, "entries": [{"type": "minecraft:item", "name": self_id}],
                                                      "conditions": [{"condition": "minecraft:survives_explosion"}]}]}
    item_id = resolve_result(spec.local_ids(), spec.mod_id, drop.item)
    functions = []
    if (drop.count_min, drop.count_max) != (1, 1):
        functions.append({"function": "minecraft:set_count", "count": {"type": "minecraft:uniform", "min": drop.count_min, "max": drop.count_max}})
    if drop.fortune:
        functions.append({"function": "minecraft:apply_bonus", "enchantment": "minecraft:fortune", "formula": "minecraft:ore_drops"})
    functions.append({"function": "minecraft:explosion_decay"})
    item_entry = {"type": "minecraft:item", "name": item_id, "functions": functions}
    if not drop.silk_touch:
        return {"type": "minecraft:block", "pools": [{"rolls": 1, "entries": [item_entry]}]}
    silk_entry = {"type": "minecraft:item", "name": self_id, "conditions": [{"condition": "minecraft:match_tool", "predicate": {
        "predicates": {"minecraft:enchantments": [{"enchantments": "minecraft:silk_touch", "levels": {"min": 1}}]}}}]}
    return {"type": "minecraft:block", "pools": [{"rolls": 1, "entries": [{"type": "minecraft:alternatives", "children": [silk_entry, item_entry]}]}]}


def verified_wrapper_file(relative: str, expected_sha256: str) -> bytes:
    """Read an embedded wrapper file and refuse it if its bytes drifted from PROVENANCE.md."""
    source = WRAPPER_DIR / relative
    if not source.is_file():
        raise StateError(f"Embedded Gradle wrapper file missing from install: {relative}")
    data = source.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha256:
        raise StateError(f"Embedded Gradle wrapper {relative} hash {actual[:12]} != recorded {expected_sha256[:12]}; refusing to ship it")
    return data


def workspace_generation_info(path: Path) -> dict:
    """Which generator wrote this workspace and whether it ships the wrapper (H3)."""
    manifest_file = path / ".mod-orchestra/generation-manifest.json"
    if not manifest_file.is_file():
        return {"generator_version": None, "has_wrapper": False, "current": GENERATOR_VERSION}
    files = json.loads(manifest_file.read_text(encoding="utf8")).get("files", {})
    version = json.loads(manifest_file.read_text(encoding="utf8")).get("generator_version", 1)
    return {"generator_version": version, "has_wrapper": all(k in files for k in WRAPPER_FILES),
            "current": GENERATOR_VERSION, "outdated": version < GENERATOR_VERSION}


RUNTIME_DIRS = ("run/", "build/", ".gradle/", ".mod-orchestra/", "bin/", "out/")


def is_runtime_path(relative: str) -> bool:
    """Directories the game, Gradle or the controller write to at runtime: never part of the source manifest."""
    rel = relative.replace("\\", "/").lstrip("./")
    return any(rel.startswith(d) for d in RUNTIME_DIRS)


def source_operations(before: dict[str, str], files: dict[str, str], *,
                      removed: tuple[str, ...] | list[str] = ()) -> dict[str, list[str]]:
    """Classify a reviewed delta against the previously accepted hashes, independent of provider."""
    if (not isinstance(removed, (list, tuple)) or any(not isinstance(p, str) for p in removed)
            or len(set(removed)) != len(removed)
            or any(p not in before or p in files or is_runtime_path(p) for p in removed)):
        raise StateError("A removal must identify a tracked source file once, without a replacement.")
    return {"created": sorted(files.keys() - before.keys()),
            "modified": sorted(p for p in files.keys() & before.keys() if before[p] != files[p]),
            "removed": sorted(removed)}


def current_hashes(manifest: dict) -> dict[str, str]:
    """Generation hashes overlaid with every accepted revision, in order; runtime paths are ignored even if an
    older revision recorded them (host run 5: a worker reported run/eula.txt as changed)."""
    files = dict(manifest["files"])
    for rev in manifest.get("revisions", []):
        if "removed" in rev:
            for path in source_operations(files, rev["files"], removed=rev["removed"])["removed"]:
                del files[path]
        files.update(rev["files"])
    return {k: v for k, v in files.items() if not is_runtime_path(k)}


def revised_manifest(manifest: dict, *, run_id: str, actor: str, files: dict[str, str],
                     removed: tuple[str, ...] = ()) -> str:
    """Append the accepted file hashes without changing the original generation record."""
    revision = {"run": run_id, "actor": actor, "at": time.time(), "files": files}
    if removed:
        revision["removed"] = source_operations(current_hashes(manifest), files, removed=removed)["removed"]
    updated = {**manifest, "revisions": [*manifest.get("revisions", []), revision]}
    return json.dumps(updated, indent=2) + "\n"


def accept_changes(path: Path, *, run_id: str, actor: str, changed: list[str]) -> dict:
    """Record files a worker reported as changed (or added) as a manifest revision attributed to a run.
    Only reported files are re-hashed: anything else that differs stays CHANGED (unreported = tampered)."""
    manifest_file = path / ".mod-orchestra/generation-manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf8"))
    before = current_hashes(manifest)
    files, skipped = {}, []
    for relative in changed:
        relative = relative.replace("\\", "/").lstrip("./")
        if is_runtime_path(relative):
            skipped.append(relative); continue
        try:
            file_path = safe_inside(path, relative)
        except InputError:
            skipped.append(relative); continue
        if not file_path.is_file():
            skipped.append(relative); continue
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        if before.get(relative) != digest:
            files[relative] = digest
    if files:
        from .model_storage import install_text
        install_text(manifest_file, revised_manifest(manifest, run_id=run_id, actor=actor, files=files))
    return {"accepted": sorted(files), "unchanged_or_missing": skipped,
            "operations": source_operations(before, files)}


def validate_generated(path: Path) -> dict:
    manifest_file = path / ".mod-orchestra/generation-manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf8"))
    problems, issues = [], []
    files = current_hashes(manifest)
    for relative, expected in files.items():
        file_path = safe_inside(path, relative)
        if not file_path.is_file():
            issues.append({"kind": "MISSING", "path": relative})
            problems.append("MISSING: " + relative)
        elif hashlib.sha256(file_path.read_bytes()).hexdigest() != expected:
            issues.append({"kind": "CHANGED", "path": relative})
            problems.append("CHANGED: " + relative)
        if relative.endswith(".json") and file_path.is_file():
            try:
                json.loads(file_path.read_text(encoding="utf8"))
            except (ValueError, UnicodeDecodeError) as exc:
                issues.append({"kind": "INVALID_JSON", "path": relative})
                problems.append("BAD JSON: " + relative + ": " + str(exc))
    return {"status": "PASS" if not problems else "FAIL", "checked": len(files), "revisions": len(manifest.get("revisions", [])),
            "problems": problems, "issues": issues, "note": "Static generation-only check; not a Minecraft build or runtime test"}
