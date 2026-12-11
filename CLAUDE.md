# builder2ibek

Converts DLS XMLbuilder EPICS IOC definitions to ibek YAML.

## Hard Rules

- Always use `uv run` — no system-wide installation.
- ibek parameter names must match XML attribute names exactly (round-trip requirement).
- `STREAM_PROTOCOL_PATH` is handled globally — do NOT add it to entity model `pre_init`.
- Install files are `*.install.yml` (not `.yaml`).
- Converters are auto-discovered from `src/builder2ibek/converters/*.py` — no registration needed.
- Find dependency init calls (e.g. `drvAsynIPPortConfigure`) in real boot scripts, not example ones.
- **Never start an IOC from a real instance config as a test, locally or in CI, without telling the user first.** Starting one because the user asked is fine. Real configs hold the addresses of live devices, and many IOCs write settings to their devices as they start. To validate one, run `/epics/ioc/start.sh --test` in the image: it generates the startup script and database, then stops without launching the IOC. Before using it, check that the image's `ioc/start.sh` handles `--test` (ioc-template 4.7.0 or later) and that the config has no `start.sh` of its own: an older script ignores the flag and starts the IOC, and a config's `start.sh` takes over. A test config that does start an IOC, such as `tests/config/ioc.yaml`, must use loopback for every device address: check its generated `st.cmd`.
- **Devcontainers here are podman containers that always run as root inside.** Don't design for, guard against, test or raise findings about a non-root user in a devcontainer.
- **A CI job runs outside the sandbox.** Don't push a branch or job to run something you couldn't run here, and don't create scratch CI jobs without telling the user first.
- **GitLab (gitlab.diamond.ac.uk) changes go through the user.** Agents never push or open MRs there; their glab token is read-only. Write a script in `_claude/` for the user to run in the devcontainer, where their pushes work over ssh-agent. It checks the branch is at the expected full sha, then pushes with `.claude/skills/shared/push-with-mr.sh`, which opens the MR in the same push using GitLab push options (`-o merge_request.create`, target, title, description, remove_source_branch). Push options can't contain newlines, so the MR description is one line and the commit message carries the detail; and GitLab only acts on them when the push moves the branch. For a full formatted description, or an MR on a branch already pushed, the user runs `glab` on the host, where they have an `api` token.
- **Do PRs and releases in a background subagent**: pushing, opening the PR, watching CI, merging, tagging and waiting for images. That keeps the main thread free to talk to the user. If a permission check stops a subagent merging, it reports that and the user decides; the main thread doesn't watch CI.
- **Do searches the user asks for in a background subagent**, so the conversation can continue and the main context stays clean. That covers usage counts, sweeps of `/dls_sw`, and code or web searches. The subagent returns the conclusion and its limits, not the raw output.
- **No duplicate modules** across `ibek-support/` and `ibek-support-dls/` — each module lives in exactly one. Always check both before creating a new folder. Sole exception: a forked module (e.g. `ether_ip` / `ether_ip_dls`) may appear in both when the two `*.ibek.support.yaml` are byte-identical and only `install.yml` differs — an IOC builds exactly one of them.
- **Never compile a beamline module into a generic IOC.** Beamline modules (`BL04I`, `BL11I`, `BL19I`, `BL21I`, `I19Server` and the like) are moving out of `ibek-support-dls` into `ibek-runtime-support`, so an IOC instance pulls in their entities with `ibek pattern add`. Adding one to a generic IOC's Dockerfile (e.g. ioc-dlslinuxvac) makes that IOC beamline-specific, which defeats the point of a generic IOC. An IOC that needs one waits for its runtime pattern.
- **Before releasing a generic IOC, update its submodules.** In the IOC's main clone, run `git pull` and
  `git submodule update`, then check that each submodule's pin is at the head of its `origin/main`. Bump any
  pin that lags in the release MR. Doing it there means the release builds and tests the newest ibek-support
  and ibek-support-dls, and leaves the clone with no stale submodule checkouts.
- **Ask the user before creating any new module folder** in `ibek-support-dls/` or `ibek-support/`; subagents report back instead. See [new-module-folder.md](.claude/skills/shared/new-module-folder.md).

## Services Repo

- If an existing IOC folder in a services repo has `dev-c7:` in its `values.yaml`, it is a legacy IOC. Delete the entire folder and recreate it from `.ioc_template` as usual.

## Foot-Guns

- Database macros come from the compiled `.db` file, never `.subst` files.
- `name` → `type: id` only when cross-referenced by another entity. Leaf entities must drop `name`. Beware untyped `object` params (e.g. `GAUGE`) that accept multiple entity types — check all callers. If you see `"Value error, object XXX not found in [...]"` during validation, you dropped an `id` that is still referenced.
- `auto_*` entities (`module.auto_xxxx`) → `xxxx.template` in `db/`. No `pre_init`/`post_init`.
- `entity.add_entity()` must receive plain `dict`, never `Entity(...)` (resets the extras list).

## Key Paths

| Path | Purpose |
|---|---|
| `/dls_sw/prod/R3.14.12.7/` | Default: released items, most-used EPICS version |
| `/dls_sw/prod/R7.0.7/` | RTEMS / latest EPICS |
| `/dls_sw/work/R3.14.12.7/` | Unreleased work (standard EPICS) |
| `ibek-support-dls/<module>/` | DLS entity models + install.yml |
| `ibek-support/<module>/` | Community entity models |
| `ibek-runtime-streamdevice/` | Runtime pattern library at the release the tests use; conversions clone the latest release (`src/builder2ibek/patterns.py`) |
| `ibek-runtime-support/` | Runtime pattern library of the beamline modules (`BL\d\d[A-Z]`), pinned and cloned the same way |
| `src/builder2ibek/converters/` | XML converters (one per module that needs one) |
| `tools/pvi-from-edm/` | Separate tool: PVI from EDM screens, see its README |

Find IOC XMLs using a module:
```bash
grep -i <module> $(find /dls_sw/work/R3.14.12.7/support/*BUILDER/etc/makeIocs -maxdepth 5 -name "*.xml")
```

## CLI Commands

```bash
# Convert a single IOC XML to ibek YAML:
uv run builder2ibek xml2yaml <path/to/IOC.xml> --yaml <output/ioc.yaml>
#   --blgui  emit BLGui.status/device; only when the generic IOC binary has BLGui
#   --image  generic IOC image to plan against (sets a placeholder values.yaml)
#   it reports each module as pattern, build-time or unresolved
# Inside a services repo instance it also runs `ibek pattern add` for each
# ibek-runtime-streamdevice or ibek-runtime-support pattern the IOC uses (latest
# releases) with a --model per model the IOC uses (all files when an entity's
# module has no support YAML in ibek-support*), and gives a pattern-only IOC the
# latest ioc-streamdevice-runtime image; elsewhere it only lists them. An entity
# added by hand of an unvendored model needs `ibek pattern add` again, with the
# lock's selection plus its --model. A beamline module's entity its
# ibek-runtime-support pattern does not take is dropped, with a warning and an
# ioc.yaml comment for manual review; with no index of ibek-runtime-support such
# an IOC fails to convert. Beamline patterns are always added, per instance.
# BUILDER2IBEK_PATTERN_TAG (streamdevice),
# BUILDER2IBEK_SUPPORT_PATTERN_TAG (support) and BUILDER2IBEK_RUNTIME_TAG (image)
# fix the tags.

# Convert every BUILDER XML IOC of a beamline into services folders (dry run;
# --apply writes, runs xml2yaml and validates with generate2, never starts an
# IOC). New and dev-c7 folders are made from .ioc_template with a generic IOC
# image matched to the IOC's entity types; ibek folders are left to reconvert.
# An IOC with no image, an unresolved module or a non-Linux target is
# "blocked": reported, no folder written, a dev-c7 folder kept. --apply writes
# nothing when a pattern library, GitHub or GitLab lookup failed.
# GITHUB_TOKEN avoids the release API rate limit; GITLAB_TOKEN reads generic
# IOCs in a private GitLab project.
uv run builder2ibek beamline2yaml <BL08J> --services-repo <path/to/services-repo>

# Add a beamline's live Linux IOCs as dev-c7 legacy IOCs (dry run; --apply writes).
# Services-repo files only: never deploy one while its IOC runs on its server.
uv run builder2ibek dev-c7 <BL08J> --services-repo <path/to/services-repo>

# Write synoptic/hardware-status/hardware-status.bob, the Phoebus hardware status
# screen, from the services/ IOCs and synoptic/hardware-status/hardware-status.yaml
# (see docs/how-to/hardware-status.md).
uv run builder2ibek hardware-status <path/to/services-repo>

# Seed new ibek IOCs' autosave from the dev-c7 IOC they replace, then check the
# restore against live PVs (caget, read only). Cutover: keep the new IOCs
# stopped, ec stop <old>, seed, ec deploy the new ones, check
# (see docs/how-to/seed-autosave.md). --namespace defaults from EC_TARGET.
uv run builder2ibek seed-autosave <OLD-IOC> <new-ioc>... [--dry-run]
uv run builder2ibek check-autosave <OLD-IOC> <new-ioc>... --services-repo <path>

# Testing:
uv run pytest
env -u EPICS_ROOT uv run pytest      # as CI runs it -- local /epics hides failures
./tests/samples/make_samples.sh      # regenerate sample outputs (after any pin bump)
./update-schema                      # rebuild global ioc schema
python3 tests/vendor_support_dls.py --check   # is the vendored dls copy current?

# Keep the ibek-support submodules level with another superproject that shares
# them (e.g. ioc-dlslinuxvac). Local only -- no remote, no credentials:
./sync-support ../ioc-dlslinuxvac            # report drift (exit 1 if any)
./sync-support ../ioc-dlslinuxvac --sync     # fast-forward whichever side is behind
```

`sync-support` never pushes and never bumps a gitlink -- it reports pin lag and
leaves the bump to you, because bumping this repo's pin drags in the vendoring
chain above. It only fast-forwards; real divergence is reported to merge by hand.

See [.claude/skills/shared/testing-and-ci.md](.claude/skills/shared/testing-and-ci.md)
for the vendored ibek-support-dls copy, the pin guards, and what to run after
bumping a submodule.

## Slash Commands

- `/support-inspect <module>` — analyze a support module's builder.py
- `/support-create <module> [path]` — create or update support YAML and install.yml
- `/support-fix` — fix support YAML errors from ibek generate2 output
- `/ioc-inspect <ioc-name>` — inspect an IOC's XML and support modules
- `/ioc-convert <xml> [services-repo]` — full conversion workflow with parallel subagents
- `/ioc-convert-raw <built-ioc-dir> [services-repo]` — convert a raw (non-XMLbuilder) built IOC by reverse-engineering its st.cmd + compiled db
- `/ioc-check <xml> [services-repo]` — validate a converted IOC's runtime assets
- `/beamline-convert <beamline> [services-repo]` — convert all builder XML IOCs for a beamline
- `/beamline-reconvert <beamline> [services-repo]` — re-run xml2yaml on all IOCs and validate schema
- `/beamline-check <beamline> [services-repo]` — run ioc-check on all IOCs in a beamline
- `/beamline-legacy <beamline> [services-repo]` — phase 1 of a beamline migration: add every
  live Linux IOC as a dev-c7 legacy IOC; phase 2 is `/ioc-convert` per IOC, which replaces it
- `/compose2helm <compose-repo>[/services/<name>] [helm-services-repo]` — port IOC
  instances from a docker-compose services repo to a helm `ioc-instance` services
  repo, bumping generic IOC images to their latest releases
- `/ibek-concepts` — ibek entity model patterns (type: id/object, databases.args, Jinja2, auto_* entities, port references)
- `/vdct-conversion` — VDCT `.vdb` → msi `.template` conversion and `auto_*` derivation
- `/streamdevice-sweep` — **(work in progress)** sweep `/dls_sw/prod` for
  candidate runtime patterns: eligibility gates, skip report, and the docs +
  `ibek.manifest.yaml` of an *existing* `ibek-runtime-streamdevice` folder. It
  does not create pattern folders (pending `ibek#361`). Its measured figures go
  stale as `/dls_sw` and the library move — read the skill's Status section first
- See [docs/tutorials/create-support-yaml.md](docs/tutorials/create-support-yaml.md)
  and [docs/tutorials/create-support-yaml-advanced.md](docs/tutorials/create-support-yaml-advanced.md)
  for full support YAML guides.
- See [docs/reference/dlsplc-migration.md](docs/reference/dlsplc-migration.md)
  for vacuumValve/interlock/temperature migration details.
