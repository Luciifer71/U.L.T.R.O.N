# Hand gestures

Control ULTRON with your hands through the webcam, Stark-style. This page is the
place to look up what each gesture does. The mappings live in
[`config/gestures.json`](../config/gestures.json); the tests check that this table
and that file agree, so this page is always current.

## Turning gesture mode on and off

The camera stays **closed** until gesture mode is turned on.

| On | Off |
| --- | --- |
| **Double clap** (two sharp claps, 0.15-0.8 s apart) | **Both palms** toward the camera for 1 second |
| Say **"Ultron, gesture mode"** / "turn on gesture mode" / "activate gestures" / "show my hands" | Say **"Ultron, gesture mode off"** / "stop gestures" / "exit gesture mode" |
| **Gesture mode** button in the Ops panel | The same button |
| | Automatically after 3 minutes with no hands in view |

A double clap toggles: clap twice again to turn it off. Set `ULTRON_CLAP=0` in `.env`
to disable clap detection. While gesture mode is on, the UI shows **GESTURE MODE**
with the pose it recognises, and draws your hands in front of the entity as fine
flowing particles in the entity's colour, with a targeting reticle on your right
index fingertip that tightens as you pinch.

## What works today

Gesture mode, the hand display, pose recognition, **both palms to exit**, the
**air mouse** (G2), **window gestures** (G3), **shortcut gestures** (G4) and the
**holographic workspace** (G5) all work now.

## Air mouse (G2)

Use your **right** hand (the `dominant_hand`). It works like a real mouse:

| Do this | And |
| --- | --- |
| Move your hand (any relaxed hand) | The pointer follows your index knuckle across the whole desktop, all monitors |
| Pinch (thumb tip to index tip) | Presses the button; open to release. A quick pinch is a click |
| Two quick pinches | Double-click (the second lands on exactly the same spot) |
| Pinch, move, open | Drag and drop |
| Make a **fist** | Clutch: the pointer stays put while you reposition your hand |
| Victory sign (index + middle) moved up / down | Scroll up / down |

How it stays accurate:

- **Any hand pose:** the pinch is read from the thumb and index tips alone, so the
  other fingers can be relaxed and the hand turned.
- **Pinpoint presses:** the press lands where the pointer was just before the pinch
  closed (closing a pinch nudges the hand), and the pointer stays locked until the
  hand clearly moves; only then does it become a drag.
- **Learns your hand:** the pinch thresholds follow how close your tips read when
  touching, but never so loose that a fist (thumb over the index) can click.
- **Ignores bad frames:** releasing needs three open readings in a row (two if the
  hand is wide open) and a hand lost for under a quarter of a second keeps the
  button down, so a camera glitch never splits a click into two or breaks a drag.
- **Tested hard:** 18,000 simulated taps with jitter, dropped frames and corrupted
  readings give one extra and three missed clicks (two had no readable frame at
  all). The previous version registered 72.5% of the same taps.

Safety:

- Opening your hand, a fist, losing it from view or leaving gesture mode always
  releases the mouse button; it can never stay pressed.
- The action daemon moves the real mouse **only while gesture mode is on**, checks
  every command, and writes clicks, drags and scrolls to the audit log
  (`runtime/audit/control.jsonl`, source `air_mouse`).
- Set `ULTRON_AIR_MOUSE=0` in `.env` to keep the hand display without the air mouse.

## Window gestures (G3)

| Do this | And |
| --- | --- |
| Pinch a window's **title bar**, move, open | Moves the window (this is the air mouse's drag) |
| Same, but **flick** your hand as you let go | Throws the window to the monitor in that direction |
| **Pinch with both hands**, pull apart / together | The window in front grows / shrinks around its centre |

- **Any monitor layout:** the target is chosen from Windows' real monitor layout,
  the screen most directly in the flick's direction, so side by side in either
  order, stacked, offset or three screens all work. The window keeps its relative
  place and size, and a maximised window arrives maximised. No monitor that way:
  nothing moves.
- **Only title bars are thrown:** flicking a file you are dragging never throws its
  folder window. The desktop and taskbar are never moved or resized.
- **A slow drop is just a drop:** a throw needs a quick, clearly directed flick.
- **Two hands never click:** while your other hand is in view, a right-hand pinch
  waits 0.15 s to see if both hands pinch; with one hand in view clicks are instant.
- Throws and resizes are written to the audit log (`window.throw`, `window.resize`)
  and only happen while gesture mode is on.

## Shortcut gestures (G4)

Your right hand stays the mouse, so these are made with your **left** hand (the
`other` hand), or with both.

| Do this | And |
| --- | --- |
| Left open palm, **swipe** quickly left / right | Previous / next track (media keys: Spotify, YouTube, any player) |
| Left hand **pinch and turn** like a knob | Volume up (clockwise) / down, 2% per 12° |
| Left open palm **held still** for 1 s | Pause / play |
| Left hand **closes** into a fist over a selection | Copy (Ctrl+C) |
| ...then click the target with the right hand, and **open** the left | Paste (Ctrl+V) |
| Left **fist held** for 2 s | "Lock the PC? Thumbs up to confirm." A **thumbs up** within 5 s locks |
| **Both hands in an L** (index up, thumb out), half a second | Screenshot (Windows saves it to Pictures\\Screenshots) |
| **Both palms pushed** quickly toward the camera | STOP everything (the Ops Stop button) |

- **Paste only after a click:** opening the hand pastes only if your right hand
  clicked somewhere since the grab, so an open hand never pastes by accident.
  Closing your hand always copies the current selection (also when you make a fist
  to lock).
- **Lock always asks:** only a thumbs up (either hand) within 5 s locks. Any other
  left-hand pose, or the time running out, cancels and ULTRON says so. A fist held
  while you click a paste target never asks.
- **No double meanings:** a swipe never also pauses; with both palms open it is
  "leave gesture mode" or the push, never a pause; a two-hand pinch is a resize,
  never a twist. The push stops the current task; keeping both palms up for a
  second then also leaves gesture mode.
- Every shortcut is written to the audit log (`media.*`, `volume.adjust`,
  `clipboard.copy_paste`, `screen.screenshot`, `system.lock`) and only happens
  while gesture mode is on.

### Fitting the air mouse to your reach and pinch (G6)

By default a fixed central part of the camera picture covers the whole desktop,
and the pinch starts from an average person's reading. To fit both to **you**, say
**"calibrate gestures"** or press **Calibrate** in the Ops panel:

1. Gesture mode turns on if it was off. While calibrating, the air mouse, window
   gestures, shortcuts and workspace focus pause (a held button is released).
2. ULTRON says, and the GESTURE MODE heading shows, each step: hold your right hand
   still for about a second at the **top-left**, **top-right**, **bottom-right** and
   **bottom-left** corners you can comfortably reach.
3. Then **pinch** your thumb and index finger together and hold, and then make a
   **fist** and hold (about a second each).
4. The four corners become the new area, pulled in slightly so the screen edges
   are easy to reach. Your pinch reading becomes the level the pinch detector starts
   from, and a press is never allowed as high as your fist reading, so a fist can
   never click. Everything applies at once and is saved in
   `runtime/gesture-profile.json`, so it comes back after a restart.

Say **"calibrate swipe and twist"** to fit the left-hand shortcuts to you (four
steps): swipe your open left hand to the right twice, then to the left twice; then
pinch with the left hand and hold your wrist turned as far left, then as far right,
as is comfortable. Afterwards a swipe needs 60% of your usual swipe, and one
comfortable full turn changes the volume by 20% (ten steps). These are saved in the
same profile file.

Say **"calibrate pinch"** to redo only the pinch and fist steps. The pinch level
ULTRON keeps learning while you use the air mouse is saved too, each time gesture
mode turns off.

An area that is too small, a pinch and fist that read too alike, a step not done
within 20 s, turning gesture mode off, or saying **"cancel calibration"** stops it
and keeps the old values. Delete `runtime/gesture-profile.json` to go back to the
defaults.

## Holographic workspace (G5)

While gesture mode is on, four see-through panels float around the entity:
**current task** (with its latest steps), **transcript** (the last few lines),
**system** (CPU and memory) and **time**. They show only what the UI already
receives.

- **Reach in:** hold the **rock sign** with the right hand (index and pinky up)
  for 1 s. This is *workspace focus*: the panels brighten, and the air mouse,
  window gestures and shortcuts pause, so a pinch can never click your desktop. A
  held mouse button is released first.
- **Grab and move:** pinch a panel with either hand; it follows your fingers.
  Each hand can hold its own panel.
- **Closer / further:** while holding, bring your hand nearer the camera to pull
  the panel closer (bigger), or move it back to push the panel away (smaller).
- **Put away:** let go with a quick flick and the panel disappears. Every panel
  comes back the next time you reach in.
- **Leave:** hold the rock sign again, or leave both hands without a pinch for
  15 s. Turning gesture mode off also ends it.
- **Remembered:** where you put each panel, and its size, is saved in the UI and
  comes back after a restart.

Nothing is drawn, and no work is done, while gesture mode is off.


If a gesture is missed, set `ULTRON_GESTURE_RECORD=1` in `.env`, restart, repeat
the gesture a few times, then send the file from `runtime/gesture-recordings/`.
It holds only hand landmark coordinates and pose names, never an image, and stops
by itself after ten minutes. `run_ultron.py gesture-replay <file>` replays it
through the same air-mouse logic and prints every click and the pinch readings.

## Mapping table

Your main hand is the **right** hand (`dominant_hand` in the config). "both" means
a two-handed gesture and "other" the left hand. **Stage** is the build step in which the
action went live.

| Gesture | Hands | Action | Stage | What it does |
| --- | --- | --- | --- | --- |
| `point` | dominant | `pointer.move` | G2 | Move the mouse pointer (air mouse) |
| `pinch_tap` | dominant | `pointer.click` | G2 | Click |
| `double_pinch` | dominant | `pointer.double_click` | G2 | Double-click |
| `pinch_hold` | dominant | `pointer.drag` | G2 | Drag while held |
| `two_finger_scroll` | dominant | `pointer.scroll` | G2 | Scroll (victory sign moved up or down) |
| `grab_move` | dominant | `window.move` | G3 | Pinch a window's title bar and move it |
| `grab_throw` | dominant | `window.throw` | G3 | Throw the grabbed window to the monitor in that direction |
| `two_hand_stretch` | both | `window.resize` | G3 | Pinch with both hands and pull apart / together to enlarge / shrink |
| `grab_release` | other | `clipboard.copy_paste` | G4 | Close the left hand over a selection to copy; click the target with the right, open the left to paste |
| `swipe_left` | other | `media.previous` | G4 | Previous track |
| `swipe_right` | other | `media.next` | G4 | Next track |
| `twist` | other | `volume.adjust` | G4 | Pinch and turn like a knob: volume up / down |
| `palm_hold` | other | `media.play_pause` | G4 | Hold an open palm still for 1 s: pause / play |
| `frame` | both | `screen.screenshot` | G4 | Both hands in an L (index up, thumb out): screenshot |
| `fist_hold` | other | `system.lock` | G4 | Hold a fist for 2 s: lock the PC (thumbs up within 5 s to confirm) |
| `both_palms` | both | `gesture.exit` | G1 | Both palms to the camera for 1 s: leave gesture mode |
| `both_palms_push` | both | `system.stop` | G4 | Both palms pushed toward the camera: STOP everything (Ops Stop) |
| `rock_hold` | dominant | `workspace.focus` | G5 | Hold the rock sign (index and pinky up) for 1 s: reach into the holographic panels; again to leave |

To change a mapping, edit `config/gestures.json` (and this table) and restart the
vision service. Unknown gestures or actions are refused at startup, and
`system.lock` always asks for confirmation whatever the file says.

## Hand poses the engine recognises

`open_palm`, `fist`, `point` (index only), `pinch` (thumb on index), `victory`
(index + middle), `three`, `thumbs_up`, `thumbs_down`, `ok`, `rock` (index + pinky).
Movement gestures (taps, holds, swipes, twist, stretch, throw, push) are built from
these over time (stages G2-G4).

## Multiple monitors

Throwing a window (`grab_throw`, stage G3) uses the real monitor layout Windows
reports (each screen's position and size), so it works for any arrangement: side by
side in either order, stacked, or offset, and for any number of screens. The window
goes to the nearest monitor in the direction of the throw. Example: a laptop on the
left and a 4K monitor on the right.

## Safety and accuracy rules

- **Engagement:** a hand counts only when it is fully in the picture and close
  enough to the camera, at any height. A hand cut off by the frame edge, or far
  away, is shown dimmed and never triggers anything.
- **No guessing:** fingers are judged from MediaPipe's 3D landmarks (real joint
  angles in metres, so distance and hand rotation do not matter). Straight fingers
  bend under 70°, curled ones over 100° (measured on real hands: 21-42° and
  119-195°). A finger in between is "unclear" and the pose is reported as unknown
  rather than guessed.
- **Left and right:** taken from MediaPipe on the normal camera picture (verified
  on MediaPipe's own left- and right-hand test photos). If both hands get the same
  label, the one on the right of the mirrored picture is your right hand; a single
  hand keeps its side while it moves.
- **Confirmation frames:** a pose must be seen for 3 consecutive frames (~0.1 s) to
  start and 4 to end, so one bad frame never fires anything.
- **Smoothing:** a One Euro filter steadies webcam jitter without lagging fast moves.
- **Actions go through ULTRON's checks:** gesture actions (from stage G2) use the same
  capability broker, policy and audit as voice commands. There is no separate
  "anything goes" path. Risky actions ask to confirm.
- **Separate from the old experiment:** gesture mode uses `ultron.signal.hands`,
  `ultron.signal.gesture` and `ultron.vision.*`. The action daemon no longer acts on
  the old experiment's `ultron.gestures` / `ultron.audio` messages (any local program
  could use them to lock the PC).

## Privacy and cost

- Frames are mirrored, analysed and discarded. Nothing is stored, logged or sent.
  Only landmark coordinates (21 points per hand) and pose names leave the vision
  service, and only to the local message bus.
- Hand tracking uses MediaPipe's bundled `assets/models/hand_landmarker.task`, about
  20-30 ms per frame on one CPU core. Gesture mode runs at about 30 frames a second
  and stops using the camera and CPU completely when switched off.
- Hand tracking asks the camera for 1280x720 (16:9). Most laptop webcams are 16:9;
  asking for 4:3 makes the driver crop the sides, so hands vanished before the edge
  of the real view. Set `ULTRON_GESTURE_RESOLUTION=WxH` in `.env` for another size;
  the vision window logs the size the camera actually delivers. On screen, the
  camera picture is spread over the whole window, so a hand can go anywhere the
  camera sees, and keeps its true shape.
- Webcam tracking has 50-100 ms of delay and needs reasonable light. It is ideal for
  grabbing, throwing, zooming, swiping and clicking large targets, not for pixel-exact
  pointing.

## Hologram output mode (Pepper's-ghost pyramid)

The UI can show the entity four times, for a clear pyramid laid tip-down on the
middle of the screen. Open the UI with `?hologram=1` (for example
`http://localhost:5173/?hologram=1`) or press **H** to switch it on and off.

- The four views sit in a cross around a black centre square, where the pyramid's
  tip goes. Each view is a third of the screen's shorter side, has its top facing
  outward, and is mirrored, because the glass mirrors it back.
- Everything else is pure black: the Ops panel, the gesture heading and the mouse
  pointer are hidden (they keep working; press **H** to bring them back). H is
  ignored while typing in a text box.
- The entity is rendered once and copied, so this costs almost nothing extra.
- Make or buy a pyramid whose bottom opening matches the black centre square, and
  dim the room.
