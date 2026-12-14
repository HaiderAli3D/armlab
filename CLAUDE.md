# ArmLab

Local, offline desktop app (Windows, Mac) that drives SO-101 robot arms (Feetech STS3215 servos).
Python/FastAPI server + plain JS frontend in a pywebview window (`desktop/`, see docs/DESKTOP.md).
The old web version (same server, in a browser) is kept as a fallback: docs/OLD-WEB-VERSION.md. See README.md for features, docs/DEVELOPING.md for repo layout and settings.

## Commands

Run from this folder:

```
pip install -r requirements.txt
python -m server.app --sim --no-browser --http-port 8130   # simulator, no hardware
python -m pytest server/tests -q                           # simulator only
node --check web/js/<file>.js                              # syntax check for changed JS
python tools/build_installer.py                            # dist/ArmLab-Installer.zip
python tools/build_port_wheel.py                           # web/port/*.whl, after changing armlab_port/
```

Without `--sim` the server opens the real arms. Use `--sim` for development and UI checks
unless the user asks for hardware.

## Architecture

- `PROTOCOL.md` is the contract between server and frontend (units, WebSocket messages, states,
  safety invariants). It is long: search for the section you need. Update it in the same change
  as any behaviour it describes.
- `server/app.py`: FastAPI, `/ws`, board detection, arm pairs. `server/arm.py`: follower control
  loop. `server/leader.py`: read-only leader loop. `server/sim.py`: `SimBus`, same interface as
  `FeetechBus` in `server/feetech.py`; keep the two in step.
- `server/program_bus.py`, `server/virtual_port.py`, `armlab_port/`: other people's Python programs drive a
  virtual follower as if it were a real arm (PROTOCOL.md "Programs", docs/PYTHON.md).
- `web/`: no build step. All libraries are in `web/vendor/`; never add a CDN link, the app must
  work offline.

## Safety rules (full list: PROTOCOL.md "Safety invariants" and "Leader invariants")

- Only an arm's controller thread touches its bus. Other code goes through `run_exclusive`;
  from asyncio, call blocking arm methods with `asyncio.to_thread`.
- Torque_Enable is only ever written 0, 1 or 2, never 128.
- Every goal is clamped to the soft range. Stale positions are never used as goals.
- The only exception to these three: a program's own packets inside `ProgramBus.wire_packet`, which only a virtual
  follower has. Never give a real bus such a way in.
- A gripped gripper (PROTOCOL.md "Grip") is the one goal below the soft range (its calibrated closed end, at a
  20 % torque limit) and the one motor that stays powered while the arm is relaxed.
- The leader never gets torque or goals (`LeaderBusGuard` enforces this; do not bypass it).
- Shutdown freezes the arm and keeps holding; it never relaxes, because the arm would drop.

## Git workflow

- Make every significant change (features, behaviour, UI, refactors, non-trivial fixes) on a new
  branch in a new worktree beside this folder, never directly on `main`:
  `git worktree add ../armlab-<topic> -b <type>/<topic> main`
  Small edits such as typos or doc tweaks can be made in place.
- Commit and test on the branch, then stop and report. Merge into `main` only when the user says so.
- Push `main` / deploy only when the user says so. Approval to merge is not approval to deploy;
  "Deploy" covers both the merge and the push for the work being discussed.
- After a merge, clean up that branch's worktree: stop any server running from it, check
  `git status --ignored` there for work worth keeping (uncommitted changes, `tricks/user/`,
  `calibration/`), then run `git worktree remove ../armlab-<topic>` and `git branch -d <branch>`.
  Never remove an unmerged worktree or branch without asking.

## Gotchas

- The running app rewrites `config.json` (`known_boards`, `board_pairs`, `idle_after_s`), so it
  often shows as modified. Never commit those local entries; stage only intended settings.
- A push to `main` runs the tests and replaces the old web version's public release (tag `latest`; its
  installed copies depend on that tag and the brackets in the title). They then offer it as an
  update, so treat a push to `main` as a release. The desktop app is the default download and is
  published separately: `gh workflow run desktop.yml --ref main -f publish=true`.
- The `post-commit` hook rebuilds the installer (enable once: `git config core.hooksPath .githooks`).
  Apart from `config.json`, the zip is built from the working folder, so untracked files ship too.
  Exclude dev-only files with `SKIP_FILES` / `SKIP_DIRS` in `tools/build_installer.py`; add new
  installer scripts to `INSTALLER_FILES`.
- A new runtime package goes in both `requirements.txt` and `requirements-runtime.txt` (the
  installer uses only the second).
