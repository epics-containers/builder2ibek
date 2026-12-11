# Seeding and checking the autosave of a cutover

When ibek IOCs replace a dev-c7 IOC on a Kubernetes beamline, two commands
carry the old IOC's saved values across and confirm they arrived:

- `builder2ibek seed-autosave` copies the old IOC's latest saves, converted as
  [](migrate-autosave.md) does, into each new IOC's autosave folder.
- `builder2ibek check-autosave` compares the saved values with the new IOCs'
  live PVs once they run.

## Cutover order

1. Keep the new IOCs stopped. A running IOC writes its own save over the seed.
2. Stop the old IOC: `ec stop bl05i-ea-ioc-03`. Its last save is then the
   final one, so no setting changed on it is lost.
3. Seed the new IOCs:

   ```bash
   uv run builder2ibek seed-autosave BL05I-EA-IOC-03 bl05i-ea-adam-01 bl05i-ea-eu2k-01
   ```

4. Deploy the new IOCs: `ec deploy -y <new-ioc> <version>` for each.
5. Once they have started, check them:

   ```bash
   uv run builder2ibek check-autosave BL05I-EA-IOC-03 bl05i-ea-adam-01 bl05i-ea-eu2k-01 \
       --services-repo /path/to/i05-services
   ```

The PVs are not served between steps 2 and 4.

## seed-autosave

```bash
uv run builder2ibek seed-autosave <OLD-IOC> <new-ioc> [<new-ioc> ...] [OPTIONS]
```

It finds the old IOC's saves in the folder that matches
`/dls_sw/*/epics/autosave/<OLD-IOC>/<OLD-IOC>_0.sav`, and stops if there is
none. Some IOCs have a stale copy under another domain: of several folders it
takes the one saved most recently and names the others. `--autosave-dir` names
the folder instead. It copies the
current `<OLD-IOC>_N.sav` files to a snapshot, copying again (up to 5 times, 5 s
apart) while a file lacks its closing `<END>` line, because the old IOC may be
writing it. The snapshot is converted to `autosave_positions.sav` and
`autosave_settings.sav`.

Each new IOC gets the whole converted set. On restore autosave applies the PVs
it has and reports the rest as `dbFindRecord ... failed`, until its first save
rewrites the files with its own PVs (see [](migrate-autosave.md)).

The files are copied through the namespace's `*-epics-pvcs` pod, which mounts
the autosave PVC at `/mounts/autosave`:

- `mkdir -p /mounts/autosave/<new-ioc>`, as the folder only appears when the
  IOC first mounts it
- `kubectl cp` of each `.sav` file
- `chmod -R a+rwX` on the folder, as the pod writes as root and autosave in a
  non-root IOC must rewrite the files

| Option | Description |
|---|---|
| `--namespace`, `-n` | Namespace of the new IOCs; defaults to the namespace part of `EC_TARGET` (`<namespace>` or `<namespace>/<app>`), the variable `ec` uses |
| `--autosave-dir` | Folder of the old IOC's `<OLD-IOC>_N.sav` files |
| `--dry-run` | Snapshot and convert, then print what would be copied where; runs no `kubectl` |

It needs `kubectl` access to the beamline cluster and read access to `/dls_sw`.

## check-autosave

```bash
uv run builder2ibek check-autosave <OLD-IOC> <new-ioc> [<new-ioc> ...] \
    --services-repo <path> [--autosave-dir <folder>]
```

The new IOCs' own save files are rewritten by their first save, so they prove
nothing. This command compares the seed's source, the old IOC's
`<OLD-IOC>_N.sav` files, with the live PVs instead. For each new IOC it reads
`services/<new-ioc>/config/ioc.yaml` in the services repo (default: the current
folder) and takes:

- the `P` of its `autosave.Autosave` entity, to print autosave's own verdict,
  `<P>SR_rebootStatusStr`
- the device names its entities start a parameter with (such as
  `BL05I-MO-STEP-01` from `P: 'BL05I-MO-STEP-01:'`), to pick the saved PVs that
  belong to this IOC

It reads those PVs with `caget -g 15`, which needs the usual `EPICS_CA_*`
environment, and compares each with the saved value: equal as text, or as
numbers to about 6 significant figures. Each `caget` is cut off after 30 s,
since one can print its values and then hang through a CA gateway. Arrays are
not compared. The summary line counts the PVs compared, those that differ, those
not connected and the arrays skipped.

A handful of differences can be normal: values a driver or device adjusts after
restore, such as an exposure rounded to the camera's step, or a motor readback
that moved. Dozens mean the restore did not happen.
