# Spike results (measured, not required)

These are dated observations from **one** machine, not a specification: the box's current details live in
`MACHINE.md` (gitignored, replaced per machine). They stay in the repo because they are the evidence behind the
code's choices — window classes, capture method, audio shape — and because the numbers are reproducible by re-running
the same probes. Hardware changes are recorded in place; see the 2026-11-15 section at the end.

At the 2026-11-14 measurement: Windows 11 26300, Zoom desktop (per-user install), OBS Studio 33.0.0,
obs-websocket 5.7.6, Python 3.13.2, 96 DPI / 100 % scaling.

## Zoom windows observed

| Class | Meaning |
| --- | --- |
| `ZPPTMainFrmWndClassEx` | Zoom Workplace home window (not a meeting) |
| `ConfMultiTabContentWndClass` | in-meeting window (Zoom Workplace 7.x) — title is the meeting topic |
| `ZPMeetingMainWndClass` / `ZPContentViewWndClass` | older meeting frame classes |
| `zWaitingRoomWndClass` | waiting room |
| `zRichMsgBoxClass` | disclosure / consent / confirmation dialog |
| `VideoPreviewWndClass` | pre-join preview with the Join button |
| `ZPToolBarParentWndClass` | floating meeting toolbar (no client size; not capturable) |
| `zoom_acc_notify_wnd`, `zoom_pt_*` | hidden notification helpers (no title) |

## Capture: which method actually renders Zoom

`PrintWindow(PW_RENDERFULLCONTENT)` — works, non-black, correct even when covered. This is what ``win_capture``
uses for reading dialogs.

OBS `window_capture` against a live Zoom window (luma max; 0 = black frame):

| `window` value | priority | method 3 (WGC) | 2 (DXGI) | 1 (BitBlt) | 0 (auto) |
| --- | --- | --- | --- | --- | --- |
| `"Zoom Webinar"` (title only) | 0 | 0 | 0 | 0 | 0 |
| `"ConfMultiTabContentWndClass"` (class only) | 1 | 0 | 0 | 0 | 0 |
| `"Zoom.exe"` (exe only) | 2 | 0 | 0 | 0 | 0 |
| `"Zoom Webinar:ConfMultiTabContentWndClass:Zoom.exe"` | 0 | **0** | **255** | **255** | **255** |

Conclusions:

1. The full `"title:class:exe"` composite is **required**; partial matches never resolve.
2. **WGC cannot capture Zoom's CEF windows** — OBS's default "automatic" resolves to DXGI and works today, but the
   method is pinned to 2 so a future default cannot silently land on the one that fails.
3. DXGI and BitBlt returned identical content with another window raised over Zoom, so the capture stays on the
   target window rather than the monitor. (Frozen-frame behaviour while fully covered is still unverified; the
   watcher keeps the meeting window in front anyway.)

## OCR

`Windows.Media.Ocr` (en-US) works: 88 words off the Zoom home window, accurate boxes. Real UI text reads cleanly
("Home / Calendar / Chat / Canvas / Scheduler / Settings / Search"), long labels occasionally split
("The 9 30"), and proper nouns garble ("Jesse ogers") — which is why the matcher tolerates a 0.85 fuzzy ratio and
matches whole lines rather than requiring exact strings.

## OBS scene shape (verified against a live meeting, OBS 33.0.1)

* window capture: `window_capture`, `window="<title>:<class>:Zoom.exe"`, `priority=0`, `method=2`,
  `capture_mode="window"`, `cursor=False`
* audio: `wasapi_process_output_capture` (Application Audio Capture) on the same composite → Zoom's output only
* output: this install defaulted to **Hybrid MP4**, which is **not** crash-safe in practice: force-killing OBS mid
  recording left a **0-byte** file (the footer never got written). The recorder therefore forces **mkv**
  (`ensure_recording_format`), which keeps what was written, and `postprocess.finalize` remuxes to mp4.

* encoders present: NVENC H.264/HEVC, QSV H.264/HEVC, x264 (GTX 1060 + UHD 630). Recordings land at 1280x720 / 30 fps
  because that is the active OBS profile's canvas, not the window size (1550x830).

### OBS crash behaviour (measured)

| Event | Result |
| --- | --- |
| `Stop-Process obs64` during an mp4/hybrid_mp4 recording | 0-byte file, unusable |
| same during an mkv recording | playable part (12.6 s / 9.1 MB in the test), remuxed to mp4 |
| crash detection | `GetRecordStatus` fails → `EXIT_LOST` (socket `ConnectionResetError 10054`), not `EXIT_RECORD` |
| recovery | OBS relaunched, scene re-prepared, new part started; test finished with part 1 + part 2, exit 0 |

Two traps found here: `find_obs_exe` could not see a winget install (`%LOCALAPPDATA%\Microsoft\WinGet\Packages\…`),
and a starting OBS (process up, socket not yet listening) was fatal instead of waited for.

### End-to-end result (live webinar, 5.1 s)

`scene.prepare` → `start_record` (confirmed active) → `stop_record` (path returned) → `postprocess.finalize`:

```
FINAL 2026-11-14_18-20_zoom-webinar.mp4 dur=5.1s size=3.93MB video=True audio=True remuxed=False
audio: mean_volume -26.2 dB, max_volume -4.9 dB   # real signal, not silence
```

OBS wrote `simple_file_output` with `simple_aac` (160 kb/s stereo) + NVENC.

## OBS crash/safe-mode trap

OBS keeps an unclean-shutdown marker at `%APPDATA%\obs-studio\.sentinel` (a **directory**). While it exists, the
next launch shows a modal **"OBS Studio Crash Detected — run in safe mode?"** and **the WebSocket server never
starts**, i.e. the recorder silently fails while nobody is at the screen. A force-kill (`Stop-Process -Force`)
guarantees it.

`obs_controller.clear_crash_flag()` deletes it before launch (refusing while an `obs64.exe` is alive). Verified:
after clearing, the WebSocket is up in 2 s and no dialog appears.

## Dialog inventory (measured across four live joins)

| Window class | Text seen | Action |
| --- | --- | --- |
| `zWaitingMeetingIDWndClass` | "Enter your email and name" | click the field placeholder, type the email, then **Join meeting** |
| `zSimpleMessageDialogClass` | "Join new meeting? … leave this meeting" | **Leave & join** (only rule that leaves a call) |
| `zRichMsgBoxClass` — "Disclosure" | "By clicking \"Agree\" and continuing…" | **Agree** — and the quoted word in the paragraph must lose to the button |
| `VideoPreviewWndClass` | meeting topic + camera preview | **Join** |
| `zWaitingRoomWndClass` | "Waiting for the host to start the meeting" | nothing (a meeting state, not a dialog) |
| `ZDisclaimerBannerWndClass` | "This meeting is being recorded." | nothing (banner, no button) |
| `zLeaveWndClass` | "Leave webinar" / "Cancel" | nothing automatic (guessing between Leave and End meeting is unsafe) |

Dialog-sized OCR is fine (560x426 and 700x533 captures produced exact boxes); the quoted-label trap above was the
only matching failure, fixed by ranking candidates on line word-count and vertical position.

## Audio: the echo (measured)

A recording sounded doubled. Cause: OBS mixes its **global** `Desktop Audio` device (whole system, which already
contains Zoom) into every scene *in addition to* the per-process `Zoom audio` source. `scene.mute_global_audio()`
mutes `Desktop Audio` and `Mic/Aux` on every run.

Proof: playing a 440 Hz system tone and recording 5 s gave `mean_volume: -91.0 dB` (digital silence) with the
globals muted, versus audible capture before. Zoom itself is still captured once, by the per-process source.

## End-to-end runs observed

| Link | Zoom's path | Outcome |
| --- | --- | --- |
| `…/89712840393` (already joined) | in-meeting | 40 s take, dialog watcher 1 click / 1 verified |
| `…/85330823611` | Disclosure → prejoin → waiting room | 30 s take of the waiting room, host never admitted |
| `…/89538600487` | prejoin → admitted | 21 s take of the real meeting ("Wealth Workshop") |
| scheduled via UI | join → record → stop on window close | 111 s / 82 MB, exit 0, named `…_zoom-89712840393.mp4` |

## 2026-11-15 — live re-verification (fresh checkout)

Same machine, but the hardware and the dependency set had moved: **RTX 2070 SUPER** (not the GTX 1060 above) +
UHD 630, three 1920×1080 panels, OBS 33.0.1, a new `.venv`. Four defects only a live join can expose:

| Symptom | Measurement | Cause / fix |
| --- | --- | --- |
| Watcher blind, join stuck at "Enter your email and name" | 14 × `OCR failed: No module named 'winrt'` | `requirements.txt` never listed the OCR ladder; pywinrt now pinned (`winrt-runtime`, `.Media.Ocr`, `.Graphics.Imaging`, `.Storage`, `.Globalization`, `.Foundation`) |
| Recording had valid streams but every frame black | `ffmpeg -ss 30 … -frames:v 1` → max luma **0**; `scene.source_luma` **0** | OBS was outputting the **user's** scene (`Zoom Meet`), not the app's: `scene.prepare` built `Zoom auto-recorder` but never made it live. Luma of the same source read **255** immediately after `SetCurrentProgramScene` |
| "email entry confirmed" yet the field was empty | before/after screenshots show the placeholder still there | typing 250 ms after the click lost the CEF focus, and "the text changed" was accepted as success. Now: 0.5 s settle, and the address itself must appear in the re-read |
| `could not write the run report: [WinError 3] … _shots\<id>` | a join that saw no dialog has no shots folder | `_write_report` now treats a missing folder as "no screenshots" |

Verified after the fixes, against the 16:00 link (waiting room, host absent):

```
13:56:31 OBS confirmed the recording is active
13:56:32 Zoom process exited              ← Zoom killed mid-recording
13:56:33 OBS confirmed the recording stopped
13:56:33 recording ready: …_zoom-89712840393.mp4 (12s, 9.2 MB, video=True audio=True, remuxed)
exit 0 · verify: duration 12.3s, 1 video stream, 1 audio stream, PASS · frame at t=5s: max luma 255
```

Still unproven: the `close_grace` branch (meeting window disappears while `Zoom.exe` keeps running). Closing the
CEF waiting-room window with `WM_CLOSE` did not actually close it, so the recorder correctly kept running —
`select_meeting_window` requires a visible window. The process-exit branch above covers the same code path minus
the `find_process()` check.

### 21:00 entry — the prejoin "Join" button was invisible to OCR

`ed90d84f` (Wealth Workshop Pre-Kick Off Call) ended **exit 4** after the 300 s join timeout. Zoom *had* opened the
prejoin window; the watcher never clicked Join, so no meeting window ever existed. Re-running the matcher offline on
that run's own screenshot:

| Input | OCR | `dialogs.pick` |
| --- | --- | --- |
| 646×524 capture, as-is | 17 words, **no "Join"** ("Backgrounds", "Always show this preview when joining" both read) | `None` |
| same frame at 2× (Lanczos) | 18 words, `Join` at `(547,474,27,10)` | `Click(rule='prejoin', label='Join', x=560, y=479)` |

White-on-blue button labels below ~16 px are dropped by `Windows.Media.Ocr`; that is why `ocr.words` now upscales
frames under 1000 px by 2 and divides the boxes back. Same run, two more measured defects: the unchanged prejoin
window re-alerted every ~7 s (**346 PNGs, 18 MB**), and the 16:00 recording — 11.6 GB / 4 h 12 m — lost its remux to
a fixed 600 s ffmpeg timeout, which left an **11 GB mp4 with no moov atom** ("Invalid data") beside the good mkv.

Fixes: alerts are remembered per window signature; the remux timeout scales with file size (1449 s for that file),
`+faststart` is skipped above 4 GB, and a failed remux deletes its partial output.

### 2026-11-16 09:00 — the prejoin email never landed

`da6a1c0d` ended **exit 4** after 300 s. Zoom's "Enter your email and name" prompt was on screen; the log repeated
`email entry not confirmed in zWaitingMeetingIDWndClass; will retry once`, and then the watcher clicked "Join meeting"
four times with `click NOT verified` — the button is disabled while the field is empty, so nothing ever moved.

Three causes, in order of weight:

1. **`_fill_prejoin` never raised the window.** The dismiss path calls `focus(hwnd)` before clicking because a
   synthetic click lands on whatever is on top; the email path did not, so the click hit another window, the CEF field
   never took focus, and the keystrokes went nowhere. Fixed: focus, settle 150 ms, click, settle 500 ms, type, and the
   address itself must appear in the re-read.
2. **Two live watchers.** At 11:39 screenshots were written to both `_shots/20261115-210000` and
   `_shots/20261116-090000`, and OCR logged `Another RecognizeAsync operation is already running!` — two sessions
   were polling at once, stealing focus and clicks from each other. Two runners had been started while the lock file
   was being deleted by hand during diagnosis. `RunnerLock.acquire` now re-reads the file and only counts the lock as
   held if the pid on disk is its own.
3. **The process predated the OCR fix.** The runner had been started at 13:57 the day before, so it was still running
   the pre-upscale `ocr.words` (and the old remux timeout).

### 2026-11-16 18:00 — the join worked; the popups did not

The 18:00 entry recorded end to end (`Join` clicked at score 1.00, recording active 4 s after launch, `7809 s /
616 MB`, exit 0). What it also produced was alert noise from windows that hold no decision:

| Window class | Alerts that evening | What it is | Handling |
| --- | --- | --- | --- |
| `Duilib_Anim_StageWindowClassName` | 462 | Zoom's stage/animation surface | ignored |
| `ATL:00007FFFB743AD70` (`VideoPortContainer`) | 149 | ATL window with a per-instance class suffix | ignored (prefix) |
| `VideoPreviewFitPanelClass` | 139 | child panel of the prejoin window ("audio" + devices) | ignored |
| `CVoiceActivityDetectedDlgCls` | 16 | "Note-taking is available" toast; its only button opens a panel | ignored |
| `zChangeNameWndClass` | 2 | **"This meeting is being recorded." → OK** | clicked (`recording-notice` rule) |

The notice's button is OCR'd as **`0K`** (zero-K), not `OK` — measured on the saved screenshot, where `pick` returned
`None` until the label list carried the misread. `dialogs.pick` now returns
`Click(rule='recording-notice', label='0K', x=431, y=160)` for that frame, and `consent` accepts the same misread.

## 2026-11-20 — a fresh venv re-arms nothing; the watcher harness typed into the desktop

Two defects found while arming the 18:00 run. Both were invisible from a green suite, and neither touches the join
path.

| Symptom | Measurement | Cause / fix |
| --- | --- | --- |
| a repeating entry could never re-arm again | `recurrence.next_start_local("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;UNTIL=20261120T235959", "2026-11-16 18:00", after=…)` → `ZoneInfoNotFoundError: No time zone found with key UTC` | `.venv` was rebuilt 17:32 the same day: `zoneinfo.TZPATH == ()` and `tzdata` was not installed — Windows ships no tz database. `normalize_spec` needs `ZoneInfo("UTC")` to make any non-`Z` `UNTIL` UTC-correct. `tzdata>=2024.1` pinned in `requirements.txt`/`pyproject.toml`; after installing it the same call returns `2026-11-20 18:00`, and `None` once past it (series exhausted → entry marked done) |
| `me@example.comme@example.comme@example.com…` appearing in whatever window had focus, repeatedly, while no session was running | reproduced whenever `unittest` ran; no production path writes that address (`settings.email` is the real one) | `tests/test_watcher.py::make_watcher` injected `click`, `clear`, `focus`, `grab`, `windows` and `sleep` but **not** `type_text`, so `DialogWatcher` fell back to its default `window_manager.type_text` (`keybd_event` per character) and typed the test's email into the focused window. The injected `clear` was a recorder that erased nothing, so each attempt appended — the prejoin bug's signature, on the developer's desktop. Fixed with `FakeDesktop.type_text` + `type_text=` and an assertion on `desktop.typed`; proof: the whole suite run with `type_text`/`clear_field`/`click_at` replaced by traps reports 341 tests OK and no trap fires |

The 18:00 run itself was healthy up to the first six minutes (`recordings/runner.log`): `VideoPreviewWndClass` click
verified at 18:00:03, meeting window `ConfMultiTabContentWndClass` maximised 18:00:05, `OBS confirmed the recording
is active` 18:00:06 with scene `Zoom auto-recorder`, and `2026-11-20 18-00-05.mkv` at **32.7 MB by 18:06:51**
(≈0.6 Mbit/s, in line with the CQP 30 numbers above). No black-frame warning, so the 10 s luma check passed.

## 2026-11-28 — re-pointing mid-recording does not stop the output

Suspect from the 18:12 failure: `scene.prepare` ran 2 ms before `OBS stopped recording by itself`, and every
waiting-room → meeting transition calls it. Reproduced without Zoom, OBS 33.0.1, "Zoom auto-recorder" scene,
`window_capture` method 2, a Notepad window as the target, mkv in a temp dir:

| Step | `is_recording()` | source luma |
| --- | --- | --- |
| `start_record` after `scene.prepare` | True | 255 |
| window value set to a non-existent window (the meeting window died) | True | 0 |
| full `scene.prepare` + the real window value again (what `repoint()` does) | True | 255 |
| `stop_record` | False | file written |

Conclusion: the production re-point path — including a source that has lost its window and gone black — leaves the
output running. The 18:12 stop belongs to the removed adopted flow (OBS launched with `--startrecording`, so its
own scene was live while the recorder created this scene's sources underneath it). No `scene.repoint()` split is
needed. Probe artefacts (notepad, temp mkv, temp folder) were removed and the OBS record directory restored.

## 2026-11-30 — launching a stopped OBS auto-updates and restarts it

At 17:24 OBS was not running (socket refused at 127.0.0.1:4455) six minutes before a scheduled entry. Launched by hand
with `--minimize-to-tray`: the first process (pid 37500, 33.0.1) exited within 30 s and a second one (pid 40060)
listened on 4455 with **33.0.3** — the updater had run and restarted it. During that window a probe got
`actively refused`, then `Empty response to Identify, password may be incorrect` while the socket was up but the
handshake not settled; a retry authenticated.

Also re-confirmed the `OBS_PASSWORD` trap: the User environment value ended in **three** `\r` characters
(`len=19`, `suffix='\r\r\r'`); passing the raw value fails the handshake, `rstrip("\r\n")` (`cli._obs_password`)
authenticates. Practical consequence: never launch OBS for a timed meeting at the last minute — start it early
enough to absorb an update restart.

## 2026-12-08 — the prejoin Join click did nothing; the watcher outlived the session

`2f3fe325` ("Wealth Creation Masterclass", 19:00) ended **exit 4** after the 300 s join timeout; OBS never
started, so there is no file. The matcher read `Join` at score 1.00 and clicked `(1197, 733)` twice; both clicks
were `click NOT verified` and the before/after PNGs are identical. The prejoin window was not foreground (a
synthetic click hits whatever is topmost), and `force_foreground`'s result was never checked.

The watcher thread also survived the failed session: `cli._record_session` returned on `WindowNotFound` before the
`try/finally` that called `watcher.stop()`. It then clicked the recording notice at 19:05:41 and a
`zChangeNameWndClass` titled "Leave meeting" at 20:59:31 — hours after the entry had finished.

Fixes: `window_manager.bring_to_front` raises and then proves `GetForegroundWindow() == hwnd`;
`DialogWatcher._raise` retries once and refuses to click when the target is not foreground. The pre-recording
section of `_record_session` is wrapped in a `try/finally` that stops the watcher on every early return.
`tests/test_watcher.py::ForegroundTests` and `tests/test_cli.py::WatcherLifecycleTests` cover both.

## 2026-12-29 — Demio and Google Meet adapter added (not live-verified)

Zoom is a client, the other two are web pages, so the recorder now has a platform layer (`platforms.py`) and a
browser launcher (`browser.py`). Facts that were checked statically, not against a live session:

- Both pages were joined by clicking a located label from `rules.json` (`scope: "browser"`: `Join now`,
  `Ask to join`, `Join anyway`, `Join Room`, `Turn off microphone`) with the same foreground + verification read
  the Zoom path uses. Demio's `Unique Join Link` needs no login; Meet may show `Ask to join` or a sign-in wall.
- The window is identified by profile, not title: `--app=<url> --user-data-dir=%LOCALAPPDATA%\zoom-recorder\browser\<id>`
  puts the profile path in the process command line, and `window_manager.profile_pids` matches on it.
- OBS's window value is `"<page title>:Chrome_WidgetWin_1:<browser exe>"` with the same DXGI method; audio is the
  per-process source for the profile's process tree. `--app` removes tabs and the address bar from the frame.
- Not run: a real Demio or Meet webinar. Join clicks, Chrome's `PrintWindow` capture of a WebRTC page, and the
  audio capture of Google's audio service child process are unmeasured. Run `main.py probe --url <link>`
  (opens the same profile, prints the pages/decisions, closes the browser) before trusting a scheduled entry;
  `docs/live-acceptance.md` holds the checks that need a meeting.

## 2026-12-29 — registration walls (Demio / Meet pages), not live-verified

A page in front of the join control that asks for name/email (the Zoom-webinar registration shape) is now
negotiated by the browser watcher, never by the Zoom client path:

- `forms.decide` (pure) returns at most one effect: fill one located field, submit, follow a landing page's
  "Register now", or block with a reason. The watcher types, reads the window back and marks a field done only
  when the value appears on the line it clicked; the submit button is not considered until every field the page
  asks for is verified, and two misses are `needs_attention`.
- Labels came from the Zoom-webinar registration page shape (`First name`, `Last name`, `Email`, `Register`);
  they live in `rules.json` → `"registration"`. A page that only says `Continue` is not handled on purpose.
- Identity is configured (`--name`/`--email`, the entry, or the UI Settings); with none the wall alerts and
  nothing is typed. Google's sign-in wall is out of scope (password) — the dedicated browser profile is the place
  to sign in once.
- Also new: a Zoom `/webinar/register/…` link is refused up front (exit 1) instead of opening a browser tab and
  polling for a Zoom window for the whole join timeout.
- Not run: a real registration page. `tests/test_forms.py` and the watcher's `RegistrationWallTests` script the
  OCR words; run `probe --url <registration link> --auto-accept` before trusting a scheduled entry.

## 2026-12-29 — browser platforms: first live checks (local page + the real Demio link)

- A local registration page in the recorder's own Edge profile: `First name` / `Last name` / `Email address`
  were typed, each confirmed by reading the window back, `Register` clicked and the page advanced to its
  `Join now` control; pids after close: none. (The Join click stayed unverified because the test button had no
  handler — the page never changed, which is what verification is for.)
- **Edge's first-run "We are now syncing your browsing data…" flyout is a separate top-level
  `Chrome_WidgetWin_1` window and it takes the foreground.** Clicking a form field then typing lost every
  keystroke to the flyout (`foreground` changed from the page to the flyout right after the click). Launching with
  `--disable-sync --disable-background-networking --no-service-autorun --disable-features=msEdgeFirstRunExperience`
  plus `close_extra_profile_windows(profile, keep=<page>)` removed it: a fresh profile then opened only the page
  and a translate bubble (344×206), and the sweep closed the bubble.
- The real link `https://event.demio.com/join/RWmpDst4IJH5zq15` opens the webinar page (title contains
  "need to know to protect your family - Demio"); `probe` without `--auto-accept`: zero clicks, zero alerts, page
  window selected over the bubble, browser closed with no leftover processes. No registration wall appeared.
- Still unmeasured: a real Demio/Meet registration wall, and a recorded webinar (WebRTC capture + per-process
  audio). `docs/live-acceptance.md` §7.

## 2026-12-29 — a Demio webinar recorded black; the picture comes from the display

Entry `0bbaee7b` (19:30) joined fine and produced a 131 s file with audio and **every frame black**: the runner log
reads `capture is black (max luminance 0, streak 1)` at 19:30:13, 19:31:13, 19:32:14, then the 3-check guard
stopped it and the entry ended **done** with `the finished file is black … tail 0`.

Measured on a throwaway Edge window showing a white page, OBS 33.0.3, probe scene live, luma = brightest pixel:

| window_capture method | 3 (WGC) | 2 (DXGI) | 1 (BitBlt) | 0 (auto) |
| --- | --- | --- | --- | --- |
| Edge `Chrome_WidgetWin_1` | 0 | 0 | 0 | 0 |

Same OBS, same session: a `color_source` reads 105 and Zoom's windows had always rendered at 2/1, so this is about
Chromium, not about the session (unlocked: `OpenInputDesktop` returned a handle) or OBS rendering. `monitor_capture`
on the primary display reads **255**.

Fixes measured live afterwards: `Platform.capture` (`window` for Zoom, `display` for Demio/Meet), the monitor chosen
from OBS's `monitor_id` property list by the window's screen rect (`window_manager.window_rect`), and the browser
picture source renamed to `<platform> display` — because `RemoveInput`/`RemoveScene` return `true` but only apply
about **2 s later**, so the remove-then-recreate that a kind change needs was rejected with `CreateInput: {}`.

The same evening's webinar was then recorded by hand on that display capture: 412.999 s, 12.5 MB, one video stream,
one audio stream, `verify` PASS, luma 255 at both the middle (206 s) and the tail (411 s).

Not covered by this: a page that shows a join control (the 19:30 page was already inside the webinar pre-show; the
watcher logged `25s … without a join/mute control`), Google Meet, and registration walls.

The same session showed the audio counterpart. With the page audibly playing, `Demio audio`
(`wasapi_process_output_capture` on the Edge window) recorded **-91.0 dB** — digital silence — while `Desktop Audio`
for the same minutes held **max -13.5 dB**. A `volumedetect` of the file so far is the proof:

| window | mean | max |
| --- | --- | --- |
| 292–305 s (application capture only) | -91.0 dB | -91.0 dB |
| the desktop-device stretch before it | -40.6 dB | -13.5 dB |

So a browser session's audio comes from the desktop device: `scene.prepare` creates no `<platform> audio` source for
`CAPTURE_DISPLAY`, mutes only `Mic/Aux` and actively unmutes `Desktop Audio` (a previous Zoom run leaves it muted).
The cost is that any other sound the machine plays during a browser session is in the mix.
