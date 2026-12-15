# ArmLab internal contract (backend <-> frontend, module boundaries)

This is the single source of truth all ArmLab modules code against. If you need to change it, change it here too.

## Units & conventions
- Joint order everywhere: `[shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper]`, servo IDs 1..6. Index `i` = id-1.
- `raw`: servo Present_Position ticks (0..4095, homed frame, i.e. already includes Homing_Offset).
- Joints 0..4 user unit = **degrees** = `(raw - mid) * 360/4096`, `mid = (min+max)/2`, where min/max are the servo's Min/Max_Position_Limit registers (calibrated range). Wrist roll is full-turn: min=0, max=4095.
- The arm model (3D twin, Maths tab, `ik_target`) is zeroed at the calibrated middle pose (raw 2047), not at `mid`: model angle = user degrees + `(mid - 2047) * 360/4096`. User units themselves are unchanged.
- Gripper (index 5) user unit = **% open** = `(raw - min)/(max - min) * 100` (0 = closed = min, 100 = open = max). `[verify on hardware which end is open; config joints[5].dir=-1 would invert]`.
- `dir` in config.json is ONLY for the 3D twin (URDF sign). Backend never applies it.
- **Soft range**: `[min + m*(max-min), max - m*(max-min)]`, `m = soft_margin_frac` (0.03). All goals are clamped to the soft range in raw ticks before being sent. Wrist roll (full_turn): clamp to [min+m*span, max-m*span] too (avoids wrap). A gripped gripper's soft range reaches down to `min` (see "Grip").
- Speeds: joints in deg/s, gripper in %/s. Global `speed_pct` (10..100) scales max_joint_speed_dps / max_gripper_speed_pps and trick playback rate (not teleop, and not a recorded movement: see "Recorded movements").

## Python module API (server/)
- `feetech.py`
  - `class FeetechBus(port: str, baud=1_000_000, timeout=0.02)`: `open()`, `close()`, `ping(id)->bool`, `read(id, addr, size)->int|None` (raw unsigned, little-endian), `write(id, addr, value, size)`, `sync_read(ids, addr, size)->dict[id,int]` (missing ids omitted), `sync_write(addr, size, {id: value})`. Thread-UNSAFE: only the controller thread uses it.
  - `encode_sm(v, bit)->int`, `decode_sm(raw, bit)->int` (sign-magnitude).
  - Constants `REG = {name: (addr, size)}` per the plan's register table, plus `SIGN_BITS = {"Homing_Offset": 11, "Goal_Position": 15, "Present_Position": 15, "Goal_Speed": 15, "Present_Velocity": 15, "Present_Load": 10, "Present_Current": 15}`.
  - Must raise `ValueError` on any attempt to write Torque_Enable with a value other than 0, 1, 2.
- `sim.py`: `class SimBus` with **the same interface as FeetechBus** (open/close/ping/read/write/sync_read/sync_write), simulating 6 STS3215 servos: EEPROM limits/offsets seeded with the real arm's values (below), torque, goal tracking at Goal_Speed (steps/s, 0 = fast ~3000 steps/s), clamping goal to Min/Max limits like firmware, temperature ~30C, voltage 122, load from motion plus, on joints 2-4 with torque on, what it takes to hold the arm up (`GRAVITY`, fitted to the URDF masses), and the matching current; the sum stays at or below 45 %, under `load_warn_pct`. When torque is 0 the sim position stays put (tests can call `sim.push(id, raw)` to simulate hand movement).
  - Like the real motors, it stores Acceleration, Goal_Position and Goal_Speed at once but acts on them only at its next control tick (the first `step` 1 ms or more after the last one), and only on those of the last packet (see "Speed"). `in_use(id)` -> `{"accel", "goal", "speed"}` is what the motor acts on; the registers only show what was stored. Maximum_Acceleration (85) starts at the factory 50 and caps Acceleration. `speed_override[id]` (steps/s) makes one motor slower. A block write appears in `write_log` register by register.
  - Seed (id: pos, min, max, homing_offset_raw): 1:(1963,569,3253,3853) 2:(843,1374,3118,2763) 3:(3066,874,3051,1302) 4:(2894,1745,3211,1528) 5:(1119,0,4095,194) 6:(1578,1532,3022,4094)
- `arm.py`: `class Arm(bus, config: dict)`
  - `start()` (spawns the loop thread at loop_hz), `stop()`.
  - `snapshot() -> dict` (the `state` frame below, thread-safe copy).
  - Leader additions (`teleop_start`, `teleop_stop`, `switch_bus`, `play(..., interp)`): see "Leader arm" below.
  - Command methods (thread-safe, called from asyncio via a queue or lock): `jog(vel: list[float])` (6 values in -1..1, fraction of max speed; the jog stays active until another jog or the jog watchdog times out), `set_target(pose: list[float|None], dps=None, guard=None)` (6 values in user units, None = keep; `dps` caps the joints' speed for that goal; `guard`, also on `arm`, `ensure_armed`, `play`, `play_recording`: called on the controller thread right before the command, it raises or returns False to refuse it, see "Scripts"), `freeze()`, `relax()`, `arm(confirm: bool = True)` -> returns `{"needs_confirm": false, "moves": [{"joint": i, "from": deg, "to": deg}]}` (`confirm` is accepted for compatibility and ignored: arming never asks; `moves` lists joints that will be eased back into range), `ensure_armed()` (arms a RELAXED/TEACH arm, no-op when holding), `set_grip(on)` (see "Grip"), `set_speed(pct)`, `heartbeat()`, `play(keyframes, name)` / `stop_play()` (via tricks.Player), `run_exclusive(fn)` (runs `fn(bus)` inside the loop thread between cycles, for calibration; returns result).
  - States: `"RELAXED" | "HOLDING" | "MOVING" | "PLAYING" | "TELEOP" | "TEACH" | "CALIBRATING" | "FAULT" | "DISCONNECTED" | "ABSENT"` (ABSENT: no follower board plugged in, see "Board detection & hot-plug"). Torque is on in HOLDING, MOVING, PLAYING and TELEOP (`torque_on`). Exception: a gripped gripper stays on in every state (see "Grip").
- `tricks.py`: `load_tricks(dir) -> list[dict]`, `save_trick(dir, trick)`, `class Player(keyframes, start_pose, speed_pct, grip_floor, max_dps=None, max_grip_pps=None, interp="cosine")` (keyframes -> time-parametrised target generator with cosine easing (or linear, see "Leader arm"), lead-in from current pose at <=90 deg/s (min 0.3 s), speed scaling, gripper floor; with max_dps/max_grip_pps every segment is stretched so the eased peak speed never exceeds max speed x speed_pct).
- `calibration.py`: `read_calibration(bus) -> list[dict]`, `backup(bus, dir) -> path`, `export_lerobot(cal, path)`, wizard steps `begin(bus, dir)`, `set_middle(bus)`, `sweep_sample(bus, acc)`, `commit(bus, acc, old=None, warnings=None)` (never raises on unswept joints: they keep `old` limits; per-servo failures are appended to `warnings`), `revert(bus, backup_path)`. All EEPROM writes: torque 0 first, Lock(55)=0, write, Lock=1.
- `app.py`: FastAPI. `GET /` -> web/index.html, static `/` -> web/, `GET /api/config` -> config.json content + tricks list, `WS /ws`. CLI: `python -m server.app [--sim] [--port COM15] [--leader COM16] [--no-leader] [--http-port 8000] [--no-browser]`. Run from the `armlab/` dir. `--port` = follower port, `--leader` = leader port (both pin that role to that port name), `--no-leader` = run without a leader; `--sim` simulates both arms (`--sim-arms` picks which sim boards start plugged in). Without `--sim` the app never falls back to the simulator: missing boards are ABSENT until plugged in.
- `leader.py`, `ports.py`: see "Leader arm" below.

## WebSocket protocol (`/ws`, JSON text frames)
### Server -> client
- `{"type":"hello","config":{...config.json...},"tricks":[trick...],"calibration":[cal...],"sim":bool,"port":"COM15"}` on connect (plus the leader fields in "Leader arm"; `calibration` and `port` stay the FOLLOWER's). `servo` = the settings ArmLab writes to the follower's servos: `{"eeprom": {...}, "gripper": {...}, "accel": 120, "rearm_accel": 10, "grip_effort_pct": 20, "assist": {"on": true, "max_deg": 7.03, "rate_dps": 13.2}}` (register names as keys, raw register values; `assist`: the stall assist, see "Speed"). The server also re-sends `hello` to every client after `swap_arms` and after a leader appears/disappears.
- `{"type":"state", ...}` at broadcast_hz:
```json
{"type":"state","t":12.34,"state":"HOLDING","torque":true,"speed_pct":100,
 "port":"COM15","sim":false,
 "joints":[{"id":1,"raw":1963,"pos":4.6,"target":4.6,"goal_raw":1963,
            "min":569,"max":3253,"soft_min":649,"soft_max":3172,"offset":-1805,
            "temp":28,"load":0.0,"volt":12.2,"current_ma":0,"vel":0.0,"moving":false,
            "out_of_range":false,"locked":false,"assist":0.0,"warn":null}],
 "playing":null, "alerts":[], "rearm_preview":null, "grip":{"on":false,"effort_pct":20},
 "teleop":null, "leader":{...see "Leader arm"...}}
```
  - `pos`/`target` in user units; `target` and `goal_raw` are the commanded goal, before the stall assist; `assist` = that joint's stall-assist push in degrees (signed, added only to the Goal_Position written; 0 for the gripper and while limp, see "Speed"); `load` in % (signed; the servo's PWM duty, not a torque); `current_ma` signed motor current; `vel` in deg/s (gripper: %/s), same sign as `pos`, null while the servo is silent; `warn` one of null|"load"|"range"|"comm" ("comm": the servo stopped answering; its `raw`/`pos` are null; a servo silent ~0.3 s faults the arm); `playing` = `{"name":..., "progress":0..1}` or null; `alerts` = list of short strings for the most recent safety stops (load, only when `load_autofreeze` is on). `temp` is informational only: there is no over-temperature handling (the servo firmware has its own ~70 C cutoff). `rearm_preview` is always null now (kept for compatibility). Extra fields: `damping`, `rearming` (a joint is being eased back into its range, invariant 2), `fault`. `torque` never counts a gripped gripper: a relaxed arm whose gripper grips reads `torque: false` (see "Grip").
- `{"type":"event","kind":"freeze|relax|armed|fault|trick_done|limit|alarm|cal_step|saved|teleop|leader|board|program|grip","msg":"...", "data":{...}}` (`teleop`/`leader`: see "Leader arm"; `cal_step` and `saved` from the wizard carry `data.arm`).
- `{"type":"reply","req":<id>,"ok":bool,"data":{...},"error":"..."}` for commands that carry `"req"`.

### Client -> server (`"req"` optional integer for a reply)
- `{"cmd":"hb"}` every 100 ms (heartbeat). The page also opens a second, heartbeat-only socket `/ws?role=hb` from a Worker (web/js/hb-worker.js) that sends only `{"cmd":"hb"}` and receives nothing, so hidden/stalled tabs still count as alive. Tricks no longer stop when the heartbeat goes silent.
- `{"cmd":"jog","vel":[0,0,0,0,0,0]}` (-1..1 each; sent on change and with every hb while active). A non-zero jog while RELAXED/TEACH arms the arm first. The jog watchdog runs on these jog messages only: a plain hb (from any tab or the hb socket) never keeps a jog alive.
- `set_target`, `pose` and `play` also arm a RELAXED/TEACH arm first (no "press ARM first"); they are refused only while CALIBRATING / FAULT / DISCONNECTED.
- `{"cmd":"set_target","pose":[d,d,d,d,d,g]}` (null entries = keep). Optional `"dps"` (deg/s, > 0, else ValueError): the joints given go there at most that fast (the smaller of it and `max_joint_speed_dps` x speed); the gripper keeps its own speed. Without `dps` as before.
- `{"cmd":"ik_target","xyz":[x,y,z],"pitch":deg|null,"roll":deg|null,"grip":pct|null,"dps":n}` (page and scripts; `pitch`, `roll`, `grip`, `dps` optional): put the gripper tip (gripper_frame_link) at `xyz`, metres in the base frame (x forward at pan 0, y left, z up; the same frame as twin.js `toBase` and armkit.kinematics). The server (`server/ik.py`, pure Python, ~1-5 ms) solves damped least squares on joints 0-3 with the 3D view's defaults (lambda 0.05, 40 steps, 0.5 mm, 8 deg per step), seeded from the arm's current goal (`Arm.ik_frame`: goal, else command, else reading) and kept inside the soft limits; `pitch` adds a row that aims the gripper (0 level, -90 straight down; 0.1 m per radian). `roll` goes straight to wrist_roll, `grip` to the gripper (% open; ignored while gripped); null keeps them. The result then goes through `set_target` (soft limits, speed caps, `dps`, the script guard and `script_hold`). Out of reach the arm still goes to the closest pose found. Every number must be finite (`xyz` within +-2 m, `pitch` +-180, `roll` +-360, `grip` 0-100, `dps` > 0), else ValueError naming the field and nothing moves. Reply data `{"ok": bool, "err_mm": n, "pose": [6 user values]}`: `ok` = the tip ends within 5 mm (and, with a pitch, within 5 deg of it). Also sent to every client of the pair: `{"type":"ik","ok","err_mm","pose","xyz","req","script": bool}`; the page shows a script's target as the IK sphere in the 3D view (blue, red when not ok; hidden 1.5 s after the last one).
- `{"cmd":"freeze"}`, `{"cmd":"relax"}`, `{"cmd":"arm"}` (arms at once; an optional `"confirm"` is ignored).
- `{"cmd":"grip","on":true|false}`: see "Grip".
- `{"cmd":"speed","pct":100}`
- `{"cmd":"pose","name":"home|ready|rest"}`
- `{"cmd":"play","name":"wave"}` or `{"cmd":"play","keyframes":[...],"name":"teach"}`, `{"cmd":"stop"}`
- `{"cmd":"teach_start"}` (relax + state TEACH), `{"cmd":"teach_snapshot"}` -> reply data `{"pose":[...6]}` (the page no longer uses it), `{"cmd":"save_trick","trick":{...}}`, `{"cmd":"delete_trick","id":"..."}`
- `{"cmd":"cal_read"}`, `{"cmd":"cal_export"}` -> reply `{"path":..., "json":{...}}`, One-shot re-calibration: `{"cmd":"cal_begin"}` (silent backup to calibration/backup-*.json, or calibration/sim/ in --sim, relaxes even a holding arm, state CALIBRATING, step "begin") -> `{"cmd":"cal_middle"}` (writes homing offsets AND starts the sweep, step "sweep") -> `{"cmd":"cal_done"}` (stops the sweep and commits the limits at once; reply `{"calibration":[...],"old":[...],"backup":path,"kept":["<joint>: not swept ..."],"warnings":["servo N: ..."]}`, event `saved` "Calibration saved"). Commit never refuses: a joint swept < 100 ticks keeps its old limits (from the pre-wizard read/backup, shifted mod 4096 into the new homing frame; if it then crosses the 0/4095 seam the larger piece is kept; min < max always), wrist_roll is 0..4095; a servo whose write/readback fails is skipped and listed in `warnings`. `cal_sweep_stop` and `cal_commit` are aliases of `cal_done`; `cal_sweep_start` restarts the sweep. `{"cmd":"cal_revert"}` (latest backup, relaxes the arm first, works any time), `{"cmd":"cal_cancel"}` (reverts the backup if offsets were written). While the wizard runs, state frames carry `"cal":{"arm":"follower|leader","step":"begin|sweep","min":[...6 raw],"max":[...6 raw],"old":[cal...],"backup":path}`. Every `cal_*` command and `cal_export` take `"arm":"follower"|"leader"` (default `"follower"`): see "Leader arm".
- `{"cmd":"reconnect"}` / `{"cmd":"reconnect","arm":"leader"}` (default `"follower"`).
- Leader commands (`teleop_start`, `teleop_stop`, `swap_arms`): see "Leader arm".
- `rec_start`, `rec_stop`, `rename_trick`, and `play` with `loop`: see "Recorded movements".

## Trick JSON (tricks/builtin.json is a list; tricks/user/<id>.json one each)
```json
{"id":"wave","name":"Wave hello","icon":"wave","desc":"Says hi","builtin":true,
 "keyframes":[{"pose":[0,-30,40,-20,0],"grip":60,"t":1.2}, ...]}
```
`pose` = 5 joint degrees (null = keep previous), `grip` = % open (null = keep), `t` = seconds from previous keyframe at 100% speed.

### Saved poses
A trick with `"pose": true` is one pose: one keyframe, the arm moves there and then holds
(`HOLDING`). The builtins Home, Ready and Rest carry it; the Tricks tab shows these under
"Poses", the other builtins under "Tricks". `{"cmd":"save_pose"}` (Teach, "Save pose") stores the
measured pose of the client's arm as a user trick `pose_<n>` named "Pose N", and answers
`{trick, tricks}`; the `saved` event carries `pose: true` and `pair`. Refused with no arm or while
a recording runs. Rename and delete use `rename_trick` / `delete_trick`.
Optional top-level fields (added for the leader): `"interp": "cosine" | "linear"` (default `"cosine"`) and `"source": "leader" | "teach" | null` (default null). `validate_trick` always outputs both keys (`interp` normalised, an unknown `interp` value -> ValueError; an unknown `source` -> null). `MAX_KEYFRAMES` is 3000. A recorded movement has `"kind": "recording"` and no keyframes: see "Recorded movements".

## Safety invariants (must hold; reviewers check these)
1. Torque_Enable is only ever written 0, 1 or 2. Never 128. (1, 3 and 6 do not apply to the packets of a program that has a virtual follower: `ProgramBus.wire_packet`, see "Programs".)
2. Before torque is enabled, Goal_Position is written = present position clamped to the soft range, in one packet with the re-arm Goal_Speed/Acceleration (rearm_speed_dps, default 60 deg/s). Joints outside the soft range are eased back in at that speed; arming does not ask for confirmation. This is per joint: each one gets normal speed and acceleration once its measured position is within `REARM_SETTLE_TICKS` (40) of its soft range (a joint that was in range: at once), never by time, so a joint that was blocked does not swing in at full speed when it comes free. It takes commands meanwhile, but its commanded position stays within `EASE_LEAD_TICKS` (150, 13 deg) of it, and when the move ends (Freeze, key released, leader stopped, a trick started) it only finishes coming into its range: nothing of the old move is left over. A `set_target` destination is kept (and shown as `target`) and reached at the normal rate afterwards. A trick or pose lets the joints come in first, at most `PLAY_WAIT_S` (3 s) after arming: it must never start by surprise later on. An easing joint gets no stall assist; it starts again from nothing once the joint is in its range. A gripped gripper is already on: arming keeps its grip goal and it is never eased ("Grip").
3. Every goal sent is clamped to the soft range in raw ticks. With the stall assist, what is written is `clamp(command + push)`, and the push never grows past the soft range. A gripped gripper's goal is its calibrated closed end (`min`), below the soft range, with its torque limited to the grip effort ("Grip").
4. Jog watchdog: no jog message for > heartbeat_timeout_s while jogging -> the jog stops and the arm holds, quietly (no alert, no event). Tricks keep playing without a heartbeat.
5. No temperature handling (no freeze, no refusal, no warning colour; the servo firmware cuts out at ~70 C by itself). Load only colours the joint (warn "load"); the load auto-freeze (|load| >= load_crit_pct for load_crit_secs) runs only when config `load_autofreeze` is true (default false).
8. A servo that stops answering is marked unknown (warn "comm") at once and faults the arm after ~0.3 s; stale positions are never used as goals.
9. (Removed: open limits no longer refuse ARM.) Server shutdown mid-wizard still reverts the backup.
6. Only the controller thread touches the bus.
7. Serial exceptions -> state FAULT, no crash; `reconnect` recovers.
10. Leader invariants (L1-L6 in "Leader arm") hold: the leader's torque is always 0, and no goal is ever written to it.
11. A command whose caller timed out before it started is dropped, so a relax / arm / move reported as failed never happens later. Stops and clean-ups (freeze, stop, teleop stop, detach, leaving calibration or motor setup) are never dropped. `busy` on both controllers is true while any command is queued or running.
12. `Arm.relax_confirmed` counts a motor as relaxed only when Torque_Enable reads back 0 or 2; silence counts as powered. `Arm.maybe_powered` stays true through a fault or an unplugged USB cable, and while the gripper grips. `relax_confirmed` (closing: "Relax") ends a grip first.
13. Calibration survives a crash: before the first motor write of "Set middle", `calibration/interrupted.json` records `{<usb serial>: {"backup", "role"}}`. At the next start that backup is written back as soon as the board is ready; until then torque-on, teleop and a new calibration are refused. Torque-on is also refused from "Set middle" until the wizard has ended, even if a power blip takes the arm out of CALIBRATING. The record goes when the wizard ends (done, cancel, revert, clean shutdown). Not kept in the simulator or for boards without a USB serial.
14. If a control cycle is more than 1 s late while the arm moves (the laptop slept), the arm freezes where it is at that moment (positions are read again first). Time spent in queued commands does not count. Auto-idle then waits its full delay again.
15. Desktop app: while it is closing, every command is refused except `freeze`, `stop`, `teleop_stop`, `rec_stop` and a zero `jog`; both followers are frozen first, and board detection and auto-reconnect pause. While a native menu or dialog is open, jogs count as zero.
16. A real follower that replaces a virtual arm neither moves nor powers up until the user clicks ARM (`Arm.motion_block`, see "Virtual arms").
17. A script never moves an arm after a person stopped it in ArmLab. While a script is connected to a pair, the page's FREEZE / RELAX / STOP, the desktop app's own FREEZE, a follower fault (or the follower leaving) and Disconnect set that pair's `script_hold`; until the page's Resume scripts (or the last script on the pair leaving) every script `jog`, `set_target`, `ik_target`, `play`, `pose` and `arm` is refused, checked on the event loop AND again on the controller thread right before the command runs, so a stop sent first always wins. Nothing a script the page disconnected sent runs any more, and what it set going stops. A script can never end `motion_block`. See "Scripts".

## Leader arm

A second SO-101 (the **leader**) is optional and read-only: it is moved by hand and the follower copies it (TELEOP), or its motion is recorded. Everything in this section is additive; with no leader the app behaves exactly as before (with `state.leader.state == "NONE"`).

### Config (`config.json`)
```json
"port": "auto",
"follower": {"port": "auto", "usb_serial": "5C94086722"},
"leader":   {"port": "auto", "usb_serial": "5B90151232", "enabled": true, "loop_hz": 100, "stale_ms": 150},
"leader_map": [{"scale": 1, "offset": 0}, {"scale": 1, "offset": 0}, {"scale": 1, "offset": 0},
               {"scale": 1, "offset": 0}, {"scale": 1, "offset": 0}, {"scale": 1, "offset": 0}],
"teleop_catchup_tol_deg": 3
```
- `follower.port` / `leader.port`: `"auto"` (find by USB serial) or an explicit port name such as `"COM15"`.
- Backward compatibility: the top-level `"port"` key stays and is the legacy follower port. It is used only when `follower` is missing or has no `port` key. When `follower.port` is present, it wins. Every reader uses `.get()` with the defaults shown, so an old config without these keys still works (in that case there is no `usb_serial`, so the plain VID fallback below applies).
- `leader_map[i]` (i = 0..5, joint order as everywhere): `follower_user[i] = leader_user[i] * scale + offset`, in user units (degrees for 0..4, % for the gripper). A missing, short or non-finite entry means `{"scale": 1, "offset": 0}`. Use it to fix direction (`scale: -1`) or a zero offset found on the hardware.
- `teleop_catchup_tol_deg`: the catch-up ends when every joint is within this many degrees (and the gripper within this many %).

### Port identification (`server/ports.py`, new)
- `list_candidates(cfg) -> list`: `serial.tools.list_ports.comports()` filtered by `usb_vids`, sorted by `.device`. Listing never opens a port. Returns `[]` if pyserial is missing.
- `resolve_ports(cfg, ports, follower_override=None, leader_override=None, leader_enabled=True) -> {"follower": {"port": str, "usb_serial": str|None} | None, "leader": {...} | None}`. This is a pure function: `ports` is any list of objects with `.device`, `.vid` and `.serial_number`. The rules, in order:
  1. Overrides (CLI `--port` / `--leader`) and explicit non-`"auto"` config ports are used as given, except that rule 3 still applies: an explicit follower port whose listed serial is `leader.usb_serial` (or an explicit leader port whose serial is `follower.usb_serial`) is dropped with a printed warning and that arm is resolved by the remaining rules.
  2. A candidate whose `serial_number` equals (case-insensitive) `follower.usb_serial` is the follower. One that equals `leader.usb_serial` is the leader.
  3. A port matching `leader.usb_serial` is **never** used as the follower, and the reverse also holds. This holds even if it is the only board plugged in.
  4. Fallback for candidates matching neither serial: if the follower is still unresolved, it takes the first of them. If the leader is still unresolved (and enabled), it takes the next one. So with one unknown board, that board is the follower. With two unknown boards, the first by device name is the follower and the second is the leader.
  5. The same port is never returned for both. `leader` is None when `leader_enabled` is false (`leader.enabled: false` or `--no-leader`).
- **Superseded** by "Board detection & hot-plug": `app.py` no longer resolves ports once at startup (`make_buses` / the simulator fallback are gone); `resolve_ports` is kept as a pure helper only. With `--sim`, the follower board is `SimBus(port="SIM", volt=12.2)` (serial SIMF) and the leader board `SimBus(port="SIM-LEADER", seed=LEADER_SEED, drift=True, volt=5.0)` (serial SIML), both going through the watcher.

### Simulator additions (`server/sim.py`)
- `LEADER_SEED`: the same limits and homing offsets as `SEED`. The start positions are the middle of each range (gripper: `min + 0.3 * span`).
- `SimBus(..., drift: bool = False)`: with `drift=True`, every `step(dt)` moves each servo whose Torque_Enable != 1 along a slow sinusoid around its range middle. The amplitude is 25 % of the span and the periods are 6-11 s, different per joint. `push(id, raw)` pauses drift on that servo for 3 s. Tests use the default `drift=False`.

### `server/leader.py` (new): `class Leader(bus, config: dict, clock=time.monotonic)`
This is a read-only arm with its own loop thread at `config["leader"]["loop_hz"]` (default 100). That thread is the only user of the leader bus.
- `start()`: spawns the thread. It connects first, then loops. `stop()`: stops the thread and closes the bus (no register writes).
- `connect()`, `reconnect()`, `switch_bus(new_bus)`: these run in the leader thread like `Arm._submit`; with no thread, the caller acts as the controller, which is what tests do. `switch_bus` closes the old bus, adopts `new_bus`, and connects.
- Connect: `bus.open()`, ping ids 1..6 (any missing -> FAULT), read Min/Max_Position_Limit and Homing_Offset (`mx <= mn` -> 0..4095, like Arm), then write **Torque_Enable = 0** to every servo. That is all it writes. State becomes `"LIVE"`.
- `tick()`: runs one cycle (the thread calls it, and tests may too). It runs queued commands, then `bus.sync_read_bytes(ids, BLOCK_ADDR, BLOCK_LEN)` (the same 15-byte block as Arm; positions, volt and temp are used). It applies the same per-servo miss bookkeeping as Arm (import `SERVO_STALE_CYCLES`, `NO_REPLY_FAULT_CYCLES`, `BLOCK_ADDR`, `BLOCK_LEN`, `N`, `GRIPPER`, `STEPS_PER_DEG` from `server.arm`). It then records the read time.
- Unit conversion is identical to `Arm.to_user` (degrees from mid, gripper % open), using the leader's own limits.
- FAULT: serial errors and silent servos set state `"FAULT"`, `fault` = message, and emit the event `leader`. While FAULT or DISCONNECTED, the thread retries connect on its own every 2.0 s and emits `leader` only on a state change, not on each failed retry.
- `frame() -> tuple[list[float | None], float] | None`: thread-safe, lock-only, and never touches the bus. It returns `(pose6_user_units_of_the_leader, age_s)`, where `age_s = clock() - time of the last successful read`. It returns None when the state is not LIVE (DISCONNECTED, FAULT, CALIBRATING) or before the first read. A servo with a stale reading gives None in its slot.
- `pose() -> list[float | None]`: the leader pose in leader user units.
- `snapshot() -> dict`: a thread-safe copy of the `leader` state-frame object (below).
- `run_exclusive(fn, timeout=60.0)`: runs `fn(bus)` in the leader thread between cycles, then re-reads the limits and offsets, exactly like `Arm.run_exclusive`, so `server/calibration.py` works unchanged.
- `set_calibrating(on: bool)`: `on` -> state `"CALIBRATING"`. Positions keep being read (the sweep needs them), but `frame()` returns None. `off` -> reload the limits, state `"LIVE"`.
- `drain_events() -> list[dict]` and `on_event`, like Arm. The event kind is `"leader"`, with data `{"connected": bool, "port": str|None, "error": str|None}`.
- `state`: `"DISCONNECTED" | "LIVE" | "CALIBRATING" | "FAULT"`. (`"NONE"` appears only in the state frame, when no Leader object exists.)

### TELEOP (`server/arm.py`)
- `Arm.teleop_start(leader) -> dict`:
  - Refused with ArmError while CALIBRATING, FAULT or DISCONNECTED, or when `leader` is None or `leader.state != "LIVE"` ("No leader arm connected").
  - It auto-arms a RELAXED or TEACH arm (like `_auto_arm`), cancels jog, goal and playback, then sets state `"TELEOP"`, phase `"catchup"`.
  - It returns `{"phase": "catchup", "armed": bool}` (armed = it just armed the arm). If the arm is already in TELEOP, it is a no-op that returns the current phase.
- `Arm.teleop_stop() -> dict`: if TELEOP, it holds at the current commanded pose (clamped; a joint still being eased in stops at the edge of its range) with state `"HOLDING"`, and returns `{}`. Otherwise it is a no-op. Event `teleop` "Leader released", data `{"active": false, "reason": "stop"}`.
- Each tick in TELEOP (in `_integrate`; the arm thread calls only `leader.frame()` and never touches the leader bus):
  1. `fr = leader.frame()`. If `fr` is None, or `age_s * 1000 > config.leader.stale_ms` (default 150), or any value is None, the frame is **stale**. Then the follower holds (`cmd` unchanged, goals keep being written) and `teleop.stale = true`. If a stale period lasts >= `stale_ms`, the phase goes back to `"catchup"`, so fresh frames never cause a jump.
  2. Fresh: `target_user[i] = pose[i] * map[i].scale + map[i].offset`, then `target_raw[i] = clamp_raw(i, to_raw(i, target_user[i]))` (soft-range clamp, invariant 3). The gripper is mapped % to %. There is no `gripper_min_pct_tricks` floor in teleop.
  3. `"catchup"`: `_toward(i, target_raw[i], rate, dt)`. For joints 0..4, `rate = rearm_speed_dps * STEPS_PER_DEG`. For the gripper, `rate = rearm_speed_dps` read as %/s, converted to ticks with the gripper span. When `|cmd[i] - target_raw[i]|` (in user units) is <= `teleop_catchup_tol_deg` for all 6 (joints still being eased into their range, invariant 2, locked joints and a gripped gripper don't count), the phase becomes `"follow"`. Back to `"catchup"` when such a joint is in its range again.
  4. `"follow"`: `_toward(i, target_raw[i], max_rate(i), dt)` (`max_joint_speed_dps` / `max_gripper_speed_pps` at 100 %; `speed_pct` is NOT applied in teleop).
- Teleop ends (state leaves TELEOP, `teleop` becomes null; a recording goes on unless the same command ends it) on:
  - `freeze`, `relax`, `stop` (stop_play), `teach_start`, `set_calibrating(True)`, or a follower FAULT;
  - `set_target`, `pose` or `play` (which then do their normal thing);
  - a non-zero `jog` (the jog takes over, state MOVING).
  - An event `teleop` is emitted with `data.reason` one of `"stop" | "freeze" | "relax" | "fault" | "move" | "calibrate"`.
- A leader fault or disconnect does **not** end teleop. The follower just holds (stale) and catches up again when the leader is back.
- The jog watchdog and heartbeat do not apply to TELEOP. The load auto-freeze (if enabled) does, and it ends teleop via freeze.
- `Arm.teleop_start` emits event `teleop` "Leader drives", data `{"active": true}`.

### Linear interpolation (`server/tricks.py`)
- `Player(..., interp="cosine")`: with `"linear"`, segments 1..n use linear interpolation (u unchanged), and the peak-velocity bound uses factor 1 instead of pi/2 (`need = delta / max_dps`). Segment 0, the lead-in from the current pose, is always cosine-eased. Any other value raises ValueError.
- A keyframe may carry `"ease": true`: its segment is then cosine-eased (with the pi/2 peak-velocity factor) even in a `"linear"` trick. Older versions of the Teach tab set it on hand-taught keyframes and on the first keyframe of each recorded take, so joins between items start and stop smoothly; the dense samples inside a take stay linear. `validate_trick` keeps `ease` only when truthy.
- `Arm.play(keyframes, name="trick", interp="cosine")` passes `interp=` to the player factory as a keyword (test fakes accept `**kw`).
- `{"cmd":"play","keyframes":[...],"name":"...","interp":"linear"}` is accepted. Playing a stored trick by name uses its `trick["interp"]`.

### WebSocket commands (client -> server)
All of these reply through `req` as usual; errors are `ok: false` with a readable message.
| Command | Reply `data` | Notes |
|---|---|---|
| `{"cmd":"teleop_start"}` | `{"phase":"catchup","armed":bool}` | Refused while any calibration wizard runs ("Finish or cancel calibration first"), or with no LIVE leader. |
| `{"cmd":"teleop_stop"}` | `{}` | No-op if not in TELEOP. |
| `{"cmd":"swap_arms"}` | `{"boards":[...],"follower":{"port":str,"usb_serial":str},"leader":{"port":str,"usb_serial":str}}` | Now a convenience over `set_board_role` (see "Board detection & hot-plug"); "Swap needs both arms plugged in" otherwise. Works in sim. |
| `{"cmd":"reconnect","arm":"follower"\|"leader"}` | `{}` | Default follower. On an ABSENT arm (or no Leader object) it re-runs board detection; still nothing plugged in is not an error. |
| `cal_read`, `cal_export`, `cal_begin`, `cal_middle`, `cal_sweep_start`, `cal_done` (+ aliases), `cal_revert`, `cal_cancel` | as before | Gain `"arm":"follower"\|"leader"` (default `"follower"`), see below. |

- `teach_snapshot` works in TELEOP (it returns the follower's measured pose). `jog`, `set_target`, `pose`, `play` and `stop` end teleop (see above).
- `swap_arms` (superseded, see "Board detection & hot-plug"): stops teleop, stamps untagged calibration backups of each role's folder with that role's current board serial (see Backups), then `set_board_role(follower board, "leader")`, which hands the old leader board the follower role. Both roles are remembered in `known_boards`. No rollback: a board that then fails to connect is in FAULT and retries on its own.
- Calibration with `arm`:
  - `cal_begin {"arm":"leader"}` requires a LIVE leader. It ends teleop first (reason "calibrate") and uses `leader.set_calibrating` / `leader.run_exclusive`.
  - Only one wizard runs at a time. The arm is fixed at `cal_begin` (`self.cal_arm`). The later wizard commands use that arm, and if they carry a different `arm`: ArmError "Calibration is running on the follower" (or "leader").
  - The sweep samples `leader.snapshot()["joints"]` raw values.
  - Backups: follower in `calibration/` (sim: `calibration/sim/`), as now. Leader in `calibration/leader/` (sim: `calibration/sim/leader/`), same `backup-*.json` names. Each backup carries `"usb_serial"` of the board it was read from (absent in sim / when unknown). `cal_revert` (outside a wizard) picks `latest_backup(role folder, board serial, also=(other role folder,))`: the newest backup tagged with THIS board's serial in either folder, else the newest untagged one in the role's folder; a backup tagged with another board is never used. With no known serial it is the newest backup in the role's folder.
  - `cal_export {"arm":"leader"}` writes `calibration/lerobot_so101_leader.json`; the follower's is unchanged (`lerobot_so101_follower.json`). In `--sim` both exports go to `calibration/sim/` instead, so simulator values never overwrite a real arm's file.
  - `cal_read` reply: `{"calibration":[...],"arm":"follower"|"leader"}`.
  - The `cal_step` and `saved` events from the wizard carry `data.arm`.
  - Shutdown mid-wizard reverts on whichever arm is calibrating.

### Server -> client additions
`hello` gains:
```json
"follower": {"port": "COM15", "usb_serial": "5C94086722"},
"leader": {"port": "COM16", "usb_serial": "5B90151232", "connected": true, "sim": false, "enabled": true},
"leader_calibration": [cal...],
"leader_uncalibrated": false
```
- `leader.port` and `usb_serial` are null when there is no leader. `leader_calibration` is `[]` when there is no leader or it can't be read.
- `leader_uncalibrated` is true when joints 1-4 all have `min == 0`, `max == 4095` and `offset == 0` (it drives the non-blocking hint "Leader isn't calibrated: run Re-calibrate").
- In sim, `port` is "SIM" / "SIM-LEADER" and `usb_serial` is null.

`state` gains two keys (always present):
```json
"teleop": null,
"teleop": {"phase": "catchup", "stale": false, "err_deg": 12.3},
"leader": {"state": "LIVE", "connected": true, "port": "COM16", "usb_serial": "5B90151232", "sim": false,
           "fault": null, "age_ms": 8, "uncalibrated": false,
           "joints": [{"id": 1, "raw": 2048, "pos": 0.0, "mapped": 0.0, "min": 569, "max": 3253,
                       "offset": -1805, "volt": 5.0, "temp": 27, "warn": null}]}
```
- `teleop` is null unless the follower state is TELEOP.
  - `phase`: `"catchup" | "follow"`. `stale`: bool.
  - `err_deg`: max over joints 0..4 of |follower measured pos - clamped mapped target| in degrees, rounded to 0.1. It is null while stale.
- `leader` is built by `Leader.snapshot()`.
  - `state`: `"NONE" | "DISCONNECTED" | "LIVE" | "CALIBRATING" | "FAULT"`. `connected` = state in (LIVE, CALIBRATING). `age_ms`: int, or null before the first read.
  - With no Leader object, the app sends `{"state":"NONE","connected":false,"port":null,"usb_serial":null,"sim":false,"fault":null,"age_ms":null,"uncalibrated":false,"joints":[]}`.
  - `joints[i]`:
    - `pos`: leader user units (null if stale).
    - `mapped`: `pos * scale + offset`, the follower target before clamping (null if pos is null). The joint cards draw the leader marker from `mapped`.
    - `warn`: null | "comm".
- The wizard `cal` object gains `"arm": "follower" | "leader"`. The UI resumes the wizard when `cal.arm == "follower"` and `state == "CALIBRATING"`, or when `cal.arm == "leader"` and `leader.state == "CALIBRATING"`.

Events:
- `{"kind":"teleop","msg":"Leader drives"|"Leader released","data":{"active":bool,"reason":str|null}}`
- `{"kind":"leader","msg":"Leader connected on COM16"|"Lost contact with the leader: ...","data":{"connected":bool,"port":str|null,"error":str|null}}`

### Leader invariants (reviewers check these)
- **L1.** The only writes ever sent to the leader bus are:
  - Torque_Enable = **0** (on connect, and by `calibration.py`);
  - the calibration EEPROM sequence (Lock, Homing_Offset, Min/Max_Position_Limit), only inside `leader.run_exclusive` during the wizard or a revert.

  Nothing else is written: no Goal_Position, Goal_Speed, Acceleration, Torque_Limit or PID/EEPROM config, and never Torque_Enable 1, 2 or 128.
- **L2.** Only the leader thread touches the leader bus. Only the arm thread touches the follower bus. The arm thread reads the leader only via the lock-only `leader.frame()`.
- **L3.** A port whose USB serial matches `leader.usb_serial` is never opened as the follower, and the reverse also holds.
- **L4.** Every teleop target is clamped to the follower's soft range (invariant 3) and rate-limited (catch-up at `rearm_speed_dps`, follow at max speed). A stale frame (> `stale_ms`) holds, and after a stale period teleop re-enters catch-up.
- **L5.** FREEZE, RELAX, STOP, a follower FAULT and the start of calibration end TELEOP. Teleop never starts while a calibration wizard runs on either arm.
- **L6.** The app runs unchanged without a leader (`state.leader.state == "NONE"`).

## Motor setup (servo IDs / baud, "Motors" tab)

Checks and assigns servo IDs for **either** arm. Everything here is additive: an arm whose six servos answer on IDs 1..6 at 1 Mbaud connects exactly as before (fast path, no scan).

Facts the design relies on: STS3215 ships as **ID 1 @ 1 Mbaud**. The protocol has no per-motor addressing: every motor with ID N executes a packet sent to N (writes included!) and they all reply at once (colliding bytes). So an ID is only ever written when the target is the **only** motor answering on its ID. Registers: `ID` = addr 5, `Baud_Rate` = addr 6 (EEPROM, need `Lock`(55)=0 first), `Lock`=1 re-written at the NEW id. Baud codes: `0=1_000_000, 1=500_000, 2=250_000, 3=128_000, 4=115_200, 5=76_800, 6=57_600, 7=38_400`.

### Amendments to earlier sections
- Arm states gain `"NEEDS_SETUP"` and `"MOTOR_SETUP"`; Leader states gain the same two (and the state frame's `leader.state` may be either). Both are treated like `DISCONNECTED` by every motion / teleop / calibration command (refused with ArmError "Number the motors first (Motors tab)"); `freeze`/`relax` are no-ops. `teleop_start` refuses a leader that is not LIVE (as before). `cal_begin` is refused on an arm in NEEDS_SETUP/MOTOR_SETUP and while a motor-setup session runs on either arm; `motors_setup_begin` is refused while a calibration wizard runs ("Finish or cancel calibration first").
- Teleop end reasons gain `"setup"` (motor setup started on either arm).
- **L1 amendment**: inside `Leader.run_exclusive(fn, motor_setup=True)` (only allowed while the leader is in `MOTOR_SETUP`), `LeaderBusGuard` additionally lets through writes to `Lock`(55), `ID`(5) and `Baud_Rate`(6). Torque_Enable=0 (also to broadcast id 0xFE) stays allowed everywhere. Still never Goal/Speed/Accel/Torque_Limit/PID, never Torque_Enable 1/2/128. Motor setup on the follower writes only Torque_Enable=0, Lock, ID, Baud_Rate.
- Safety invariant 11: no ID/Baud write is ever sent unless the last probe of that ID (at that baud) classified it `"ok"` (exactly one motor). Torque is 0 on every motor of the arm being set up (`MOTOR_SETUP` sends a broadcast Torque_Enable=0 on entry and before every ID/baud write).
- CLI gains `--sim-fresh-leader` and `--sim-fresh-follower` (only meaningful with the simulator, incl. the no-board fallback): that sim arm starts with all 6 motors on ID 1 (see SimBus).
- `NO_LEADER` (server and web/js/leader.js) gains `"setup_summary": null`.

### `server/feetech.py` additions
- `BAUD_CODES = {1_000_000: 0, 500_000: 1, 250_000: 2, 128_000: 3, 115_200: 4, 76_800: 5, 57_600: 6, 38_400: 7}` (shared with sim and motor_setup).
- `FeetechBus.set_baud(baud: int) -> None`: change the port speed in place (`ser.baudrate = baud`, then flush); stores `self.baud`. Works while closed (used at next `open()`).
- `FeetechBus.transact_raw(pkt: bytes, window: float, expect: int | None = None) -> bytes`: send `pkt` once (no retries), collect **every** byte that arrives within `window` seconds, strip a leading echo of `pkt`, return the bytes. With `expect` (bytes of one full reply) it returns early once that many bytes are in and the line has been quiet 1.5 ms (trailing collision bytes are still collected), so only silent ids cost the whole window. At the deadline it drains bytes already queued (a late thread wake-up must not lose a reply) and, if part of a reply beyond the echo is in, allows one 3 ms grace. The port read timeout is set to 2 ms once and left there between raw transactions (each change is a driver call on Windows).
- `classify_status(raw, sid, nparams) -> (status, params | None)` (module function, the classification below) and `CODE_BAUDS` (inverse of `BAUD_CODES`).
- `FeetechBus.ping_raw(sid, window=None) -> tuple[str, bytes]` and `FeetechBus.read_raw(sid, addr, size, window=None) -> tuple[str, bytes, int | None]`: one attempt each via `transact_raw`. Classification: `"none"` = no bytes; `"ok"` = the bytes are exactly ONE valid status packet from `sid` with the expected param length (value decoded for read_raw); `"garbled"` = anything else (bad checksum, partial packet, extra bytes, two packets, wrong id). `window=None` -> `scan_window(self.baud)`.
- `scan_window(baud) -> float = 0.006 + 250 / baud` seconds (~6.3 ms @1M, ~10.3 ms @57600; a 1M scan of 0..252 takes ~1.6 s on hardware). The extra 2 ms over the first draft covers USB-serial latency on Windows.
- The normal API (`ping/read/write/sync_read*`) is unchanged.

### `server/sim.py` additions (SimBus)
- Motors are now identified by a **slot** 1..6 = physical motor = the joint it is mounted on = its position in the daisy chain (`chain`, default `[1,2,3,4,5,6]`, board -> slot chain[0] -> ...). `mem`, `push(slot, raw)`, `offline`, `load_override`, `temp_override` are keyed by slot. Addressing uses each slot's `ID` register. With the default seed slot k has ID k, so every existing test is unchanged.
- `SimBus(..., fresh: bool = False, ids: dict[int,int] | None = None, bauds: dict[int,int] | None = None, chain: list[int] | None = None)`. `fresh=True`: every slot has ID 1, Baud_Rate 0, Homing_Offset 0, limits 0..4095, Lock 1, Return_Delay_Time 250 (seed positions kept so slots differ). `ids` / `bauds` (bps) override per slot.
- Reachability (`_reachable(slot)`): not in `offline`, motor baud (from its Baud_Rate register) == `self.baud`, and wired: if `self.loose` then `slot == self.plugged`, else `slot in chain[:self.connected_upto]`. Defaults `connected_upto=6`, `loose=False`, `plugged=None`.
- `_targets(sid)` = reachable slots whose ID register == sid. Exactly one target -> normal behaviour. Two or more -> **collision**: `ping` -> False, `read*` -> None, `sync_read*` omit that id, `ping_raw`/`read_raw` -> `("garbled", <junk bytes>)`, and a `write` is applied to **all** targets (like hardware) but returns False. `write(BROADCAST_ID, ...)` reaches every reachable slot. Zero targets -> `"none"`.
- EEPROM rule unchanged (addr < 40 ignored while Lock != 0, logged in `eeprom_violations`). `ID` and `Baud_Rate` writes take effect immediately after the write.
- New methods: `set_baud(baud)`, `ping_raw(sid, window=None)` / `read_raw(sid, addr, size, window=None)` with the classifications above; `set_wiring(connected_upto: int | None = None, loose: bool | None = None, plugged: int | None | str = "keep") -> dict` (returns `wiring()`); `wiring() -> {"connected_upto": int, "loose": bool, "plugged": int | None, "chain": [..]}`; `sim_wiggle(slot, amp=250, secs=2.0)`: that slot's encoder follows `amp*sin(2*pi*t/0.8)` around where it is for `secs` (applied in `step`, works with torque 0); `set_drift_hold(on: bool)`: while on, the leader drift does not move any slot (motor setup sets it so wiggle detection only sees real wiggles).

### `server/motor_setup.py` (new; pure functions + a session state machine, all take a bus = FeetechBus | SimBus | LeaderBusGuard)
Constants: `JOINT_IDS = (1,2,3,4,5,6)`, `PARK_BASE = 10` (parked id of chain step k = 10+k), `SCAN_IDS = range(0, 253)`, `SWEEP_BAUDS = (1_000_000, 500_000, 250_000, 128_000, 115_200, 57_600)`, `TARGET_BAUD = 1_000_000`, `LOOSE_ORDER = (6,5,4,3,2,1)`, `WIGGLE_MOVING_TICKS = 12`, `WIGGLE_FOUND_TICKS = 120`.
- `class MotorSetupError(Exception)`: carries `.key` (message key below) and a friendly `str()`.
- `probe(bus, sid) -> dict`: `{"status": "ok"|"none"|"collision", "model": int|None}`. `ping_raw`; `"none"` -> none; `"garbled"` -> pinged twice more: collision only if garbled at least 2 of 3 times (a lone noisy reply is not a collision; no "ok" at all -> none); `"ok"` -> two `read_raw(Present_Position)` + one `read_raw(Model_Number)`; 2+ `"garbled"` -> collision (identical PING replies can overlap cleanly, positions differ); exactly one garbled read -> one more position read decides; else ok with model.
- `scan(bus, ids=SCAN_IDS, bauds=(TARGET_BAUD,), expected=JOINT_IDS) -> ScanResult`: probes every id at every baud (`bus.set_baud`), ALWAYS restores the bus baud in `finally`, `bus.open()` first if not open. Bauds after the first are only swept for ids not already seen.
- `ScanResult` (dict, JSON-safe; also the `setup_summary` and `motors_scan` reply):
  ```json
  {"ok": false, "baud": 1000000, "bauds_checked": [1000000],
   "motors": [{"id": 1, "model": 777, "baud": 1000000}],
   "duplicates": [1], "missing": [2,3,4,5,6], "wrong_baud": [{"id": 3, "baud": 57600}],
   "unexpected_ids": [11], "key": "duplicates", "summary": "Several motors share number 1 ...", "ms": 1180}
  ```
  `motors` = ids classified ok (with their baud). `duplicates` = ids classified collision (any baud). `missing` = expected ids neither ok at 1M nor duplicate. `wrong_baud` = ok motors at a baud != 1M. `unexpected_ids` = ok ids at 1M not in `expected`. `ok` = ok-at-1M ids == expected and all other lists empty.
- `summarize(res) -> (key, text)`; `key` one of `all_good | no_motors | duplicates | missing | wrong_baud | unexpected | mixed`. Texts (frontend may restyle but keeps the meaning): all_good "All 6 motors answer, each with its own number."; no_motors "I can't hear any motors. Is the power plugged in and the cable connected?"; duplicates "Several motors share number {ids}, so they talk over each other. Let's give each one its own number."; missing "I can't hear motor {ids}. Check its cable."; wrong_baud "Motor {id} talks at the wrong speed."; unexpected "Some motors have unusual numbers ({ids})."; mixed = the first two applicable sentences + " Let's number the motors."
- `connect_check(bus, expected=JOINT_IDS) -> ScanResult`: `scan` at the bus baud only (used by connect).
- `relax_all(bus)`: `write(0xFE, Torque_Enable, 0)`.
- `set_id(bus, old_id, new_id, at_baud=TARGET_BAUD) -> None`: requires `probe(old_id)` ok at `at_baud` (else MotorSetupError "too_many"/"none_new"); if `new_id != old_id` requires `probe(new_id)` == none. Sequence: bus at `at_baud`; `relax_all`; `write(old, Torque_Enable, 0)`; `write(old, Lock, 0)` (must ack, else "write_failed"); `write(old, ID, new_id)` (ack ignored: the reply may come from the new id); if `at_baud != 1M`: `write(new, Baud_Rate, 0)` (ack ignored), `bus.set_baud(1M)`; `write(new, Lock, 1)` (must ack); finally `probe(new_id)` at 1M must be ok (else "verify_failed"). Bus baud ends at 1M.
- `set_baud(bus, sid, from_baud, to_baud=TARGET_BAUD) -> None`: same pattern (Lock 0, Baud_Rate code, switch, Lock 1 at to_baud, verify).
- `read_position(bus, sid) -> int | None`: Present_Position, sign-magnitude decoded, clamped 0..4095.
- `class SetupSession(arm: str, method: "chain"|"loose", names: list[str], data: dict | None = None)`: the wizard state machine (step model below). Methods: `begin_scan(bus)`, `check(bus, bauds=False)`, `wiggle_sample(pos: int | None) -> bool` (True on detection), `assign_joint(joint: int)`, `next()`, `back()`, `finish(bus) -> ScanResult`, `to_frame() -> dict` (the `motors_setup` object), `to_json() / from_json(d)` (persistence). Bus methods are called by app.py inside the controller's `run_exclusive`; state methods are lock-free and called from the asyncio thread.
- `session_path(cal_dir) -> cal_dir / "motor_setup.json"` (follower and leader share one file; sim uses `calibration/sim/`). Written atomically on every change of step/phase/parked; deleted on finish/discard. Content: `{"version":1,"arm":..,"method":..,"step":..,"parked":{"11":1,..},"loose_done":[6,5],"finishing":false,"saved_at":"ISO"}` (`finishing`: chain finish started renaming; on load the session resumes at step 6, phase `error`, key `finish_retry`, and the next check re-runs finish).

### NEEDS_SETUP / MOTOR_SETUP semantics (Arm and Leader)
- Connect (`_do_connect`, both classes): after `bus.open()`, ping 1..6 as before. If all answer -> unchanged path. Otherwise run `motor_setup.connect_check(bus)` (= `scan(..., shared_check=True)`: when no expected id other than 1 answers, `shared_id_suspect(bus, 1)` does 5 x (raw ping + raw position read) of id 1 and calls it shared on >= 2 garbled replies, or 1 garbled + 1 silent, or clean replies mixed with >= 3 silent ones; then id 1 moves from `motors` to `duplicates`). `motors_scan` uses `shared_check=True` too; the setup wizard's checks do not:
  - no motor at all -> OSError as before ("no servo is answering (power off or cable unplugged?)") -> FAULT (leader keeps its 2 s retry).
  - only missing motors (no shared ids, no unusual ids: a loose cable, or a motor at another baud) -> OSError "servo(s) [..] not answering" -> FAULT as before (the leader keeps retrying, so a re-plugged cable recovers on its own). The Motors tab's health check (with `bauds`) finds wrong-baud motors.
  - shared ids (`duplicates`) or unusual ids (`unexpected_ids`) -> state `"NEEDS_SETUP"`, `setup_summary` = the ScanResult, **nothing is written**, event (`fault` kind for the follower with data `{"setup": true}`, `leader` kind for the leader with `{"connected": false, "setup": true}`), msg e.g. "Leader motors need numbering".
- In NEEDS_SETUP: no periodic reads, **no automatic retry** (the leader's retry loop does not run), the bus stays open. `reconnect` re-runs connect. `snapshot()` gains `"setup_summary": ScanResult | null` (non-null only in NEEDS_SETUP; Arm adds it to its state frame, Leader to its snapshot). Leader `connected` = false, `frame()` None, joints raw/pos null.
- `enter_motor_setup()` (both classes, via `_submit`): allowed from any state except CALIBRATING; Arm ends teleop (reason "setup"), cancels jog/goal/playback; opens the bus if needed (failure -> ArmError); `relax_all` + Torque_Enable 0 to ids 1..6 (ignoring acks; the follower DROPS: the UI says to rest it on the table); `getattr(bus, "set_drift_hold", None)` -> True; state `"MOTOR_SETUP"`. Tick in MOTOR_SETUP: queued commands only, no reads/writes, no retry.
- `exit_motor_setup(missing_ok=False)`: drift hold off, then reconnect (close + connect) -> RELAXED / LIVE / NEEDS_SETUP / FAULT. `missing_ok` (used at the end of the loose method): Arm turns a missing-motors-only connect failure into NEEDS_SETUP (event kind `fault`, data `{"setup": true}`); Leader does the same (event kind `leader`, msg "Leader motors are numbered: build the arm and plug everything in", data `setup: true`; no "Lost contact" alarm) and, from that missing-only NEEDS_SETUP, pings ids 1..6 every 2 s (no bus scan) and connects by itself once all six answer. app.py passes `missing_ok=True` at the end of the loose method and on `motors_setup_cancel`. The FAULT retry (leader always; follower when the app enables `Arm.auto_retry`, i.e. with the board watcher) only runs the full connect-check bus scan when the set of silent ids changed or the last full check is >= 10 s old (`FULL_CHECK_S`); a manual `reconnect` and a re-plugged board always run it. The UI banner reads "<Arm|Leader> motors: plug them all in" when `setup_summary` has no duplicates / unexpected ids.
- An OSError raised inside `run_exclusive` while in MOTOR_SETUP or NEEDS_SETUP does NOT fault the controller: the caller gets ArmError, the state is unchanged.
- `Leader.run_exclusive(fn, timeout=60.0, motor_setup=False)`: `motor_setup=True` is refused (ArmError) unless state is MOTOR_SETUP; it opens the L1 amendment window. Arm.run_exclusive needs no flag.
- App: startup calibration refreshes are skipped for an arm in NEEDS_SETUP. After any `motors_scan` with `ok: true` on an arm in NEEDS_SETUP the app reconnects it (and refreshes calibration + `hello`).

### Wizard step model
Common: `step` 1..`total` (6), phases `instruct -> (wiggle) -> found -> next step ... -> done`; `error` for a failed write/verify (Retry = `motors_setup_check`, or Back). Soft check failures stay in `instruct` with `hint` set. Every text has a `key` + `params` (frontend renders big friendly text per key; server `message` is the English fallback). `{joint}` = config nick, e.g. "Elbow".

**Method "chain" (arm already built, one cable at a time, parking ids 11..16)**
- `motors_setup_begin` first runs a 1M scan: if `ok` (all 6 unique & present) -> phase `done`, key `already_good` ("Good news: every motor already has its own number!"), no writes.
- Step k instruct: key `chain_step`, params `{k, prev_k: k-1}`. k=1: "Unplug the cable coming OUT of the first motor (the one plugged into the board). Leave the board cable in." k=2..5: "Plug back the cable you unplugged. Then unplug the cable coming out of the next motor (motor {k})." k=6: "Plug back the cable you unplugged. Now everything is plugged in." Schematic data `cable: {"reach": k, "unplug_after": k | null}` (chain positions; `unplug_after` null at k=6).
- `check` at step k (scan ids 0..252 at 1M, plus the sweep if `bauds`): let P = parked ids of steps < k.
  - any id in P not ok -> hint `parked_missing` "I lost a motor I already numbered. Is the cable you plugged back pushed in all the way?"; a collision on an id in P -> first time only hint `parked_glitch` (a noisy reply: check again), on the next consecutive check phase `error`, key `parked_collision` "Two motors answer to number {id}. Choose 'Loose motors' and number them one by one."
  - N = (ok ids not in P) + (collision ids not in P, each counting as 2).
  - N = 0 -> hint `none_new` "I can't hear a new motor. Is the cable pushed in all the way?" (after a manual check with `bauds` it adds "...and is the power on?").
  - N >= 2 -> hint `too_many` "I can hear {n} new motors. Unplug the cable coming out of motor {k}." (collision: "Several new motors share a number. Unplug the cable coming out of motor {k}.")
  - N = 1 (id x at baud b) -> `set_id(bus, x, 10+k, at_baud=b)` (also when x is already a correct joint id: it is still parked) -> `parked[10+k] = null`, `found = {"id":10+k,"from_id":x,"from_baud":b,"joint":null,"auto":false}`, phase `wiggle`, key `wiggle` "Wiggle the {joint} gently back and forth." (`expected_joint` = k is highlighted).
- Wiggle: the app polls `read_position(10+k)` every 100 ms (`run_exclusive`). Baseline = first sample; `delta` = max circular |pos - baseline| (ticks); `moving` = |pos - sample 300 ms ago| >= 12. When delta >= 120 -> if the movement (delta >= 12) started less than 8 s after the wiggle step opened: `parked[10+k] = expected_joint`, `found.joint` = it, `found.auto = true`, phase `found`, key `found` "That's the {joint}!" (event `motors` + success sound in UI; the UI auto-advances). After 8 s without detection the frame sets `hint` key `wiggle_help` "Nothing yet? Try the other joints one at a time. When the meter fills up, tap the joint you moved."; a movement that starts after that can be any joint, so it gives phase `found` with `found.joint = null`, `auto = false`, key `which_joint` "I felt it! Which joint did you move? Tap it." (no auto-advance; `next` refused with key `pick_joint` until `assign_joint`).
- `motors_setup_assign_joint {joint}` (phase wiggle or found): `parked[10+k] = joint`, phase `found`, `auto=false`. If another parked id already has that joint: ArmError "That joint is already motor {id}. Tap a different one or go Back."
- `motors_setup_next` (phase found): k<6 -> step k+1 `instruct`; k=6 -> same as `motors_setup_finish`.
- `motors_setup_back` / `motors_setup_next` / `motors_setup_assign_joint` wait (up to 15 s) for a running check / finish to land before acting, so they never race a scan of the old step. `back` is refused (key `finish_retry`) once the chain finish started renaming.
- `motors_setup_back`: from wiggle/found -> same step `instruct` (its parked entry is dropped from `parked`; the motor keeps id 10+k and is simply re-parked on the next check); from instruct at k>1 -> step k-1 `instruct` (drops `parked[10+k-1]`).
- `finish` (requires 6 parked with joints forming a permutation of 1..6, else ArmError "Finish all 6 motors first"): for each parked p -> joint j: if p is silent and j answers it was renamed by an earlier try (skipped); else require p single and j free (`id_taken`), Lock(p)=0, ID(p)=j, Lock(j)=1 (all unique, no collision possible); every motor already at 1M. Idempotent: a failure (`write_failed`, `bus_error`, `verify_failed`) leaves `finishing` set and the next `check` ("Try again") re-runs finish; verify `scan` ok -> controller `exit_motor_setup()`, calibration refresh, hello; phase `done`, key `done` "All 6 motors are numbered! Next: calibrate the {arm}." Verify failure -> phase `error`, key `verify_failed` + the scan summary.
**Method "loose" (new build, one motor connected at a time)**
- Step k: joint j = LOOSE_ORDER[k-1] (gripper first). Instruct key `loose_step` "Connect ONLY the {joint} motor to the board (one cable, nothing else)." `plug: {"joint": j}`.
- `check`: scan ids 0..252 at 1M; if nothing found and (`bauds` or the 1M scan was empty on a manual check) sweep `SWEEP_BAUDS`. 0 -> hint `none_new` ("I can't hear a motor. Is it plugged in and is the power on?"); >1 (or a collision) -> hint `too_many_loose` "I can hear {n} motors. Connect only the {joint} motor." Exactly one (id x, baud b) -> if x == j and b == 1M: no write (key `loose_already`); else `set_id(bus, x, j, at_baud=b)`; phase `found`, key `loose_found` "{joint} is now motor {j}!", `found = {"id": j, "from_id": x, "from_baud": b, "joint": j, "auto": true}`, `loose_done` += j.
- `next`: k<6 -> k+1; k=6 -> finish: runs `exit_motor_setup(missing_ok=True)` (reconnect; on the follower, if only some motors answer because the arm isn't assembled yet, it goes to NEEDS_SETUP with the scan as `setup_summary` instead of FAULT; the leader does the same and reconnects by itself once all six answer; a `motors_scan` with `ok:true` reconnects a NEEDS_SETUP follower), phase `done`, key `loose_done` "All 6 motors are numbered! Build the arm, plug everything in, then calibrate."
- `back`: to the previous step's instruct (redoing it just overwrites).

Errors (phase `error`, `error.key`): `write_failed` "The motor didn't accept its new number. Check the cable and try again.", `verify_failed`, `parked_collision`, `bus_error` "Lost contact with the board. Check the USB cable." The UI shows `Try again` (= check) and `Back`.

### WebSocket commands (all reply via `req`; refusals are `ok:false` with a friendly `error`)
| Command | Reply `data` | Notes |
|---|---|---|
| `{"cmd":"motors_scan","arm":"follower"\|"leader","bauds":false}` | ScanResult + `"arm"` | Default arm follower. `bauds:true` sweeps SWEEP_BAUDS (slow, ~8 s). Runs via `run_exclusive` (a MOVING/PLAYING/TELEOP follower is frozen first; nothing is written). Refused while a calibration wizard runs, and while a setup session runs on that arm ("Motor setup is running"). Stores the result as that arm's `setup_summary` if NEEDS_SETUP; `ok` + NEEDS_SETUP -> reconnect. |
| `{"cmd":"motors_setup_begin","arm":..,"method":"chain"\|"loose","fresh":false}` | `{"motors_setup": frame}` | Refused while a calibration wizard runs, with no Leader object ("No leader arm connected"), or while a session runs on the OTHER arm ("Motor setup is running on the leader"). Same arm+method already active -> returns it. A saved session for the same arm+method is resumed unless `fresh:true` (anything else saved is discarded). Calls `enter_motor_setup()`. |
| `{"cmd":"motors_setup_check","bauds":false}` | `{"motors_setup": frame, "busy": bool}` | Scan for the current step (phase instruct or error). While a check is already running -> `{"busy":true,...}` without scanning (the UI auto-rechecks every 1.5 s with `bauds:false`; the big Check button sends `bauds:true`). |
| `{"cmd":"motors_setup_assign_joint","joint":1..6}` | `{"motors_setup": frame}` | Chain only, phase wiggle/found. |
| `{"cmd":"motors_setup_next"}` | `{"motors_setup": frame}` | Phase found only. Last step = finish. |
| `{"cmd":"motors_setup_back"}` | `{"motors_setup": frame}` | |
| `{"cmd":"motors_setup_finish"}` | `{"motors_setup": frame, "scan": ScanResult}` | See finish rules per method. |
| `{"cmd":"motors_setup_cancel","discard":false}` | `{}` | Stops the session and the wiggle poller; `exit_motor_setup()` (the arm will usually be NEEDS_SETUP). Keeps the saved file (resumable) unless `discard:true` or phase is `done`. |
| `{"cmd":"motors_fix_baud","arm":..,"id":3,"baud":57600}` | `{"id":3,"baud":1000000,"scan":ScanResult}` | Refused while any session or calibration wizard runs. enter_motor_setup -> `set_baud` -> exit_motor_setup (reconnect). |
| `{"cmd":"sim_cable","arm":..,"connected_upto":0..6}` | `wiring()` | Simulator only (else ArmError "Simulator only"). Sets `loose=false`. Via `run_exclusive`. |
| `{"cmd":"sim_plug","arm":..,"joint":1..6\|null}` | `wiring()` | Simulator only. Sets `loose=true, plugged=joint`. |
| `{"cmd":"sim_wiggle","arm":..,"joint":1..6}` | `{}` | Simulator only. `sim_wiggle(slot=joint)`. |

### Server -> client additions
- State frame top-level keys (always present):
  - `"setup_summary"`: follower ScanResult | null (non-null only in NEEDS_SETUP). Leader: `leader.setup_summary`.
  - `"motors_setup"`: null, or
  ```json
  {"arm": "leader", "method": "chain", "step": 2, "total": 6,
   "phase": "instruct", "busy": false,
   "key": "chain_step", "params": {"k": 2, "prev_k": 1}, "message": "Plug back the cable ...",
   "hint": null,
   "error": null,
   "expected_joint": 2,
   "cable": {"reach": 2, "unplug_after": 2},
   "plug": null,
   "found": {"id": 12, "from_id": 1, "from_baud": 1000000, "joint": null, "auto": false},
   "parked": {"11": 1},
   "loose_done": [],
   "wiggle": {"id": 12, "moving": false, "delta": 3.2, "level": 0.03, "since_s": 2.1},
   "last_scan": {ScanResult} ,
   "done": null}
  ```
  `hint`/`error` = `{"key": str, "message": str, "params": {}}` or null. `expected_joint` = k (chain) / LOOSE_ORDER[k-1] (loose). `cable` only for chain, `plug` only for loose. `parked` keys are strings (JSON). `wiggle` non-null only in phase wiggle (`delta` in degrees, `level` = min(1, delta_ticks/120)). `done` = `{"ok": bool, "scan": ScanResult}` in phase done.
  - `"motors_setup_saved"`: null or `{"arm","method","step","total","parked_count"}` (a resumable session file, when no session is active).
  - `"sim_wiring"`: only when `sim`: `{"follower": wiring(), "leader": wiring() | null}`.
- Events: `{"kind":"motors","msg":"...","data":{"arm":..,"phase":..,"key":..}}` on found/done/error (UI: chime on found/done; no toast while the Motors tab is open).
- `hello.leader.connected` is false in NEEDS_SETUP/MOTOR_SETUP.

### Frontend (web/js/motors.js, contract with the shell)
- Tab `motors` (label "Motors", icon `#i-motors` in index.html sprite + `motor` in icons.js), after Calibrate: `ui.js` TABS, `index.html` tab button + `<div class="panel" id="mount-motors" data-panel="motors" hidden>`, `main.js` MODES. STATE_LABEL gains `NEEDS_SETUP: 'Needs setup'`, `MOTOR_SETUP: 'Motor setup'`; the leader chip handles both states.
- Banner (ui.js, lower priority than FAULT/DISCONNECTED of the follower): follower NEEDS_SETUP -> "Arm motors need numbering", leader NEEDS_SETUP -> "Leader motors need numbering"; button "Motors tab" -> `selectTab('motors')` + `ctx.motors?.showArm(arm)`. Non-blocking, hidden while the Motors tab is open.
- `ctx.motors = { showArm(arm) }` (motors.js) and `ctx.cal = { showArm(arm) }` (calibrate.js) so tabs can hand an arm over ("Next: Calibrate").
- `ctx.twin.highlightJoint(index | null)` (twin.js + null twin no-op): pulses that joint's links in its config colour; null clears.

### Maths tab (web/js/maths.js)
- Panel sizes: `layout.js` makes panel edges draggable. `edge()` sets `--<name>-user` on `<html>` and the class `<name>-sized` on `<body>` (`side`, `rail`, `dock`; `lab` and `deck` on the Maths tab); the stylesheets turn that into `--side-size`, `--rail-size`, `--dock-size` and `--lab-size` and own the limits (`--<name>-min`, `--<name>-max`). Use the `-size` variables for layout, never the defaults (`--side-w`, `--rail-w`, `--dock-h`). `split()` does the borders between the Maths instruments. Because the user can make a panel narrow in a large window, its content adapts with container queries (`side`, `insp`, `dock`, `lab`, `deck`, `hud`), not with the window width. Stored per browser in localStorage (`armlab.sideW`, `railW`, `dockH`, `mathsLeftW`, `mathsDeckH`, `mathsCols`, `mathsRows`).
- Tab `maths` (last tab) is a console, not a dock panel with pages: `maths.js` places the instruments of `maths-modules.js` in the dock (bottom slab), in its own left slab (`.lab` in `#app`), over the stage (dials) and inside the joint cards of `joints.js` (`strips().attach()` after every `hello` and `pair`, because those rebuild the cards). `css/maths.css` sets `--lab-l`, `--dock-h` and `--f-left` for `body[data-tab="maths"]`, so the camera frames what is left; the tab has a dock height of its own (`--deck-user`), the other tabs share one (`--dock-user`). `twin-maths.js` draws the 3D layers. The sums are pure functions in `kinematics.js` (masses and geometry parsed from the URDF) and `servo-model.js` (STS3215 data sheet), tested with node by `server/tests/test_maths_js.py`.
- The only command the tab itself sends is `pose` (Home / Ready / Rest, through `ensureArmed` like Drive). Joint bars and the handle use their existing paths; every other control only changes sums or drawings.
- Torque from current = 1.079 N.m/A x |`current_ma`|; power per motor = `volt` x (|`load`| x |`current_ma`| + 30 mA). Both are estimates. They assume that Present_Current is the current in the motor winding, not from the supply; holding still, `load` x `volt` / `current_ma` should then be about 4.4 ohm.
- Readings count as live only in RELAXED, HOLDING, MOVING, PLAYING, TELEOP, TEACH and CALIBRATING, and only for a joint with a `raw` and without `warn: "comm"`: in the other states the frame repeats the last values. `state.t` standing still means the arm's loop is busy (run_exclusive).
- IK settings live in `twin.js` (`setIkParams`), which keeps them inside `IK_STOPS` and the step count even: out of reach the solver flips between two poses, and an odd count would send the other one on every pointer event. They are not saved. `twin.ikSolve` only calculates; only dragging the handle sends `set_target`.
- `ctx.twin.addOverlay({group, update(pose, view), dispose})` draws on the selected arm in its base frame and returns a function that removes it (null without WebGL). `ctx.twin.setServoGlow([[hex, 0..1] x6] | null)` lights the motors.

### Implementation notes (backend, as built)
- `SimBus.write_log` entries record the **slot** that executed the write (equal to the id with the default seed). A write to a shared id logs one entry per slot.
- `Arm.set_setup_summary(res)` / `Leader.set_setup_summary(res)`: lock-only, store a fresh ScanResult while NEEDS_SETUP (used by `motors_scan`). Arm's NEEDS_SETUP event: kind `fault`, msg "Arm motors need numbering (Motors tab)", data `{"setup": true, "error": null}`. Leader's: kind `leader`, data `{"connected": false, "port": .., "error": null, "setup": true}`.
- `expected_joint` (chain) is k, unless joint k was already given to an earlier parked motor by an override; then it is the lowest joint not yet taken (so the wiggle auto-detect never assigns a joint twice).
- `motors_setup_begin` for the arm that already has a session but with the other method replaces that session (the arm stays in MOTOR_SETUP).
- Message keys used by the server (each has an English `message`; `params` as shown):
  - instruct: `chain_step` `{k, prev_k}` (message varies for k=1 / k=6), `loose_step` `{joint, j}`;
  - hints: `none_new`, `none_new_power` (manual check with `bauds`), `none_new_loose`, `too_many` `{n, k}`, `too_many_shared` `{k}` (a collision among the new motors), `too_many_loose` `{n, joint}`, `loose_wrong_motor` `{id, joint}` (loose: the plugged motor already got another joint's number in this session), `parked_missing`, `parked_glitch`, `too_many_ok` / `none_ok` / `id_taken` `{id}` (the motor changed between the scan and the write: just check again), `wiggle_help`;
  - wiggle / found: `wiggle` `{joint}`, `found` `{joint}` (auto), `which_joint` (moved after the help hint: tap a joint), `pick_joint` (MotorSetupError from `next`), `assigned` `{joint}` (tapped), `loose_found` / `loose_already` `{joint, j}`;
  - done: `already_good`, `done` `{arm}`, `loose_done`;
  - errors (`error.key`): `write_failed`, `verify_failed` `{summary}`, `parked_collision` `{id}`, `bus_error`, `finish_retry` (resumed mid-finish), `too_many_ok` / `id_taken` `{id}` (from finish).
- `MotorSetupError` (with `.key`) is also a valid `ok:false` reply source (e.g. `assign_joint` -> "That joint is already motor 13. Tap a different one or go Back.").

## Board detection & hot-plug

The app no longer resolves ports once at startup. A **board watcher** (asyncio task in `app.py`, every ~1 s) lists serial ports (`serial.tools.list_ports.comports()` filtered by `usb_vids`; listing never opens a port, and a port already owned by the follower or leader is never opened by the watcher) and reacts to boards appearing / disappearing. The app works when started with zero, one or two boards, in any plug/unplug order. Supersedes "Port identification" rule 4 (blind fallback by device order) and the one-shot resolution in `make_bus`.

### Config
- `"known_boards": {"<USB serial>": "follower" | "leader" | "ignore"}` (top level, upper-case serials). On load, the old `follower.usb_serial` / `leader.usb_serial` are migrated into it (and kept in place for compatibility). Roles found by voltage or set by the user are written here (atomically), so a board keeps its role.
- Explicit ports (`--port`, `--leader`, non-"auto" `follower.port` / `leader.port`) still pin that role to that port name.

### Role identification (each newly seen board, in order)
1. `known_boards[usb_serial]` -> `how: "known"` (or `"manual"` if the user set it in this run via `set_board_role`).
2. **Voltage probe** (fresh open at 1 Mbaud, read-only: only reads Present_Voltage addr 62 from ids 1..6, several tries each; with duplicate ids any reply with a valid checksum counts; broadcast-ping reply ids are also tried). Median volts < 8.0 -> `"leader"`, >= 8.0 -> `"follower"`; `how: "voltage"`; remembered in `known_boards`. The port is closed again before the controller opens it fresh.
3. No motor answers (no motor power) -> role `"unknown"`. If exactly one unknown board exists and one role is free, it provisionally takes that role with `how: "fallback"` (not remembered; re-probed when it is re-plugged). A board proven to be that role (known / voltage / manual) that shows up later takes the role from the fallback board (which is let go without any write and may then fall back to the other free role). A fallback controller that finds no motor raises no alarm (the UI shows the chip grey: "no motor power").
- Unidentified boards are re-probed with back-off: 3 s, 6 s, 12 s ... up to 60 s (re-plugging starts over), so a non-arm device on the same USB chip is not opened every few seconds.
- Up to two boards per role, one per pair (see "Pairs"). A **third** board of a role gets `role` = the claimed role with `how: "conflict"` and is not connected.
- `role: "ignore"` boards are listed but never opened.

### Arm states
- Follower `state` gains `"ABSENT"`: no follower board plugged in (not an error; the UI shows "Follower · not plugged in" in grey). All motion commands are refused with ArmError "Plug in the follower arm"; `freeze`/`relax`/`stop`/`teleop_stop` are quiet no-ops. Teleop / tricks / teach end cleanly when the follower board leaves (teleop reason `"unplugged"`).
- `leader.state` gains `"ABSENT"` (leader enabled but no leader board plugged in). `"NONE"` now only means the leader is disabled (`--no-leader` / `leader.enabled: false`).
- A leader leaving during teleop: the follower holds (stale) as for any leader loss; teleop does not end.
- On disappearance the controller's bus is closed cleanly (no writes). On (re)appearance on the same or another COM number the controller gets a NEW bus object and connects from scratch.
- Serial exceptions always close the port object; every reconnect opens a fresh one.
- Pulling the cable usually makes the controller fault (serial error / no reply) up to ~1 s before the watcher sees the port go. Such events (`fault` with an error, `teleop` ended with reason `"fault"`, `leader` with `connected:false` and an error) are held for 1.5 s while the watcher re-lists the ports at once: if the board left, they are dropped (the teleop event is sent with reason `"unplugged"`) and only the grey `board`/`left` event is sent; otherwise they are sent as before.
- A calibration wizard whose arm is unplugged stops (event `cal_step` with `step: null`). If "Set middle" had already written EEPROM, the backup is put back automatically when that same board (USB serial) is plugged in again (event `saved` "Calibration was interrupted: restored the previous values"; if that fails, an `alarm` event asks for Revert).

### Duplicate-ID detection on connect (both arms)
If not all of ids 1..6 answer a normal ping, connect runs a dedicated duplicate check before the scan: ~5 raw pings / reads of id 1 (and ids 2..6 once). Garbled / partial / bad-checksum bytes on id 1 in any try, or id 1 answering intermittently while ids 2..6 are silent -> state `"NEEDS_SETUP"`, `setup_summary.duplicates = [1]`, `key "duplicates"`, summary "Several motors share number 1 ...". The FAULT retry (both arms, ~2 s) re-runs the full check at least every 10 s and always after the board was re-plugged.

### State frame additions (every `state` frame, and in `hello`)
```json
"boards": [{"port": "COM16", "usb_serial": "5B90151232", "role": "leader",
            "how": "known", "volt": 5.0, "present": true}]
```
- `role`: `"follower" | "leader" | "ignore" | "unknown"`. `how`: `"known" | "voltage" | "manual" | "fallback" | "conflict" | "unknown"`. `volt`: float volts from the probe (or the live arm), or null. `present`: false for a remembered board that left (listed for a short while / until replaced); the UI may hide non-present boards.
- In sim the boards are `SIMF` (follower, 12.2 V) and `SIML` (leader, 5.0 V) with ports `SIM` / `SIM-LEADER`.

### Events
- `{"type":"event","kind":"board","msg":"Leader arm plugged in" | "Follower arm unplugged" | ...,"data":{"event":"arrived"|"left","port":"COM16","role":"leader"|"follower"|"unknown"|"ignore"}}`. `hello` is re-sent to every client after a board is connected or removed.

### WebSocket commands
| Command | Reply `data` | Notes |
|---|---|---|
| `{"cmd":"set_board_role","usb_serial":"5B90151232","role":"follower"\|"leader"\|"ignore"}` | `{"boards":[...]}` | Persisted in `known_boards`, applied live: the board takes that role (`how:"manual"`); a board that held that role before becomes `"unknown"` / the other free role. Refused while a calibration wizard or motor setup runs. `usb_serial` may also be a port name for a board without a serial. |
| `{"cmd":"swap_arms"}` | `{"boards":[...]}` | Convenience: swaps the roles of the follower and leader boards via `set_board_role`. Works in sim too. |
| `{"cmd":"sim_usb","arm":"follower"\|"leader","plugged":bool}` | `{"boards":[...]}` | Simulator only: makes the fake port list report / drop that sim board. |
- `reconnect` on an ABSENT arm: re-runs detection (no error if the board is still missing; the state stays ABSENT).

### CLI
- `--sim-arms follower,leader | leader | follower | none` (default both): which sim boards are plugged in at start. Sim boards go through the same watcher + voltage detection (with `known_boards` empty in sim; sim never writes config.json roles).

### Implementation notes (backend, as built)
- `server/ports.py`: `AbsentBus(port=None, sim=False)` (placeholder bus of a controller with no board; every bus call raises OSError, `absent = True`), `is_absent(bus)`, `board_key(port_obj)`, `migrate_known_boards(cfg) -> changed`, `probe_volts(bus)`, `role_from_volts(volts) -> (role|None, median)`, `probe_role(bus)` (open, read-only voltage reads incl. packets salvaged from colliding replies and broadcast-ping ids, close), `LEADER_MAX_VOLT = 8.0`.
- `Arm(AbsentBus())` starts in ABSENT. `Arm.attach(bus)` (= `switch_bus`), `Arm.detach(relax=False)` (teleop ends with reason `"unplugged"`, playback/jog cancelled, bus closed, ABSENT). `Arm.auto_retry` (FAULT retry every 2 s, no repeated events), `Arm.expect_role` / `Leader.expect_role`: set for a `fallback` board; connect reads Present_Voltage of every motor BEFORE any write and, on the other arm's voltage, sets `wrong_role` and fails quietly (FAULT, no event, no retry); the watcher then re-assigns the board (`how: "voltage"`). A fallback board whose voltage matches is upgraded to `how: "voltage"` and remembered.
- Serial exceptions close the bus object in both controllers (`FeetechBus.close()` -> `ser = None`), so the next connect opens a new handle.
- `Leader.mark_absent()`: after the watcher stopped a departed leader; `frame()` is None, so a follower in TELEOP holds. A newly attached leader replaces `arm.leader` of a follower still in TELEOP.
- App: the watcher only runs when a port lister exists (`main()` real mode, or sim). `ArmLab(..., list_ports=callable, pins={port: role}, sim_arms={"follower": bool, "leader": bool}, sim_opts={...})`. Boards that left stay listed with `present: false` for 30 s. Unidentified boards are re-probed with back-off (3 s doubling to 60 s). A failed `known_boards` write to config.json is retried on the next watcher pass. While ABSENT the follower's joints carry `offset`/`temp`/`load`/`volt`/`current_ma` = null (no stale readings). In sim, roles found by voltage are kept in memory only.

## Virtual arms

In the normal app (not `--sim`) the follower and / or leader of a pair can be a **virtual arm**: a `SimBus` attached in the place of a real board, chosen with Real | Virtual in the Arms popover.

- A virtual arm is an entry of `ArmLab.boards` with `virtual: True`, port `ARMLAB` / `ARMLAB-B` (follower) or `VIRTUAL-LEADER-A` / `-B`, and no USB serial, so its key is `PORT:...`. Nothing about it is saved, except the calibration a program gave a follower (see "Programs"). It is made new each time it is chosen, never leaves by itself, and is gone after a restart. "Virtual" is read from the attached board (`_is_virtual(role, pair)`), never from `bus.is_sim`.
- `{"cmd":"virtual_arm","arm":"follower"|"leader","on":bool}` (pair: the client's, or `"pair"`) -> `{"boards":[...]}`. It does not hold up the client's later messages (FREEZE). Refused with `--sim`, with the leader turned off, during a wizard / motor setup / restore, while that arm is connecting, and, for `on`, while the real follower's motors are on ("Relax the follower first"; checked on the controller thread, in `Arm.detach(only_if_limp=True)`).
- Choosing Virtual sets the real board **aside** (and any other unattached board of that role that is plugged in): listed, never opened. It is used again after `on: false`, `set_board_role`, a re-plug, or when another real board has replaced that virtual arm.
- **Takeover:** a real board with a known role treats a place held by a virtual arm as free. The virtual arm is removed, and teleop, tricks and idling end with it. A board whose role is only a guess never replaces one. The `board` event then says "...plugged in: it replaces the virtual one".
- **`Arm.motion_block`:** a real follower that replaces a virtual one (takeover, `on: false` or `set_board_role`) refuses everything that would move, power or release it for teaching (`jog`, `set_target`, `play`, `pose`, `arm`, `teleop_start`, `rec_start`, `teach_start`, `idle_start`, auto-idle), also when its motors are already on: a key, stick or drag meant for the virtual arm may still be held. `freeze`, `stop`, `relax` and a zero jog always work. Only `{"cmd":"arm","unlock":true}` ends it; the page sends `unlock` from the ARM button alone, and only once it has shown the block. Unplugging the arm or moving it to the other pair does not end it (`state.motion_block` is null while no follower is there).
- Replacing a leader, in either direction, ends teleop before the new one is attached.
- `{"cmd":"virtual_leader_pose","pose":[6]}` (leader user units, null = leave that joint) moves a virtual leader at 90 deg/s (`SimBus.move_by_hand`), within its limits. It has no drift. Nothing is written to a register, so L1 holds; a real leader refuses it.
- Refused for a virtual arm: `cal_begin`, `cal_revert`, `cal_export`, `motors_scan`, `motors_setup_begin`, `motors_fix_baud`, File > Back up / Restore calibration, `swap_arms`, `set_board_role` on the virtual board. Closing never asks about one.
- Frames: `state` and `hello` gain `"virtual": bool` (the follower); `state` gains `"motion_block": str|null`; `boards[i]` gains `"virtual"` and `"aside"` (bool), and `how` can be `"virtual"` or `"aside"`. `sim` is still the `--sim` flag; `leader.sim` is true for any simulated leader.

## Programs

Another Python program on this computer can drive a **virtual follower** as if it were a real arm on a serial port. Not with `--sim`. A real arm can never be reached this way.

### Ownership
- The arm has one owner: ArmLab, or the program whose port is open. `ArmLab.program_open` (under `_poll_lock`) detaches the `Arm` controller, which is then ABSENT and has no bus. The board stays attached. So nothing that is still queued in the controller meets the program's motors, and nothing of the program meets a bus the controller gets later.
- `PairState.program_bus` is the `ProgramBus` while a program has it. After the port is closed the arm keeps moving to its last goal; after `PROGRAM_BACK_S` (2 s), once it stands still (at most `PROGRAM_MOVING_S`), `_take_back` repairs the motors (`ProgramBus.end_program`: IDs, baud, mode, Lock, limits that are not usable, a half-powered arm; the pose stays) and attaches the controller. Opening the port again before that keeps the program's registers.
- A program starts with the registers of freshly powered motors (speed, acceleration, torque limit), with the pose and torque the arm had. Except a gripped gripper: it stays gripped and the program cannot move, relax or re-home it (`ProgramBus.hold`, see "Grip").
- While a program has the arm, motion commands fail with `PROGRAM_DRIVES` (`Arm.absent_why`), and FREEZE, relax, jog and recheck do nothing to it. `POST /api/update` is refused while one is connected.
- A real follower that would replace a virtual one that a program has is set **aside** instead (listed, never opened), so the program can open its port. Without a program the takeover rule of "Virtual arms" is unchanged.
- Calibration (registers 9, 11, 31): a new virtual follower gets what is in `calibration/virtual/follower_a.json` (LeRobot's format), else that of the real follower it was chosen instead of, else the simulator's. The file is written when a program has finished, if every joint has a usable range.

### Frames and commands
- `state` and `hello` gain `"program": {"port":"ARMLAB","driving":bool,"connected":bool,"allowed":bool} | null` (null: the follower is not virtual). `driving`: a program has the arm; `connected`: its port is open now. While driving, `state` is `"ABSENT"`, but `joints` and `torque` are read from the motors. `arms[i]` gains `"program": bool` and has `present: true` and its joints. `hello` gains `"port_wheel"`: the path of the armlab_port wheel.
- `{"cmd":"program_disconnect"}`: cuts the program off at once, gives ArmLab the arm, and refuses programs (`allowed: false`) until `{"cmd":"program_allow"}` or until Virtual is chosen again.
- Event `program`, data `{"driving": bool}`.

### The port (`server/virtual_port.py` <-> `armlab_port/_serial.py`)
- TCP on 127.0.0.1 only, any free port. `~/.armlab/port.json` (`ARMLAB_PORT_FILE`): `{"tcp", "secret", "ports": ["ARMLAB"], "paused": []}`, removed at shutdown by the ArmLab that wrote it and checked every second (a write fails while a program reads the file; another running ArmLab that offers an arm keeps it). Ports in `paused` refuse programs (`allowed: false`) but stay listed: otherwise a program that looks for an arm by USB ID would find a real one instead, right after the user stopped it.
- The program first sends one line, `ARMLAB-PORT/1 <secret> LIST` or `ARMLAB-PORT/1 <secret> OPEN <port name> <baud>`, at most 200 bytes within 1 s. The answer is `OK [names]` or `NO <reason>`, with a newline. Anything else is closed without an answer, from the first wrong byte on.
- After `OPEN`: to ArmLab frames `"D" <length, 2 bytes big endian> <bytes>` or `"B" 0x0004 <baud, 4 bytes>`; to the program the motors' bytes as they are. A closed connection is an unplugged cable. A program that closes sends everything first and waits until ArmLab hangs up; by then the port is free again.
- Both ends keep to the speed of the line: `write()` in the program takes as long as on a real port, so it does not run seconds ahead of the arm, and the server also gives up the processor at least half of the time (`Pace`), so a program that floods the port does not hold up a real arm in the same process. Replies that a program does not read are dropped when 64 KB are waiting. Measured on a slow Intel Mac: a program that writes 2000 packets/s without a pause is now and then up to 0.35 s ahead; a request and its reply take 0.3 ms.

### `server/program_bus.py`: `class ProgramBus(SimBus)`
- `wire_packet(session, body)` answers PING (also broadcast), READ, WRITE, REG_WRITE, ACTION, SYNC_READ and SYNC_WRITE. `bus.session` is the only gate and is checked under `bus.lock` for every packet: ending a session means setting it to None under the lock, then closing the socket.
- `bus.lock` covers register access only. Never hold it while sending, sleeping, waiting for an `Arm` command or taking `Arm._lock`.
- Only here, as on a real arm: Torque_Enable 128, goals outside the soft range (the limit registers still count), EEPROM values while Lock is 1.
- An acknowledged write is acted on before the next packet. Motion packets without a reply follow the 1 ms rule of `SimBus`; packets without motion registers do not count there.
- A goal written while the torque is off counts when it comes on, however long that takes; without one the joint stays put. Not measured on a real motor.
- While a program has the arm, Acceleration shapes the motion (100 steps/s^2 per unit), the gripper has its measured speed, and limp joints 2-4 (torque 0) sink to the rest pose. Operating modes other than 0 keep still.

## Scripts

A **script** is a Python program on this computer that drives an arm through ArmLab itself, over the same `/ws` as the page (docs/PYTHON.md "Drive the arm through ArmLab"). Unlike a program on the virtual port ("Programs") it reaches real arms too, through all of ArmLab's limits, and a person's FREEZE outranks it.

### Who is a script
- A `/ws` client whose handshake has **no Origin header**: browsers always send one, so it is not ArmLab's page (`origin_allowed` lets it in, as before). `/ws?role=hb` without Origin is still only the heartbeat socket. The desktop build's smoke test fails if the window's own page counts as a script.
- `?name=` names it (at most 40 printable characters, else `"script"`); `?pair=B` and `select_pair` work as for the page. Every client gets an `id` (1, 2, ...). `?role=script` may be sent and means nothing more.
- A script may send only `hb`, `jog`, `set_target`, `ik_target`, `play`, `pose`, `stop`, `freeze`, `relax`, `arm`, `speed`, `select_pair` and `cal_read`, and only for the pair it is on (a `"pair"` field naming the other one is refused). Anything else: `{"type":"reply","req":n,"ok":false,"code":"not_for_scripts","error":"..."}` (sent also without `req`, like other errors). A script's `arm` never sends `unlock`: only the ARM button ends `motion_block`.
- Everything else about these commands is as for the page (auto-arm, limits, speed, events, `hello`, `state` frames).

### The latch (`script_hold`, per pair; invariant 17)
- **Set** only while at least one script is connected to that pair, when:
  - a page client (with Origin) sends `freeze`, `relax` or `stop` for that pair; `freeze` with `"all"` sets it on every pair that has a script. It is set before the stop is sent to the controller;
  - the desktop app freezes every arm itself (`ArmLab.freeze_all`: its Arm menu's Freeze all, a page that crashed or reloads, closing): every pair that has a script;
  - the follower faults or leaves: its state becomes `FAULT`, `DISCONNECTED` or `ABSENT` from any other state (seen by the broadcast loop, also while a program takes the virtual arm);
  - the page disconnects a script of that pair (`script_disconnect`).
  A script's own `freeze`, `stop` or `relax` never sets it.
- **While set:** the scripts of that pair get `jog`, `set_target`, `ik_target`, `play`, `pose` and `arm` refused with `{"type":"reply","req":n,"ok":false,"code":"script_hold","error":"Frozen in ArmLab: click Resume scripts"}` (no reply without `req`: jogs come 10 times a second). Their jogs are zeroed the moment it is set. `hb`, `stop`, `freeze`, `relax`, `speed`, `cal_read` and `select_pair` still work. The page is not held.
- The refusal is checked twice: when the message arrives and, through a `guard` passed to `Arm.set_target / play / play_recording / arm / ensure_armed`, on the controller thread right before the command runs. A script command already on its way when the stop comes is either run before the stop (which then stops it) or refused. The guard also refuses every command of a script the page disconnected (`Client.cut`), even after the latch cleared because it was the last script there.
- **Cleared** only by `{"cmd":"script_resume"}` from a page client (that pair; reply `{"hold": false}`), or by itself when the last script on that pair disconnects or moves to the other pair with `select_pair`.
- Every change is sent to every client: `{"type":"event","kind":"script","msg":"Scripts paused: FREEZE in ArmLab"|"Scripts may move the arm again","data":{"hold":bool,"pair":"A"|"B"}}`.

### Frames and page commands
- `hello` and every `state` frame gain `"scripts": [{"id": 3, "name": "face_follow", "pair": "A", "jogging": false}]` (every connected script, any pair, in id order) and `"script_hold": bool` (the frame's pair).
- `{"cmd":"script_disconnect","id":n}` (page only): sets that script's pair's latch, takes it out of the list at once, ignores anything more it sends and closes its socket with code **4001** without waiting for the close (a program that does not read can take ~20 s to answer it, and the page's FREEZE comes right behind on the same socket). If the scripts were not paused already and the arm is `MOVING` or `PLAYING`, it stops as with `stop` (holds where it is): a slow `set_target` or a looping trick of that script does not go on without it. Reply `{"id": n}`; an unknown id is refused ("That script is not connected any more"). If it was the last script on its pair, the latch then clears by itself.
- `{"cmd":"script_resume"}` (page only): see above.
- Page (web/js/scripts.js): a top-bar badge "SCRIPT <name>" ("<n> scripts" for more) while any script is connected; amber while this pair is held. Clicking it lists the scripts, each with Disconnect. While `script_hold` and a script is on this pair: the amber banner "Scripts paused" with **Resume scripts** (after the fault / motor-setup / motion_block banners). A toast when a script connects or goes.

### `~/.armlab/server.json` (`server/server_file.py`)
- `{"http": <port>, "pid": <process id>, "version": "<ArmLab version or dev>"}`, so a script finds the web server. The environment variable `ARMLAB_SERVER_FILE` moves it (the test suite and a desktop app with its own data folder use that).
- Written by `ArmLab._announce` once the web server listens (`ArmLab.http_server`, the `uvicorn.Server` that `main()` and `runner.ServerHandle` set; an ArmLab built without one, as in most tests, never writes it). Written atomically. Rewritten if it goes missing while ArmLab runs (another ArmLab that had replaced it stopped and removed its own), checked every 2 s.
- Removed at shutdown only while it still holds this process's `pid` and port: the last ArmLab started owns it.

## Pairs (two leaders + two followers)

Up to two leader -> follower **pairs**, `"A"` and `"B"`, run side by side: leader A drives follower A, leader B drives follower B. Everything above describes ONE pair and is unchanged for it; with two boards the app behaves exactly as before (they are pair A).

### Server model (`server/app.py`)
- `PairState` holds everything that used to be singular: `arm`, `leader`, `port`, `follower_info`, `leader_info`, both calibrations, the calibration-wizard state, the motor-setup session, the idle state. `ArmLab.pairs = {"A": PairState, "B": PairState}`; pair B's `Arm(AbsentBus())` exists from the start (ABSENT).
- `ArmLab.arm`, `.leader`, `.cal_step`, `.ms`, ... (`PAIR_ATTRS`) are descriptors that resolve to the pair of the **current context** (`_CUR_PAIR`, a contextvar, default `"A"`). `_handle` sets it per command; `with self._as(pid):` sets it in the watcher. Tasks and `to_thread` calls inherit the context they were created in.
- Shared: clients, config, tricks, `known`, `board_pairs`, `boards`, the watcher, the broadcast loop. The heartbeat (`hb`, both sockets) feeds every arm.
- Storage: pair A uses the folders/files above unchanged. Pair B: `calibration/b/`, `calibration/b/leader/`, `calibration/b/motor_setup.json`, exports `lerobot_so101_follower_b.json` / `lerobot_so101_leader_b.json` (sim: under `calibration/sim/`).
- A calibration wizard or motor setup on one pair does not block the other pair.

### Which pair a client talks to
- Each websocket client has a pair (default `"A"`): `/ws?pair=B` at connect, or `{"cmd":"select_pair","pair":"A"|"B"}` (reply `{"pair"}`, and that pair's `hello` is sent). The page switches live with `select_pair` (no reload), remembers its pair in `localStorage["armlab.pair"]` and reconnects with `?pair=` of the pair selected at that moment.
- Every command runs in the client's pair. A command may carry `"pair":"A"|"B"` to address the other pair (not for `set_board_role` / `sim_usb`, where `pair` is an argument).
- `hello` and `state` are **that pair's** frames, in the single-pair shape, plus:
  - `"pair": "A"|"B"`,
  - `"pairs": [{"id":"A","follower":"HOLDING","leader":"LIVE","teleop":false,"playing":null,"idle":false,"boards":2}, ...]` (short status of both; `boards` = present attached boards),
  - `"arms": [{"pair":"A","present":true,"state":"HOLDING","torque":true,"joints":[6 numbers]|null,"leader":{"state","joints":[6]}|null,"teleop":false,"playing":null,"idle":false}, ...]` (live pose of EVERY pair in user units; `present` false / `joints` null = no follower board; the page draws all of them),
  - `boards[i].pair`: `"A" | "B" | null` (the pair it is in, or remembered for; null for unknown / ignored boards).
- Events of a pair's controllers, wizard and motor setup go only to the clients on that pair. `board` events, trick-library `saved` events and `record` events (a recording could not be saved) go to everyone. `board` events carry `data.pair` and say "Follower arm B plugged in" for pair B.

### Board assignment
- Role detection is unchanged (known serial, else motor voltage, else the single-unknown guess, which only ever fills pair A; pins `--port` / `--leader` are pair A).
- Config `"board_pairs": {"<USB serial>": "A"|"B"}` remembers each board's pair (written like `known_boards`, retried the same way). A board with a remembered pair takes that pair when its slot is free; a board without one takes the first free pair (A, then B) and is remembered. So the two boards of an existing setup stay pair A and a second set becomes pair B, in any plug order afterwards.
- `set_board_role` gains optional `"pair"`: the board takes that role in that pair; a board already there swaps into the place the moved board had (role and pair), or the free role of that pair, or the same role of the other pair. `swap_arms` swaps follower and leader inside the client's pair. Both are refused only while a wizard / motor setup runs on an affected pair.
- Simulator: boards `SIMF2` (`SIM-2`, 12.2 V) and `SIML2` (`SIM-LEADER-2`, 5.0 V) are pair B. `--sim-arms` accepts `follower2`, `leader2`, `all`; `sim_usb` takes `"pair":"B"`.

### Frontend
- All present followers are drawn in the 3D view in one row (A left, B right; `twin.setArms(state.arms, pair)`). The selected arm is the full-colour one; clicking another arm (`twin.onPick`) or its pill in the stage overlay `#armTabs` ("Arm A · Holding", shown with two or more arms; a pulsing dot marks teleop / playing / idling) calls `ctx.selectPair(pair)`: `select_pair`, then the store emits `'pair'` (state is null until the new pair's first frame) and `'hello'`. No reload.
- With nothing plugged into the selected pair and a follower in the other for ~2.5 s, the page switches by itself (unless the user picked that pair by hand in this page).
- Arms popover: a "Pair A / Pair B" select per board (when a second pair exists) and sim switches for all four sim boards.

## Idle animations

Gentle looping moves an arm can be left doing.
- Tricks with `"idle": true` (built-ins `idle_breathe`, `idle_look`, `idle_sway`, `idle_curious`, `idle_sleepy`, `idle_fidget`; `validate_trick` keeps the flag). The Tricks tab shows them in an "Idle" group, not in the normal grid.
- An idle trick's keyframes are a **cycle**: the last pose goes straight to the first, and keyframe 0's `t` is the time that takes. Do not author a return to the ready pose. Keyframe 0 must be complete (5 joints and `grip`, no nulls). For `"interp": "linear"` the closing segment is linear too.
- `Arm.play(keyframes, name, interp, loop=False, guard=None, gentle=False)`: with `loop=True` the `Player` does one eased lead-in and then runs the cycle without a seam until something stops it; no `trick_done` is emitted, `progress` is 0 in the lead-in and 0..1 per cycle, and a new `speed` applies at once. `gentle` (all idling, loop and shuffle): the lead-in is at most 45 deg/s and at least 1 s, and a one-shot linear trick slows to rest at its end. `playing` gains `"loop": bool`. Everything that ends playback ends the loop.
- `{"cmd":"idle_start","name":"<trick id>"}` loops that trick; `{"cmd":"idle_start"}` (or `"name":"shuffle"`) plays idle tricks one after another at random (never the same twice in a row), each starting from where the last one ended. Reply `{"idle":{"name","mode":"loop"|"shuffle"}}`. It arms a relaxed arm like `play`; refused during a calibration wizard or motor setup.
- State frame: `"idle": {"name","mode"} | null` and `"idle_after_s": float`.
- Idling ends on `stop`, `freeze`, `relax`, `arm`, `set_target`, `pose`, `play`, a non-zero `jog`, `teleop_start`, `rec_start`, `teach_start`, `cal_begin`, motor setup, `reconnect`, a fault or a safety freeze. The `trick_done` between two shuffled idle tricks is not sent to clients.
- Auto-idle: `{"cmd":"idle_auto","seconds":N}` (0 = off, max 3600) sets config `idle_after_s` (saved to config.json, both pairs). A pair whose follower is `HOLDING` with torque on and has had no command for that long starts a shuffle. It never switches the motors on by itself and never starts during a wizard / motor setup, nor while a recording waits or runs, nor behind the update dialog, which covers FREEZE: while that is open the page sends `POST /api/update/open` every 10 s, and each one holds auto-idle off for 75 s on every pair.
- `POST /api/update` ("Update now") ends the idle animations of every pair first. A trick or teleop still refuses it (409).
- Idle tricks obey the same soft-range clamp and speed limits as every trick.
- `{"cmd":"freeze","all":true}` freezes the follower of EVERY pair and ends their idle animations (the page's FREEZE button, Space and the gamepad send this); without `all` only the client's pair.
- After `select_pair`, non-zero `jog` messages from that client are ignored until it sends a zero jog or 0.6 s pass, so a key or stick still held from the old arm never moves the new one.
- `_assign` remembers the pair a board actually got whenever it differs from the remembered one, so two boards never keep the same remembered pair.

## Recorded movements

Press Record, move the arm with anything, press Stop: a movement that can be repeated exactly. `server/recorder.py` decides when a take starts and what it keeps (pure logic), `Arm` feeds it once per control cycle, `app.py` saves it, `tricks.TrackPlayer` repeats it. The page: the Teach tab (`web/js/teach.js`) is the recorder and the list of the user's movements; `web/js/record.js` has the C key and the REC chip that shows over the 3D view on the other tabs.

**What is recorded:** the goals sent to the motors (`goal_sent`, after every limit, before the stall assist; the assist acts live on replay), one row per control cycle with its time, whoever commands them: sliders, 3D handle, jogs, leader, tricks. A gripped gripper records where its jaws are, not its grip goal (replayed without the grip's torque limit, that goal would squeeze at full strength). Sending the same goals again gives the same movement; repeating measured positions would add the motors' lag and sag a second time.

**Start:** the first measured movement. A joint counts as moving when it is `MOVE_TICKS` (5) from where it was at most 2 s ago, in the direction its goal moved by at least `CMD_TICKS` (6), two cycles in a row. The goal half rejects reading noise, sag and pushes. The take then begins 0.1 s before that command did, so the motors' reaction time is not cut off. **By hand** (state `TEACH`, the Teach tab's "Move by hand"): the goals are the measured positions (clamped to the soft range), so a joint counts as moving once it is `HAND_TICKS` (34, 3 deg) from where it was at most `HAND_WINDOW_S` (0.5 s) ago. Slow sinking and reading noise do not reach that. Not counted while waiting: a relaxed arm (`RELAXED`) pushed by hand, joints being eased into their range after arming, the leader catch-up, and a trick or pose (Home pressed after Record sets the start pose), nor the joints settling after those two (until still for 0.2 s, 0.5 s at most).
The 5 ticks were chosen without a real arm (the simulator has no noise, and sag only with `servo_model`, which tests use). A joint the stall assist frees does not start a take either: its goal did not move.

**End:** `rec_stop`, `freeze`, `relax`, calibration or motor setup, a fault, unplugging, `reconnect`, a computer that slept, closing the app, or 5 min (`MAX_S`, `MAX_FRAMES`). Every take that started is saved. `stop`, the jog watchdog, teleop ending and a page that goes away do not end it. `teach_start` (Move by hand) and arming again do not end it either. While waiting, the same things cancel it, except `relax` and `teach_start` (pose the arm first) and the limit.

**File:** `tricks/user/<id>.json`, written row by row (one big `json.dumps` would hold up the control loops):
```json
{"kind":"recording","id":"movement_20261208_143012","name":"Movement 3","icon":"film","desc":"","builtin":false,
 "created":"2026-12-08T14:30:12","duration":12.42,"cal":[[min,max,offset], ...6],"serial":"5C94086722",
 "frames":[[0.0,12.34,-40.1,55.0,10.02,0.0,8.5], ...]}
```
A row is `[seconds, 5 joint degrees, grip %]` (2..15000 rows, time rising from 0). `cal` and `serial`: the follower it was recorded on. Older versions of ArmLab skip these files.

**Library:** `hello.tricks`, `saved.tricks` and `/api/config` carry a recording without `frames`, but with `preview`: up to 64 points in keyframe form. The server keeps all rows in memory (`ArmLab.rec_frames`), so playing never waits for the disk. `ArmLab.full_trick` puts them together again (export).

**Playback** (`Arm.play_recording(rows, name, loop)`): `TrackPlayer.phase` goes `"lead"` (a speed-limited move to the first row) -> `"settle"` (0.3 s there, longer for a slow gripper) -> `"track"` (the rows in recorded time). With `loop`: `"end"` (the last row for 0.3 s) -> `"lead"` ... until something stops it, without `trick_done`.
- `track` has no `speed_pct` scaling, no gripper floor (`gripper_min_pct_tricks`) and no gripper sync. The soft-range clamp and the top speed (`max_joint_speed_dps`, `max_gripper_speed_pps`) still hold, so a movement from another arm may be flattened, never unsafe.
- `lead` follows `speed_pct`, also when it changes on the way.
- With a fixed cycle time the goals are the recorded ones to the tick (`server/tests/test_record_motion.py`). The physical path can still differ with the load or the supply voltage.
- One exception: a `stop` or the jog watchdog inside a take makes the goals jump back to where the arm was. Replay makes that jump at top speed, so a joint that lagged far behind may briefly go further than it did, before it ends at the same place.

| Command | Reply `data` | Notes |
|---|---|---|
| `{"cmd":"rec_start"}` | `{"phase":"waiting"}` | Powers nothing and does not start teleop. Ends an idle animation; refused during a trick or pose, by `motion_block`, and when the arm cannot move. Sent again: returns the current phase. |
| `{"cmd":"rec_stop"}` | `{"saving":bool}` | `false`: it was still waiting (now cancelled), or off. `"only_waiting":true` leaves a running take alone (the page sends it, with `pair`, when another arm is selected). |
| `{"cmd":"play","name":id,"loop":bool}` | `{"name","note":str\|null}` | `loop` is for recordings only. `note`: recorded with another calibration or on another arm, so positions may differ. |
| `{"cmd":"rename_trick","id","name"}` | `{"trick","tricks"}` | Any user trick; the id stays. |

- State frame: `"rec": null | {"phase":"waiting"|"recording","t":seconds}`; `arms[].rec`: the phase or null; `playing` gains `"title"` (display name) and `"phase"` (null for ordinary tricks).
- The app saves finished takes from the broadcast loop and then sends `saved` to every client with `{"trick","tricks","recorded":true,"pair","reason":"user"|"freeze"|"relax"|"lost"|"sleep"|"full"}`. A take that cannot be written is kept and tried again every 5 s, with one `record` event.
- `saved` after a rename has an empty `msg` and `"renamed":true`.
- `save_trick`, `rename_trick` and `delete_trick` do not hold up the client's later messages (FREEZE).

## Speed
- Config `max_joint_speed_dps` (now 270): joint speed at 100 %. `servo_accel` (default 120, 1..254; one unit is about 8.8 deg/s^2) is the follower servos' acceleration for normal motion (re-arming still uses the gentle `REARM_ACCEL`). `lead_in_dps` (default 150): the top speed of a trick's lead-in from the current pose; `Player(..., lead_in_dps=None)` falls back to `LEAD_IN_DPS` (90).
- **One packet** (`Arm._send_goals`): Acceleration, Goal_Position, Goal_Time (0) and Goal_Speed of all six servos go out as a single 7-byte sync write from address 41, every cycle. Never write them separately: a servo acts on its motion registers about once a millisecond, and only on those of the last packet. Measured on a real arm (firmware 3.10): of Acceleration and Goal_Speed sent back to back, the Acceleration was ignored 66-83 % of the time although it read back correctly, so joints stayed on the re-arm acceleration (a 30 deg move took 1.03 s instead of 0.42 s); the single packet was used 600 times out of 600.
- **Acceleration cap**: the servos limit Acceleration to their Maximum_Acceleration register (85, not in Feetech's table), which is 50 from the factory. `Arm._raise_accel_cap` sets it to 254 when arming. Lock stays 1, so the value lasts until the motor loses power and the EEPROM is not written. An Acceleration above the cap reads back as the cap once the servo has acted on it, which shows whether a write was used.
- Tricks are authored for 100 %: a keyframe with a very small `t` means "as fast as the arm allows", because the player stretches every segment so its peak speed never exceeds `max_joint_speed_dps` x speed. `server/tests/test_tricks.py` runs every built-in trick through the player and checks joint ranges, the speed limit, and that idle animations loop within those limits without returning to the ready pose.
- Gripper: `max_gripper_speed_pps` is 100 (% of the gripper's travel per second), measured on a real SO-101 gripper (~107 %/s; a second arm's gripper measured only ~51 %/s with a 0.35 s start delay, same register settings). **Gripper sync** (`Arm._grip_sync`, config `gripper_sync`, default true): while a trick plays, its clock runs slower whenever the gripper is more than `GRIP_SYNC_LAG_PCT` (4 %) behind its commanded position and still travelling or not yet started, down to `GRIP_SYNC_MIN` (0.12 x real time) at 16 % behind; the rate is smoothed over ~80 ms. A gripper that does not move for `GRIP_SYNC_STALL_S` (0.6 s) is not waited for (it is holding something or blocked). So every gripper move completes on every arm, a slow gripper simply makes the trick take longer. `Arm.play_rate` is the current clock rate.
- **Stall assist** (`server/stall_assist.py`, `Arm._assist_step`; config `stall_assist`, default true, and `stall_assist_max_deg`, default 7, 0..8, 0 = off). The servos' own position loop has only a P term (P 16, I 0), so their effort is about P x error: under load a small error gives too little push, a small move from rest never starts and a loaded joint rests short of its target (the ghost never goes away). The assist adds a push to the Goal_Position written to that motor only (`goal_wire = clamp(cmd + push)`; `cmd`, `goal_sent`, `target` and `goal_raw` stay unbiased), inside the same one packet; Acceleration and Goal_Speed are unchanged. Two parts:
  - **What the pose is known to need** (`known_push`): the gravity on the joint (`server/gravity.py`, from the URDF masses, at the commanded pose; `TICKS_PER_NM` 38.5) plus gear friction (`FRICTION`, half of that), which works against the way the joint travels. Measured on a real SO-101: in a heavy pose the shoulder needs ~52 ticks going up and ~2 going down. It follows the command during every move (jogs, tricks and the leader too), at 250 ticks/s plus a quarter of the command's travel, and never so that the written goal runs against the command. The friction part turns with the direction over 24 ticks of travel, so a hand trembling on the leader does not swing it. So a joint mostly lands on its target the first time. A joint whose command has not moved since arming or a freeze has none, nor has an arm with an uncalibrated joint 2-4 (its zero is unknown).
  - **What is left**, once every arm joint's command (0-4) has been still for `ASSIST_SETTLE_S` (0.06 s, within 3 ticks): the push grows by how fast the joint closes in (wanted: 5 ticks/s per tick of distance, 25 to 150 ticks/s): 200 ticks/s at most while it is stuck, less the faster it goes, nothing from twice the wanted speed on. For the first `REACT_S` (0.12 s, the motor's reaction time) only the known push is brought in. A hand that holds the joint looks the same as a load at first, so this part is limited to 25 ticks (2.2 deg) plus 0.6 x the gravity on the joint plus what the joint got closer meanwhile, and what goes beyond the known push is dropped at once (1000 ticks/s) when the joint comes free or is past its target. What was learnt is kept for the next move the same way if the joint arrived. Each joint is judged by its own command only: another joint's move neither stirs one that has arrived nor starts a blocked one's count again.
  - Arrived within `DONE` (3 ticks), or about to be: the push is kept (it holds the load). Worked on again only beyond `REOPEN` (8 ticks, under the page's 0.8 deg "-> x" text and 2.5 deg ghost) for `REOPEN_S` (0.2 s): gears have play, and a joint that carries little swings in it for a moment. Came to rest past its target by more than that: it turns round, at most `MAX_FLIPS` (3) times, more gently after the first, and `EPISODE_S` (4 s) of pushing per settled pose; then the push grows no more ("done"), so it can never hunt.
  - Limits: at most `stall_assist_max_deg`; never past the soft range; the part that is not known beforehand does not grow while |load| >= 60 % (a fast lift reads that much, so the known part is not held back); an error over 120 ticks (10 deg) that is not closing for 0.3 s is a hand or obstacle, not load: the push fades, also while commands move. Growth refused (cap, limit, load) for 0.7 s: if the joint got 6 ticks closer the push is kept, otherwise it is blocked and fades out at 60 ticks/s (either is tried again once the joint moved 20 ticks by itself or its command moves).
  - Freeze / Stop / jog watchdog / sleep gap / load auto-freeze, relax, arming, a fault, unplugging and motor setup drop the push at once; after a freeze there is none until the next move command (jog, move, trick, leader). Never for the gripper (it holds things by stalling on purpose), a joint being eased in, a stale reading (kept as it is), or a joint read outside its range (fades). Switching it off fades the push. The simulator and virtual arms have neither weight nor friction, so nothing is known to be needed there.
  - `server/tests/test_stall_assist.py` checks it with the simulator's `servo_model`, a motor fitted to that real arm. On the arm, steps of 1 to 30 deg in a heavy pose arrived in 0.24 s typically and 0.58 s at worst, in one movement (first version: 1.6 s, up to never, with up to 5 stops).
- Built-in tricks: rhythmic gripper beats (clap, chomp, dance...) swing at most ~35 % so their rhythm survives on a real gripper; grabs and reveals (pick & place, inspect, weightlifter, cobra, peekaboo, ta-da) keep full-size gripper moves and simply get the time they need.


## Motor lock

`{"cmd":"lock","joint":k,"on":true|false}` locks joint k (0-5, or `"all"` for every joint) at its current command. While
locked, every motion source (jog, set_target, tricks, recordings, teleop, programs) leaves that
joint where it was locked; its command is still clamped to the soft range. The stall assist holds it at its lock. While relaxed the lock
follows the arm, so arming never jumps. Each joint in the state frame has `"locked": bool`.
`ik_target` (and the 3D view's IK handle) solve with locked joints left out: they stay where they
are locked and only the free joints are used to reach the target. A locked wrist_roll ignores "roll".


## Grip

The Grip button on the gripper's card (`web/js/joints.js`). `{"cmd":"grip","on":true}`: the
gripper closes on whatever it holds and keeps squeezing at `grip_effort_pct` (config, default 20,
kept within 5..24) % of the motor's full torque. `{"cmd":"grip","on":false}` (Ungrip): it stops
squeezing and holds where the jaws are now at normal strength; on a relaxed arm it relaxes too.
Reply `{"on": bool}`; event `grip` (`data.on`, and `data.lost` when it ended by itself). Not a
script command. Per follower (`Arm.grip`); the state frame has `"grip": {"on", "effort_pct"}`.

- **How:** RAM `Torque_Limit` (48) = effort x 10, written and read back first; then the gripper's
  command ramps (at the gripper's speed) to its calibrated closed end (`min`, 0 % open). The object
  stops the jaws, the error saturates the servo's P loop and the limit sets the squeeze. 24 % stays
  under the gripper's `Overload_Torque` (25 %), so the servo's own overload cut-out never starts.
  Objects thinner than a few % open get less than the full effort (a P-only loop with a small error).
- **Ungrip** order: Goal_Position = present position (clamped), then Torque_Limit back to
  `Max_Torque_Limit` (500): it never squeezes at 50 %. A lock on the gripper moves to there.
- **Outranks everything else**: jog `vel[5]`, `set_target`/`ik_target`/`pose`/tricks/recordings
  `grip`, teleop and the 3D view are ignored for the gripper. A command that is only for the
  gripper does nothing at all (it does not arm, end teleop or stop a trick). Freeze, stop,
  shutdown, the sleep gap, arming and connect-while-powered keep its grip goal; the stall assist,
  gripper sync, the load warning and the load auto-freeze leave it out.
- **Relax / Teach / Calibrate** leave the gripper on and gripping (the rest goes limp); the loop
  then writes only the gripper's goal each cycle. Calibration (`calibration.py`, `skip`) leaves it
  out: no torque change, no EEPROM write, it keeps its calibration; `kept` lists
  `"gripper: kept (gripping)"`. File > Restore and Revert skip it the same way.
- **Grip is refused** while ABSENT, in motor setup, FAULT, DISCONNECTED, CALIBRATING, or with
  `motion_block` / `arm_block` (when the gripper is off). **"Ungrip first"**: motor setup and fix
  baud, swap arms, a role change that would take the follower's board away, and Real -> Virtual.
- **Programs**: a gripped virtual follower stays gripped when a program takes it
  (`ProgramBus.hold(slot)`: the slot's registers 9-12, 31-33 and 40-49 ignore the program, and
  `begin_program`/`end_program` leave it alone; by slot, never by ID). Ungrip while a program
  drives lets go on the bus (`ProgramBus.release_held`). It comes back gripped.
- **While gripped**, about once a second (`GRIP_CHECK_S`) the gripper's Torque_Enable and
  Torque_Limit are read back: torque off (the servo cut out: heat, overload, power) ends the grip
  with the alert "Grip lost: ..."; a changed limit is written again.
- **Connection**: a reconnect in the same session keeps the grip if the gripper still has torque,
  and ends it (alert, never closing again by itself) if it lost power. An app restart forgets it:
  `_do_connect` holds where the arm is (every motor, also ones found limp: HOLDING means all of
  them hold) and sets the gripper's limit back to 500. Unplugging or another board ends it; closing
  the app keeps it squeezing (shutdown freezes) until the next start; the close dialog's "Relax"
  lets go of everything.
- **Simulator** (`SimBus.obstacle[id]`, test knob): a homed position the joint cannot go below (an
  object in the gripper). A powered joint whose goal is past it reads a load of
  `0.5 % x ticks past`, up to its Torque_Limit.
