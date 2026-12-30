# TODO

Remaining work. Everything else — scheduling, joining, dialog handling, recording, crash resume, notifications,
recurrence/tz, calendar sync, run history, HTML reports, disk/lock/black guards — is implemented and covered by
`python -m unittest discover -s tests -t .` The items under "Blocked" are open because they need something a test
machine cannot provide: a live meeting or your unlocked desktop. The optional items are behaviour not yet built.

## Blocked on a live session

Phase C = the seven items below, run from `docs/live-acceptance.md`. As of 2026-11-28 both tasks are registered
and the runner (pid 11156) is live, so items 3–4 need only scheduled events, not setup; 1–2 and 6 need a real
link, and 5 needs the desktop locked by hand. `docs/spikes.md` closes the one code question (re-pointing mid
recording cannot stop the output), so nothing below is waiting on a code change.

- [ ] **P4: 5-minute recording acceptance** — record a real meeting, then `python main.py verify "<file>"
      --expected-minutes 5`: it checks one video stream (Zoom window only), audio present, and duration. The
      *picture* half still needs eyes: no desktop, no notifications; audio must be Zoom only (no system sounds,
      no mic) — ears.
- [ ] **P4: stop when the meeting window closes** — *process-exit half verified 2026-11-15*: Zoom killed mid-recording
      → `Zoom process exited` → recording stopped, remuxed, `verify` PASS, frame luma 255. Still unproven: the window
      disappears while `Zoom.exe` stays resident (`close_grace`, 5 s) — needs a meeting that ends normally rather
      than a kill.
- [ ] **P4: OBS killed while recording** — *file half verified 2026-11-14*: a real OBS 33.0.1 recording force-killed
      mid-flight leaves a playable mkv (`ffprobe`: h264 1920×1080, aac, 5.733 s, 4.3 MB). Still needs a meeting for
      the other half: the next start must resume as part 2.
- [ ] **P6: two unattended cycles** — schedule two meetings end to end with no interaction; both must be `done`
      with a verified file and a run-history line.
- [ ] **P6: kill the app mid-meeting** — *reconciliation verified 2026-11-14 with a synthetic crash*: an entry left
      `running` + a real OBS recording no entry owns → `run --drain` logs `marked 1 interrupted entry/entries as
      failed` and the orphan warning; `--stop-orphan-recording` stops it, and the file plays (`ffprobe`: 7.233 s,
      h264). Still needs a meeting to kill the runner *during* a recording.
- [ ] **P6: locked session** — lock Windows before a scheduled start; expect exit 9, a clear log line, and no
      file. (The check and the display-awake call are unit-tested; the locked state itself is not reproducible
      in CI.)
- [ ] **Chat panel + transcript** — join a meeting and confirm `clicking 'Chat' … to open the chat panel` followed
      by `chat click verified`, a message in `<output-dir>/<stamp>_chat.txt`, no second toggle click, and (second
      meeting) an already-open panel produces no open click. The labels/bands in `rules.json` → `"chat"` are
      unmeasured until this runs; synthetic geometry is tested in `tests/test_chat.py`.

## UI layout (agreed 2026-12-29, phased)

The page's information order is inverted: the 14-field add form owns the first screen, the next recording is a
timestamp below it, and the admin cards (rules, teach, log) push the page to ~4 300 px. Phases, each shippable:

- [x] **Phase 1 — hero + compact form.** Next recording as the top card (title, time, countdown, platform, last-run
      result, Record now/Edit/Peek); "Add event" reduced to Date + Time + Link + Add with a `More options`
      disclosure for platform/note/invite/repeats/timezone/folder/email/name/mic. *(2026-12-29)*
- [x] **Phase 2 — one job per view.** Tabs `Calendar` (calendar + schedule + compact form), `Runs` (capped to 5 +
      All runs, clear behind `⋯`), `Settings & rules` (settings, teach, rules, log). The calendar tab fits in
      900 px at 1280×900. *(2026-12-29)*
- [x] **Phase 3 — header polish.** Dropped `pid`; the hero shows the next title/time/platform/countdown;
      Start/Stop is one stateful button; Peek moved into the hero. *(2026-12-29)*

## Optional

- [ ] **Zoom-native recorder mode** — `"recorder": "obs"|"zoom"`; drives the Zoom client's own recorder
      (`Alt+R`, host/co-host only), best fidelity, no OBS scene.
- [ ] **Auto-leave after a run** — close the meeting or waiting-room window when a session ends. `probe --leave`
      can close it; a recording cannot, so a waiting-room window is left for the next run to dismiss.
- [x] **Teach mode in the UI** — a card lists one screenshot per unrecognised window class; naming the button
      appends a validated rule to `rules.json` (denylist wins, no duplicates, nothing clicked without a rule).
- [ ] **Consent notice** — post "this meeting is being recorded" in the Zoom chat when recording starts.
- [x] **Per-event microphone** — `"mic": true` per entry (UI checkbox, `add --mic`, `edit --mic`); the scene gets a
      `wasapi_input_capture` source, enabled/disabled per entry, global `Mic/Aux` stays muted.

## Done since the plan
- [x] **Both tasks registered on this machine** (2026-11-20, `setup.bat`): `schtasks /Query /XML` reads back
      `ZoomRecorder` = logon trigger, `ExecutionTimeLimit=PT0S`, `MultipleInstancesPolicy=IgnoreNew`,
      `RestartOnFailure` 3 × `PT1M`, `LogonType=InteractiveToken`, and `ZoomRecorder-watch` = every `PT5M`,
      `ExecutionTimeLimit=PT1H`. The resident runner holds `schedule.json.lock`; the watchdog's 5-minute
      "another runner holds …" lines are the expected loss, not a second recorder.
- [x] `setup.bat` re-run 2026-11-28 on this checkout: `ZoomRecorder` + `ZoomRecorder-watch` re-registered
      (`InteractiveToken`, `PT0S`, `IgnoreNew`, restart 3 × `PT1M`), Desktop/Start-menu shortcuts written, runner
      live, `doctor.bat` green (OBS 33.0.1, OCR `True`); the failed `d0945b20` entry was removed.
- [x] `tzdata` pinned — a fresh `.venv` (2026-11-20) had no tz database, so `ZoneInfo("UTC")` in
      `recurrence.normalize_spec` raised `ZoneInfoNotFoundError` and a repeating entry could never re-arm.

- [x] Run history (`logs/runs.jsonl`) + `python main.py runs`
- [x] Per-run HTML report with embedded screenshots (`logs/reports/`)
- [x] `install --restart-on-failure` (Task XML) and `install --drain`
- [x] Locked-session abort (exit 9), display held awake, un-minimise on black frames
- [x] Free-text IANA timezone in the UI (any zone, not a fixed list)
- [x] `main.py edit <id>`, per-entry folder validation at save
- [x] Teach mode card in the UI (`teach.py`, `/api/shots`, `/api/rules`)
- [x] Per-event microphone (`scene.ensure_microphone`, verified against OBS 33.0.1: created enabled, disabled
      without deletion)
- [x] `install --watchdog` (periodic `run --drain`), plus `runner_needed` in `status`/`--json` and a red runner chip
      in the UI when a pending start has no runner
- [x] Repeats badged on **every** occurrence in the UI calendar (`/api/occurrences`, `recurrence.occurrences_between`)
- [x] OCR ladder pinned in `requirements.txt`; without it the watcher was blind and every join stalled (2026-11-15)
- [x] OBS program scene made live before recording — black recordings had valid streams and luma 0 (2026-11-15)
- [x] Small frames are OCR'd at 2× — the prejoin "Join" label is invisible at 1:1, which cost the 21:00 meeting
      (exit 4); boxes are divided back so clicks still land (`ocr._scale_words`, 2026-11-15)
- [x] One alert per unchanged unknown dialog (346 PNGs / 18 MB in 20 minutes before, 2026-11-15)
- [x] Remux patience scales with file size, `+faststart` is skipped above 4 GB, and a failed remux deletes its
      partial mp4 (an 11 GB header-less file was left beside the good mkv, 2026-11-15)
- [x] The prejoin email path raises the prompt before clicking the field, like the dismiss path always did — without
      it the click hit another window, the keystrokes vanished and Join stayed disabled (2026-11-16 09:00, exit 4)
- [x] `RunnerLock.acquire` re-reads the file and only counts the lock as held when the pid on disk is its own, so a
      replaced or hand-deleted lock cannot leave two runners recording the same entry (2026-11-16)
- [x] Recordings are named after the meeting topic the prejoin window showed, not the meeting id: the 18:00 file
      came out as `zoom-89538600487` although Zoom had displayed "Day 1 of Wealth Workshop" (2026-11-16)
- [x] The "This meeting is being recorded → OK" notice is clicked (`0K` accepted, which is how OCR reads it) and the
      note-taking / stage / ATL windows are never scanned, clicked or screenshotted (2026-11-16)

- [x] OBS is launched **without** `--startrecording`, the scene is prepared, then `StartRecord` is sent
      (2026-11-28): the adopted auto-recording captured OBS's own (black) scene, preparing the scene stopped it,
      and the resume's `StartRecord` was rejected with `{}` — exit 5, a black 5 s file. `ObsController.start_record`
      retries a rejected request for 8 s, and a hidden meeting window is now selected (`allow_hidden`, visible
      windows win) and revealed with `show_window` before the capture is re-pointed.
- [x] A hidden frame titled `Zoom Workplace` is no longer treated as the meeting (2026-11-28): after the call
      ended, Zoom left two hidden `ConfMultiTabContentWndClass` frames behind and `allow_hidden` kept the
      recording alive — 80 minutes / 4.16 GB of black. Home titles are now skipped when hidden, and three
      consecutive black checks stop the recording and keep the file (`BLACK_STOP_STREAK`).

- [x] The finished file is checked at its **tail** as well as the middle (2026-11-28): `sample_luma(at=…)`
      silently clamped to `duration/2`, so an 80 s black tail after 89 bright minutes read 255 at every
      timestamp. Timestamps are now honoured (one second of headroom), `cli` samples the middle and the last 2 s
      and raises `needs_attention` if either is black, and `launch_obs` defaults to *not* recording.
- [x] A browser page is recorded from its **display**, not its window (2026-12-29): Chromium renders black through
      every OBS window-capture method (measured, Edge + 33.0.3: luma 0 at 0/1/2/3, while Zoom renders at 1/2), so
      `Platform.capture` picks `monitor_capture` for Demio/Meet, aimed at the display holding the maximised window
      (`scene.monitor_choice`, `window_manager.window_rect`), under its own source name. Its **audio** comes from
      OBS's desktop device too: the application capture of the Edge window measured -91 dB while the same minute of
      `Desktop Audio` held -13.5 dB, so `prepare` now unmutes `Desktop Audio` and mutes only `Mic/Aux` for a browser
      session. One real Demio webinar then recorded end to end: 412.999 s, audio + picture, `verify` PASS, luma 255
      at middle and tail.
- [x] Peek answers both halves (2026-12-29): the program-scene screenshot, plus the peak level of the last 5 s of the
      file OBS is writing (red `(silent)` when it is at or below -60 dBFS) and a playable 5 s mp3 clip
      (`postprocess.audio_snapshot`, `/api/peek`). obs-websocket exposes no audio levels — `GetInputAudioLevels` is
      rejected on 33.0.3 — so the numbers and the clip come from the recording itself (measured: 0.9 s per call).
- [x] A black finished file is no longer filed as `done` with exit 0 (2026-12-29): `cli.finished_exit_code` maps a
      black middle **or** tail — and a file without streams — to exit 7, so the entry ends `failed` and the
      `needs_attention` alarm fires. Proven on a generated black clip (luma 0 → 7) and on the good file (`None`);
      the 19:30 Demio run that exposed it (131 s of black, `done`) had its file deleted.

## Verification notes

- Full suite: `.venv\Scripts\python.exe -m unittest discover -s tests -t .`
- Static check: `.venv\Scripts\python.exe -m pyflakes *.py tests/*.py` (not a runtime dependency — `pip install pyflakes` first)
- Live-meeting evidence collected so far: `docs/spikes.md`
- Acceptance criteria: `PLAN.md` §5 (P4–P6)
