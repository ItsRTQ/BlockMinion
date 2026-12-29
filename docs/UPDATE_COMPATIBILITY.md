# Updating an existing BlockMinion mod

BC-01 and BC-02 define the acceptance contract for the **same world and server** across two versions of a recognized local BlockMinion project. BC-03 now guards the verdict. Real save migration and release verification (SHIP) remain pending. A successful build or server start alone cannot establish compatibility.

## BC-03 · Compatibility decision

Every project summary derives the verdict again through [update_verdict](../src/mod_orchestra/compatibility.py). The controller's internal `update_pair` selects a project, source and target with profile, version, revision digest, JAR digest, dependency digest and schema on each side. It binds the world and server, checkpoint, full backup inventory and player set by digest. The target must match the currently downloadable build. A reversed, missing or stale selection cannot pass.

Only the latest controller `UPDATE_REHEARSAL` report counts. Require an isolated run against that exact selection, verified backup and matching player inventory. Compare the approved normalized target snapshot digest with the digests after reconnection, restart and reopening, with no repeated conversion. Check the restored file inventory, full baseline and player set against the original checkpoint. One missing or failed check blocks the verdict. Never combine partial reports across attempts.

These are trusted internal records. The page, agent handoffs and user evidence commands cannot submit them. The [contract tests](../tests/test_update_contract.py) supply synthetic records only. Full multiplayer migration, reconnection and rollback still need live evidence.

## Checking a local test world

1. In the saved version, build and test the mod. Save one world in that isolated Singleplayer session, quit Minecraft and then start **New update**. BlockMinion prefers the latest eligible client save after the build. An isolated server startup world is a fallback and may have no players.
2. Build the draft. Choose **Check saved world** and review the versions and source before checking restoration. The draft stores a private copy of the test world, original JAR, project pins and available test instance mods, configuration and server properties. It checks file digests after restoring them into a separate directory. The temporary restore is removed afterward. Back up any live server separately.
3. Choose **Prepare test copy** and approve **Test world copy** separately. Open the copied world in Singleplayer, save and quit. For a server copy, review the server action and EULA in **Activity**. This server test stops after startup. Canceling the preparation retires the pending permission.
4. Check **World check results**. An unchanged `level.dat` cannot establish a successful save. After an observed save, another prepared run starts from the latest checked copy. Compare equipment, inventory, XP and abilities in game. A file match alone cannot establish a successful login or working gameplay.

Each isolated client uses a stable test identity. For a restored Singleplayer world, it takes the host identity from the verified copy of `level.dat`. BlockMinion never rewrites the original save. Recheck any backup prepared with an older comparison format.

On a new save, the check compares the host and offline player records with the original checkpoint. A new recipe can be an expected change when the updated mod adds it. The check compares the two JARs and checks any corresponding new recipe advancement. Existing recipes, inventory, XP and prior advancements are still protected. File bytes can change during a normal save even when tracked progress matches. Crafting, using gear or earning XP during the comparison changes those values, so save and quit once before trying the new gameplay.

The local check records `DRAFT_REHEARSAL` separately from `UPDATE_REHEARSAL`. Only controller-created runs are eligible. Limits are 16,384 files and 512 MiB per inventory, with 8 MiB bounds on supported NBT records. The launch copies supported world data only. External packs, scripts and unrecognized files prevent automatic replay. Restored test files never replace the original. Keep the server backup independent of the draft and the downloadable installation kit.

## BC-01 · Identity and migration

The home screen can ask for an idea and a display name. The controller assigns the internal identifiers once and persists them. Reopening, renaming, creating a draft or packaging must reuse them. Keep the playable revision and its data separate from the draft.

| Identity | Required invariant |
|---|---|
| Project | Keep the existing [project ID and mod namespace](../src/mod_orchestra/workflow.py#L15). Validate new identifiers with the [project rules](../src/mod_orchestra/validation.py#L6). Reject collisions. Never regenerate IDs from an edited title. |
| Content | Keep the registry kind and namespaced key, including each individual piece of a material set. Preserve keys for classes, abilities, components and dimensions. Names, translations, stats, map folders and list positions may change independently. Reserve retired keys permanently. |
| Save | Record the original world and server identity, including the player identity mode. Bind isolated copies to that source and capture the backup ID. A seed or folder name alone cannot establish identity. |
| Player | Match the complete set of saved player UUIDs, including offline players. Never join records by display name or login order. |
| Version | Pin the [Fabric 1.21.1 profile](../src/mod_orchestra/config.py#L9), resolved dependency versions and hashes, source revision, release version, JAR hash and persistent schema version on each side. A schema is independent of the generator version, Minecraft DataVersion and project database schema. |

### Automatic conversion rules

1. Start new persistent mod data at schema 1. Record the schema for world data and each independently stored player record. Preflight every record and reference before writing. An unversioned legacy record requires an explicit, tested reader. Never infer an empty profile.
2. Resolve exactly one ordered chain of supported schema steps from source to target. Each step declares its input and output version, key mappings, defaults for **new** fields, allowed changes and validation rules. Reject gaps, ambiguous paths, downgrades, unknown schemas, collisions and missing dependencies.
3. A display rename keeps its key. A true key replacement requires a lossless mapping for every stored reference, including unloaded chunks, containers, offline players and equipped items. For removals retain a legacy representation or provide a verified lossless conversion. Block the update when references cannot be resolved. Never silently discard items or refund guessed values.
4. Preserve opaque extension fields unchanged when the format permits lossless round trips. If their meaning is required for conversion or their encoding cannot be preserved, stop and report the affected record and reason. Keep source and backup untouched.
5. Automatically run the approved chain on a disposable copy. Stage changes, validate the complete result and commit the corresponding schema markers together. Discard incomplete output on interruption and retry from the verified source copy. Loading the target again must produce no additional conversions, rewards or resets.

## BC-02 · Recovery and comparison

1. **Freeze and capture.** With authorization, flush saves, stop the server or close the local world and exclude concurrent writers. Record the source checkpoint, time and recovery location. If the source changes before cutover, take a new checkpoint and repeat verification.
2. **Back up the full installation.** Include all dimensions, regions, entities, player data, advancements, stats, datapacks, mod storage, external persistent stores, server properties, access lists, configs, original mod JAR, loader and dependencies. Capture the corresponding BlockMinion project revision and metadata. The existing [project ZIP](../src/mod_orchestra/backups.py#L1) explicitly excludes run and build output. It cannot recover a server by itself.
3. **Verify and isolate.** Inventory every backup member by relative path, byte size and SHA-256. Verify completeness and hashes after extraction. Stop on missing storage, unsafe paths, links to original data or mismatches. Keep an immutable local backup outside both instances. Rehearse in a separate directory with separate ports and isolated storage, including databases. Never connect a rehearsal to production or use normal saves for tests.
4. **Compare.** Take the baseline at the checkpoint. Compare the target after reconnect and again after a clean restart without intervening gameplay. Account for every UUID, including offline records. Compare world state and inventories outside player storage as well. Report every difference by owner, field, expected value and observed value. Keep identifiers private in user-facing reports.
5. **Rehearse rollback.** Stop the isolated instance and restore the entire checkpoint into a clean isolated destination. Verify the original file inventory before starting it. Reconnect and compare against the original baseline with **no** target changes allowed. Never downgrade a migrated world by swapping only the JAR.
6. **Control replacement.** Show the user the affected world, versions, recovery point and any progress since that point that would be displaced. Require explicit approval for replacement and preserve the current state separately first. Keep normal build and game permissions in force. A failed rehearsal leaves the original unchanged. Retain separate evidence for build, server start, gameplay, appearance, migration and recovery.

### Per-player comparison

Compare slot, item key, count, wear, components, enchantments, nested contents, equipped gear and ender storage. Check vanilla XP total, level and progress within the level separately from mod XP, class, level, unlocks, abilities, persistent effects and progression. Check stored data even if the player is offline. Verify active effects again on reconnect. Record only explicitly approved balance deltas for the exact affected keys. A damage adjustment does not authorize changes to inventory counts, XP or other weapons.

### Executable example

The [synthetic checkpoint](../tests/fixtures/update_snapshots.json) models two players and a shared chest. The [contract tests](../tests/test_update_contract.py) use a test-only schema change from `rank` to `class_level` and an approved sword damage change from 7 to 8. The axe and all saved progress must remain unchanged. The examples exercise repeated conversion, unknown data, corruption and rollback comparison on JSON values. They neither read Minecraft saves nor implement a game migration or restore tool.
