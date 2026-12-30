# zoom-auto-recorder

Schedules a meeting, opens it (the Zoom desktop client, or a Demio / Google Meet page in its own browser window),
maximises the meeting window, starts an OBS Studio recording over `obs-websocket` v5, and stops that recording
when the meeting window closes.

Windows only — it drives the Win32 window APIs and the conferencing app.

```
zoom-auto-recorder/
├── main.py, cli.py        # entry point; commands, runner, session flow, exit codes
├── store.py               # schedule.json (entries + settings), roll-forward, lock, stop marker
├── scheduler.py           # date parsing, countdown
├── recurrence.py          # RRULE + timezone maths (the only place occurrences are computed)
├── platforms.py           # per-platform facts: URL host, window classes, rule scope, OBS exe
├── browser.py             # a webinar page in its own --app browser profile, closed after the session
├── window_manager.py      # zoommtg launch, window discovery/selection, clicks, typing
├── obs_controller.py      # obs-websocket v5 client, record control, crash-marker guard
├── scene.py               # OBS scene: window capture, per-process audio, mic policy
├── postprocess.py         # remux, rename, ffprobe verification
├── watcher.py, dialogs.py, forms.py, chat.py # loop; dialog/registration/chat rules; panel state
├── ocr.py, win_capture.py # Windows OCR words and boxes; window frames, black-frame check
├── rules.json             # dialog labels and limits (data, not code)
├── webui.py, ui.html      # localhost calendar/control panel (token-guarded, single instance)
├── notify.py, invite.py   # webhook; pasted-invitation parsing and meeting identity
├── ics.py, report.py      # .ics import; per-run HTML report
├── teach.py, defaults.py  # teach mode; values shared by CLI, UI and runner
├── zoom_account.py        # reads the Zoom email from the client's own config
├── setup.bat, doctor.bat  # one-shot install; read-only health screen
├── assets/, tools/        # shortcut icon; the script that draws it
├── requirements.txt, pyproject.toml
├── docs/, tests/
└── MACHINE.md             # per-machine facts, gitignored (see AGENTS.md)
```

## Requirements

- Windows 10/11, Python 3.13 (`setup.bat` builds the venv with `py -3.13`; `requires-python` enforces it).
- Zoom desktop client, installed and **signed in** — or Chrome/Edge for the browser platforms (Demio, Google Meet).
- OBS Studio 28+ (ships obs-websocket 5.x). No scene to build: the recorder creates the Zoom-window capture and
  the per-process audio source itself and makes that scene live before every recording.
- Text recognition for Zoom's dialogs comes from Windows OCR via `pywinrt`; `pip install -r requirements.txt` pins it.
  Without it the watcher cannot read a single label and every join stalls at "Enter your email and name" — the
  log says `OCR failed: No module named 'winrt'`.

## Usage

```powershell
python main.py record `
  --url "https://us02web.zoom.us/j/81234567890?pwd=abcDEF123" `
  --start "2026-11-09 18:30" `
  --output-dir "./recordings"
```

The platform is read from the link (`zoom.us`, `demio.com`, `meet.google.com`); a self-hosted or renamed host needs
`--platform`. Browser platforms open in a dedicated `--app` window under
`%LOCALAPPDATA%\zoom-recorder\browser\<platform>`, so the window the recorder owns is identifiable and its audio
capture stays limited to it:

```powershell
python main.py record --url "https://meet.google.com/abc-defg-hij" --start "2026-11-09 18:30"
python main.py add "11/9/26 10am https://my.demio.com/ref/AbCdEf123"
```

A page that asks for a name/email before the join control (the Zoom-webinar registration shape: First name /
Last name / Email + Register) is filled from the entry's **Registration name** and email — the name/email in the
Settings card are the defaults — and submitted only after every field is verified:

```powershell
python main.py record --url "https://webinar.example.com/register/abc" --start "2026-11-09 18:30" `
  --name "Ada Lovelace" --email "ada@example.com"
```

Labels live in `rules.json` → `"registration"`. Nothing is typed without a configured identity, and a field that
does not take its value after two attempts raises `needs_attention` instead of submitting a partial form. Google's
sign-in wall is **not** automated: sign the recorder's browser profile in once, and the session reuses it.

Start with a password-protected OBS server:

```powershell
$env:OBS_PASSWORD = "secret"
python main.py record --url "https://zoom.us/j/81234567890" --start "2026-11-09 18:30"
```

Validate everything without recording (or waiting):

```powershell
python main.py record --url "https://zoom.us/j/81234567890" --start "2026-11-09 18:30" --dry-run
```

| Option | Default | Meaning |
|---|---|---|
| `--url` | required | Zoom join link **or a whole pasted invitation** — the link, the spaced meeting ID and `Passcode:` are extracted, and the passcode is put in the URI so Zoom never asks for it |
| `--start` | required | Local wall-clock time, `YYYY-MM-DD HH:MM` |
| `--output-dir` | `./recordings` | Directory for the recording; OBS is pointed here when possible |
| `--obs-port` | `4455` | OBS WebSocket port |
| `--obs-password` | `$OBS_PASSWORD` | OBS WebSocket password; a trailing CR/newline in the environment value is trimmed |
| `--obs-exe` | auto-detect | `obs64.exe` to launch when OBS is not running |
| `--launch-mode` | `zoommtg` | `zoommtg` = desktop client via protocol handler, `https` = browser |
| `--join-timeout` | `300` | Seconds to wait for the meeting window |
| `--join-delay` | `0` | Extra seconds between maximising Zoom and recording |
| `--max-duration` | `0` (no limit) | Optional safety cap in seconds. By default a recording ends **only when the meeting does**. |
| `--close-grace` | `5` | Seconds without a Zoom meeting window before OBS is stopped |
| `--waiting-room-timeout` | `1800` (30 min) | Stop if still in the waiting room after this long; `0` waits forever. In-meeting recordings are unaffected |
| `--notify` | settings | Webhook POSTed on `done`/`failed`/`needs_attention`/`missed` (Slack, Discord, any JSON endpoint). Carries `text` and `content` plus machine fields; one retry, 5 s, never blocks a run. Defaults to the URL saved in the UI |
| `--steal-meeting/--no-steal-meeting` | on | Answer Zoom's "Join new meeting? … Leave & join" so the scheduled meeting starts. `--no-steal-meeting` leaves the dialog alone (the run then raises `needs_attention`) instead of pulling you out of a meeting |
| `--quality` | `auto` | `720p` / `1080p` sets OBS's canvas **and** output resolution before recording (verified by reading it back); `auto` keeps OBS's configuration |
| `--retention-days` | `0` (keep) | Delete recordings older than N days after a run — media files only, never the log or the dialog screenshots |
| `--min-free-gb` | `2` | Refuse to start below this free space; `0` disables |
| `--window-class` | none | Extra Zoom window class treated as the meeting window (repeatable) |
| `--window-title` | none | Regex on the meeting window title (case-insensitive) |
| `--dry-run` | off | Print prerequisites, connect to OBS, exit |
| `--keep-recording-on-interrupt` | off | Ctrl+C stops waiting but leaves OBS recording |
| `--fail-if-past` | off | Error instead of starting immediately when `--start` has passed |
| `--log-file` | none | Also write logs to a file |
| `-v/--verbose` | off | Debug logging (window candidates, OBS requests) |

## Add events and record them

Adding an event never starts anything by itself — a runner must be alive.

```powershell
python main.py add "11/9/26 10am https://us06web.zoom.us/j/85091120436" --note standup
python main.py add --url "https://zoom.us/j/81234567890?pwd=abc" `
  --start "11/9/26 2:00 pm" --repeat weekly
python main.py list                  # pending entries
python main.py list --all --json     # full history, machine-readable
python main.py remove 4bfaf89e       # by id
python main.py edit 4bfaf89e --start "2026-11-20 10:00" --note "Weekly sync"
python main.py edit 4bfaf89e --rrule "FREQ=WEEKLY;INTERVAL=2;BYDAY=WE" --tz Europe/London
python main.py add --url … --start … --mic   # also capture this machine's microphone
python main.py run                   # resident: wait, record, repeat
python main.py run --once            # record at most one due event, then exit
python main.py run --drain           # process what is due, exit instead of waiting
```

Dates accept `2026-11-09 10:00`, `2026-11-09T10:00`, `11/9/26 10am`,
`11/9/26 10:00` and `11/9 14:00` (current year). `--repeat weekly|weekdays`
re-arms the event after each recording (weekdays skips Saturday/Sunday).

`schedule.json` is plain JSON next to the tool (`--schedule` overrides it):

```json
{
  "version": 1,
  "entries": [
    {
      "id": "4bfaf89e",
      "url": "https://us06web.zoom.us/j/85091120436?pwd=abc",
      "start": "2026-11-09 10:00",
      "tz": "America/New_York",
      "rrule": "FREQ=WEEKLY;BYDAY=MO",
      "anchor": "2026-11-09 10:00",
      "repeat": null,
      "output_dir": null,
      "note": "standup",
      "email": null,
      "mic": false,
      "status": "pending",
      "created": "2026-11-09 09:00:00",
      "last_exit_code": null,
      "last_path": null
    }
  ]
}
```

The `rrule`/`tz`/`anchor` fields carry the recurrence; `repeat` is the legacy alias older schedules use, and
unknown keys are ignored on load. Global defaults live beside the entries as `settings.output_dir`,
`settings.email`, `settings.notify_url` and `settings.calendar_url`.

Runner semantics:

- Picks the earliest `pending` entry, records it, writes `done`/`failed`, the
  exit code and the verified file path, then continues. It stays resident while
  the schedule is empty (Ctrl+C or `--drain` ends it) and re-reads the file
  every `--poll` seconds, so events added later are picked up.
- An entry that became due while the runner was down is recorded if it is at
  most `--max-late` seconds late (default 600); older entries become `missed`.
- Stopping: `python main.py stop` (or the GUI's **Stop runner**) writes `schedule.json.stop`, which the runner polls
  while waiting, between entries and during a recording — then it stops OBS cleanly and exits. **Never kill the
  process**: a killed runner skips `StopRecord` (the file is left open) and its entry stays `running`.
  `stop --wait 15` blocks until the runner is gone; `status` shows the pid if you must.
- Entries are strictly sequential; a meeting that starts during another is
  queued, not dropped. A lock file (`schedule.json.lock`) prevents two runners — a second one exits with
  "another runner holds …".
- A crash leaves an entry `running`; the next start marks it `failed` and warns
  about any OBS recording no entry owns (`--stop-orphan-recording` stops it).
- The recorded file is verified (non-empty, found on disk even if OBS did not
  report a path). Missing file → exit 7. Less than `--min-free-gb` free → exit 8.
- The desktop session must be unlocked. A locked session is refused up front (exit 9) instead of producing a black
  rectangle with audio, and the display is held awake for the length of the session so a screen-blank timeout
  cannot black out a meeting.
- `--output-dir` on `add` overrides the runner's default folder per meeting.

## Local calendar UI

```powershell
python main.py gui                 # http://127.0.0.1:8765, opens the browser
python main.py gui --port 8800 --no-open
```

The page is one screen for the daily question and tabs for everything else:

- **Hero** — the next recording (or the one running now): title, local time, countdown, platform and the last
  result for that link, with **Record now**, **Edit** and **Peek** (no `pid`; the runner chip only says
  running/needed/stopped). When nothing is pending it becomes an **Add event** prompt.
- **Calendar** tab — month calendar, the **Schedule** table (When/Status/Note/Link/File, with Edit, Duplicate,
  Details and Remove; **Record now** lives in Details) and the compact add form: Date, Time, Meeting link, Add.
  `More options` holds platform, note, invitation paste, repeats, timezone, folder, email, registration name and
  microphone; editing an entry opens them so nothing is hidden.
- **Runs** tab — the newest 5 of `logs/runs.jsonl` with **All N runs**, Report/Chat/Verify/Show per row, and the
  destructive clear behind the `⋯` menu.
- **Settings & rules** tab — settings, teach a dialog, the rule list and the live runner log.

Days are badged with the **time** of each event on that day, and a repeating event is badged on **every day it
will run** (the occurrences come from `recurrence.py` via `/api/occurrences`, so the grid and the runner cannot
disagree). Clicking a day with one event opens it for editing; a day with several scrolls to the entry table.

Add form (Date, Time and Meeting link are visible; the rest is under **More options**):

- **Date / Time** — clicking a calendar day fills the date; a fresh page defaults to the next half-hour, and a
  start in the past is flagged (the runner only takes it within `--max-late`). Clicking a day that already has one
  event opens that event instead, so a repeat date edits the whole series.
- **Meeting link / Platform** — a Zoom join link, a Demio link or a Google Meet link; the platform is read from
  the host (`auto`, the default) and can be forced for a self-hosted or renamed host. A whole Zoom invite can be
  pasted into the link field; the meeting ID and passcode are extracted.
- **Paste an invitation** — one field takes a join link or a whole invite (`Meeting ID: … Passcode: …`);
  **Read invite** fills the link with the passcode and shows the meeting it understood. URL, timezone, folder,
  email and date are validated per field before **Add event** (and on blur), and the button cannot double-submit.
- **Repeats** — once / daily / weekly / every 2 weeks / monthly, with weekday checkboxes and an end
  (never / on a date / after N times). This builds a real RRULE, and the line under the form previews the
  next five occurrences, computed by the same code the runner uses.
- **Timezone** — a free-text field with common zones suggested (any IANA name works), **defaulting to Eastern
  (America/New_York)**; empty means this machine's zone. The zone is stored on the event, so a 10:00 Eastern
  meeting stays 10:00 Eastern no matter what zone this machine reports. Preview times are shown in the machine's
  zone, which is when the recording will actually start.
- **Save this one to** — per-event recordings folder, overriding the global one.
- **Zoom email** — per-event prejoin address, overriding the Settings default.
- **Registration name** — per-event full name for a registration wall (`rules.json` → `"registration"`); the
  Settings value is the default. With no name or email configured, a wall raises `needs_attention` instead of
  submitting a half-filled form.
- **Settings** card — recordings folder (`settings.output_dir`), Zoom email (`settings.email`), registration name
   (`settings.name`), and an optional **notify webhook** (`settings.notify_url`). The runner re-reads the folder per
   event and the webhook per run, so changes take effect without a restart.

- **Teach a dialog** card — the watcher's screenshots of dialogs it did not recognise (one per window class).
  Type the button you can see, pick a scope, and **Teach** appends a rule to `rules.json`: denylisted labels are
  refused, an already-handled label is not duplicated, and nothing is clicked until it has a rule.

- **Also record my microphone** — per entry, off by default. Remote audio is always captured; with this ticked
  the scene gets a `wasapi_input_capture` source, enabled for that entry and disabled again for the next one
  (`--mic` / `--no-mic` on `add` and `edit`). The global `Mic/Aux` device stays muted, so a voice is never in
  the mix twice.

- **Runs** tab — the newest 5 of `logs/runs.jsonl` with status, length, size and file, and **All N runs** to show
  the newest 20. **Report** and **Chat** open the self-contained artefacts from `logs/reports/` and
  `<folder>\*_chat.txt`; **Verify** runs ffprobe and shows PASS/FAIL inline; **Show** opens Explorer with the file
  selected. Every action is restricted to files the run log itself names. **Clear history…** (in the `⋯` menu)
  deletes the log after a confirm — the same as `runs --clear`: recordings, reports and screenshots stay. Nothing
  clears this tab automatically.
- **Rules in `rules.json`** — the file's rules with their scope and labels, and **Disable** removes one (a `.bak`
  copy is written first). A rule learned in the Teach card appears here immediately.
- **Import feed now / Test webhook** — run the same calendar import as the runner and report how many meetings were
  added (the last import time is shown under Settings), and deliver one test notification to the configured webhook.
- **Peek** — one screenshot of OBS's program scene, for "is the capture black?" without opening OBS, **plus the
  sound of the file being written**: the peak level of its last 5 s (red `(silent)` at or below -60 dBFS) and a 5 s
  clip you can play in the dialog. obs-websocket has no level API (`GetInputAudioLevels` is rejected on 33.0.3), so
  both come from the recording itself; the call takes about a second. It uses the OBS password from `OBS_PASSWORD`
  or `gui --obs-password`.
- **Runner log** — follow, an **errors only** filter, pause/resume, **Latest**, and **Download**.
- **Entry details** — per-entry run history with the same report/verify/show actions.
- Keyboard: `n` focuses a new event, `g` jumps to today, `/` focuses the log filter, `Esc` cancels an edit; leaving
  with unsaved add-form changes prompts first. Below 700 px the schedule table becomes cards.

Security and tokens: it binds to `127.0.0.1` only, embeds a per-launch token and rejects requests without it, a
non-local `Origin`/`Host`, or a non-JSON POST — a desktop control panel, not a network service. Only one instance
can own the port; a second launch exits with a message telling you to reuse the running one. An open tab from a
previous launch reloads itself once when it sees a 401, because its baked-in token no longer matches.

## One-time setup on a machine

```powershell
.\setup.bat     # venv + requirements + logon task + watchdog, then prints status
.\doctor.bat    # read-only health report: runner, OBS, OCR, tasks, last runs, newest files
```

`setup.bat` is idempotent — run it again after a `git pull` or when a machine is rebuilt; it stops any stray runner
before registering, so it never leaves two of them. It refuses with a clear message when Python 3.13 or Task
Scheduler is unavailable, and it must run from **your** terminal (per-user tasks; a service or an
agent shell is denied `schtasks /Create`).

`doctor.bat` answers "is it working?" in one screen: `status` (pid, counts, next event, OBS socket), the OBS version
and record folder, whether Windows OCR is available, both task states, the last three runs with exit codes and
paths, and the three newest recordings with sizes.

The scripts are convenience wrappers, not the mechanism: the durable parts are the two Task Scheduler entries
(logon runner with restart-on-failure, plus a 5-minute `run --drain` watchdog) and the checkout itself. A shortcut is
only the thing you click:

```powershell
python main.py install --restart-on-failure --watchdog --shortcuts   # adds "Zoom Recorder" to the Desktop and Start menu
```

`--shortcuts` writes a `.lnk` pointing at `pythonw.exe main.py gui` (the UI), with `assets/zoom-recorder.ico` as its
icon, so double-clicking opens the calendar and never a console. The mark is a recording dot inside a lens ring on an
indigo plate: drawn per size (thicker ring below 32 px, no brackets below 48 px) by `tools/make_icon.py`, which also
writes a size strip to `%TEMP%` for eyeballing 16/24/32/48/64 px. Delete `assets/zoom-recorder.ico` and the shortcut
falls back to the interpreter's own icon.
For a command on `PATH` instead, `pipx install .` works — `pyproject.toml` declares the `zoom-recorder` entry point
and mirrors `requirements.txt`; a plain `pip install .` is the same thing without isolation. Neither replaces the
scheduled task: a service cannot drive Zoom's windows (session 0 has no desktop), so "always running" means
"Task Scheduler at logon", which is what `install` registers.

## Start at logon

```powershell
python main.py install --restart-on-failure --watchdog   # recommended: also covers a dead runner
python main.py install              # Task Scheduler ONLOGON, starts it immediately
python main.py status               # runner pid, counts, next event, OBS warning
python main.py status --json
python main.py uninstall
```

`install` uses `schtasks /SC ONLOGON`, which cannot express restart-on-failure
and defaults to a 72-hour execution limit — a resident runner would be killed on
day 3. `install --restart-on-failure` registers via Task Scheduler XML instead:
logon trigger, `ExecutionTimeLimit=PT0S` (unlimited), `MultipleInstancesPolicy=IgnoreNew`
(a double start is ignored; the runner's own lock also guards), and
`RestartOnFailure` every minute, up to 3 times when the runner exits non-zero.
An exit 0 (stop marker, or `--drain` done) is not a failure and is not restarted.

`install --drain` registers `run --drain` instead: at logon it records anything
already due and exits, for a machine that should not keep a recorder alive all
day. It combines with `--restart-on-failure`.

`--watchdog` registers a second task, `<name>-watch`, running `run --drain` every `--watchdog-minutes` (default 5,
max 10 — it has to stay inside `--max-late`, or the entry would age out before the sweep sees it). When the
resident runner is alive the watchdog loses the lock race and exits with "another runner holds …"; when it is dead
the watchdog records what is due and marks the rest `missed`. That is the difference between a forgotten runner and
a logged state.

`status` and the UI answer the same question from the same predicate: a pending entry starting within 10 minutes
with no runner alive prints a red `warning` line (`"runner_needed": true` in `--json`) and the UI's runner chip turns
red at `needed`. The UI cannot record anything by itself — **Start runner** spawns the process, the watchdog is what
does it when nobody is looking.

## Run history

Every session — runner or single-shot `record` — appends one JSON line to
`logs/runs.jsonl` next to `schedule.json` (`ts`, `entry`, `meeting`, `scheduled`,
`status`, `exit_code`, `seconds`, `path`, `detail`, `report`, `chat`). A failed append is a logged
warning, never a failed recording. A damaged line is skipped on read.

When the session took screenshots (dialog handling), the same run also writes
`logs/reports/<stamp>-<entry>.html`: the record, the final path, and every
screenshot embedded as a data URI, so the file stands alone. `runs` prints its path.

```powershell
python main.py runs                 # last 10, newest first
python main.py runs --limit 50
python main.py runs --json          # one object per line, for scripts
python main.py runs --clear         # delete logs/runs.jsonl (a new file starts on the next session)
python main.py runs --clear --reports   # also delete the per-run HTML reports
```

Clearing never touches recordings, screenshots or `runner.log` (that one is a rotating file the runner holds open).
The UI's Runs card is empty after a refresh.

## Verify a recording

The P4 acceptance questions, answered from the file itself:

```powershell
python main.py verify ".\recordings\2026-11-20_1000_Weekly sync.mp4"
python main.py verify .\recordings --expected-minutes 5   # newest file in the folder
python main.py verify <file> --json
```

It fails (exit 7) when there is more than one video stream — something besides the Zoom window got captured —
when audio is missing, when the duration is zero, or when the duration is more than 10% (at least 5 s) away from
`--expected-minutes`. Exit 0 means: one video stream, audio present, length as expected.

## Import a calendar (file or feed)

```powershell
python main.py import-ics calendar.ics --dry-run          # preview
python main.py import-ics calendar.ics
python main.py import-ics "https://calendar.google.com/calendar/ical/…/basic.ics"
```

Only events containing a Zoom link are imported. The RRULE is kept (`FREQ`, `INTERVAL`, `BYDAY`, `UNTIL`, `COUNT`)
and so is `TZID`, so "every 2 weeks on Wednesday at 10:00 New York" is scheduled as exactly that; a rule this
recorder cannot express (`BYMONTHDAY`, `WKST`, …) imports as a single occurrence and is logged. Duplicates are
detected by **meeting identity + start**, not by URL string, so the same meeting pasted as a link and as
"Meeting ID: …" is one entry.

**Google Calendar without OAuth:** Settings → *Integrate calendar* → copy the **secret address in iCal format**,
paste it into the Settings card's **Calendar feed** field (or pass `--calendar-url`) and the runner re-imports it
every 15 minutes. Deletions in Google are not propagated — a cancelled meeting stays scheduled and the join simply
fails — and Google refreshes the feed with some delay.

## What happens, in order

1. `--start` is parsed as naive local time. If it is in the future, a live
   countdown blocks in 0.5 s slices; remaining time is recomputed from the wall
   clock, so the deadline does not drift and Ctrl+C works instantly.
2. The link is converted to `zoommtg://zoom.us/join?action=join&confno=…&pwd=…`
   and handed to the OS (`os.startfile`), which launches the Zoom client. If the
   protocol handler is missing, the raw link opens in the browser instead.
3. Top-level windows are enumerated, filtered to `Zoom.exe`, scored by window
   class/title, and the meeting window is restored + maximised
   (`ShowWindow(SW_RESTORE)` then `SW_MAXIMIZE`), then raised to the foreground
   best-effort.
4. OBS is connected over WebSocket, `GetVersion` confirms the session, and the
   record directory is redirected to `--output-dir`.
5. `StartRecord` is sent and **confirmed** by polling `GetRecordStatus` — the
   tool never assumes the recording started.
6. The **scene is configured** for the meeting window and Zoom's audio (globals muted), and once per second the
   meeting **window handle**, the Zoom process, the OBS record state, free disk space and the capture itself are
   checked. Ten seconds in, and then every minute, a frame is read back from OBS: if it is black (hidden or
   minimised window, locked session) the window is revealed and the capture re-pointed once, and `needs_attention`
   is raised. Three black checks in a row — a window that went away rather than one that was recreated — stop the
   recording and keep the file, instead of recording black for an hour (measured 2026-11-28: 4.16 GB of black).
7. On exit, `StopRecord` is sent and confirmed, the original OBS recording
   directory is restored, the socket is closed, and the file path reported by
   OBS (`RecordStateChanged`) is logged.

### Chat in the recording

The in-meeting chat is opened once by clicking the **located** "Chat" label in the meeting toolbar (`chat.py`) —
never a keyboard shortcut, never a window fraction. Zoom scrolls the panel by itself while it is pinned at the
bottom; when it is not, Zoom's "new messages" indicator is clicked by label. That is the whole mechanism: Zoom
has no chat API, so this is OCR plus a verified click. A click that was verified as opening the panel is never
repeated, so an unreadable composer cannot toggle it shut; if the panel never appears within `max_opens`, one
warning is logged and the recording continues without it.

Every visible line inside the panel is also appended to `<output-dir>/<stamp>_chat.txt`, timestamped with when it
first appeared; the run record carries the path as `chat` and `runs` prints it. It is best effort by nature: a
message that scrolls off between two 700 ms polls is not transcribed, and OCR errors are copied verbatim. Labels
and bands live under `"chat"` in `rules.json`; `"enabled": false` turns it off. A layout whose labels differ
classifies as unknown → **no click**, one warning.

### Why the window handle and not the process

`Zoom.exe` keeps running after a meeting ends (tray icon, home window), so
"process exited" would never fire and "process alive" is always true. The stop
condition is therefore the disappearance of the meeting window that was
maximised, with process exit as a secondary trigger. There is **no time limit by
default**: a meeting that runs over keeps recording until the host closes it (or you are removed from it).
`--max-duration` is available as an opt-in cap.

## OBS fallback when OBS is not running

If the WebSocket is unreachable **and** no `obs*.exe` process exists, the tool
launches `obs64.exe --minimize-to-tray` with the executable's own directory as
the working directory (OBS requires it) and waits up to 45 s for the WebSocket.

It deliberately does **not** pass `--startrecording`: an output started by OBS's
own launch parameters records whatever scene OBS had last (measured 2026-11-28:
a black file from the user's own scene), cannot be given `--output-dir`, and is
what made the resume after that output stopped fail (`OBS rejected StartRecord`).
Once the socket is up the recorder points OBS at this meeting's window and
starts the output itself, so every file honours `--output-dir` and can be stopped.

Consequences to know about:

- If the WebSocket never comes up, nothing is recorded: the log says
  `OBS was launched but is not recording` and the run exits with code 3. There
  is no `obs --stoprecording` equivalent, so an auto-started recording could
  never have been stopped from this tool anyway.
- If OBS is already running but its WebSocket server is disabled, the tool does
  not launch a second instance (OBS does not support that usefully). It exits
  with code 3 and the exact setting to enable.

`SetRecordDirectory` needs obs-websocket ≥ 5.3. On older builds the tool falls
back to the `SimpleOutput.FilePath` (or `AdvOut.RecFilePath`) profile parameter
and restores the previous value on exit.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | recorded and stopped cleanly (or cancelled before recording) |
| 1 | bad input, Zoom could not be launched, or OBS was already recording |
| 2 | invalid CLI arguments (Click) |
| 3 | OBS unreachable / authentication failed / OBS not found |
| 4 | no Zoom meeting window within `--join-timeout` |
| 5 | `StartRecord` was rejected or never confirmed |
| 6 | OBS's socket dropped during recording. A single-shot `record` exits; the runner relaunches OBS and resumes into a "part 2", and the mkv written so far is playable |
| 7 | no usable recording file — missing, empty, or a black picture (check OBS/log) |
| 8 | not enough free disk space (`--min-free-gb`) |
| 9 | the Windows session is locked — the capture would be black; the entry stays pending |

## Tests

Pure-logic tests only — no Zoom, no OBS, no Windows API calls:

```powershell
python -m unittest discover -s tests -t . -v
```

Covered: date parsing (`2026-11-09 10:00`, `11/9/26 10am`, `11/9 14:00`),
countdown arithmetic/deadline drift, Zoom link → `zoommtg://` conversion,
meeting-window selection (home rejected, video pop-out outranked, class/title
overrides), OBS request confirmation/rejection, record-directory override +
restore, stop-path capture, schedule persistence/atomic writes,
due/wait/missed selection, recurrence roll-forward, runner locking, stop
markers, `.ics` parsing, disk preflight, UI token/Origin/Content-Type guards.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `OBS WebSocket not reachable at 127.0.0.1:4455` | server disabled or wrong port | enable Tools → WebSocket Server Settings; pass `--obs-port` |
| connect fails with authentication error | password mismatch, or a trailing CR in `$env:OBS_PASSWORD` | `--obs-password`; line endings in the environment value are trimmed |
| `Your request type is not valid` in OBS logs | `obs-websocket-py` 0.5.x installed | `pip install "obs-websocket-py==1.0"` |
| `no Zoom meeting window after 300s` | link opened in browser, waiting room, or a Zoom build with different window classes | confirm the desktop client is signed in; join manually; re-run with `-v` to see candidate windows; raise `--join-timeout` |
| recording is black although Zoom was on screen | OBS was outputting another scene — the recorder builds its own (`Zoom auto-recorder`) and switches to it | look for `switched the OBS program scene to …` in the log; nothing else to do |
| join stalls at "Enter your email and name" | no OCR engine, or no Zoom email configured | `pip install -r requirements.txt` (pywinrt), and set the email in Settings or `--email` |
| recording stops after a second | OBS output rejected `StartRecord` (disk full, output busy) | check OBS log; free space; close other recordings |
| recording lands in the wrong folder | older OBS without `SetRecordDirectory` and unreadable profile key | set the folder in OBS, or use Simple/Advanced output with a file path |
| Zoom window maximises but is not in front | Windows foreground lock | the maximised window is still recorded; click it once if needed |
| recording keeps running after Ctrl+C | `--keep-recording-on-interrupt`, or the WebSocket died | stop it in OBS |

## Manual acceptance checklist

Run these once on the target machine; they cannot be automated here.

1. `--dry-run` reports `OBS check failed` while OBS is closed, and the OBS
   version + `obs recording: False` while OBS is running with the socket on.
2. Schedule a test meeting ~2 minutes ahead. Countdown ticks down and hits the
   start time exactly.
3. Zoom opens, the meeting window is maximised on screen.
4. OBS switches to recording within ~1 s of the maximise.
5. The recording appears in `--output-dir` (or the documented fallback folder).
6. Close the meeting window → recording stops, the saved path is logged, and the
   file plays.
7. Start a recording manually in OBS, run the tool → it exits 1 without
   touching the existing recording.
8. Kill OBS mid-recording → a single-shot `record` exits 6 and says the recording may still exist; the runner
   relaunches OBS, resumes into `… (part 2)`, and both files play.
9. Ctrl+C during recording stops it; with `--keep-recording-on-interrupt` it does
   not.

## Limitations

- Windows only; no macOS/Linux support.
- **A browser page is captured from its display, not its window.** Chromium renders **black** through every OBS
  window-capture method (measured 2026-12-29, Edge + OBS 33.0.3: luma 0 at methods 0/1/2/3, while Zoom's own
  windows render at 1/2), so a Demio or Google Meet session points a `monitor_capture` at the display holding the
  `--app` window, which the session maximises. Audio comes from OBS's **desktop** device (unmuted for the session;
  `Mic/Aux` stays muted): Chromium's OBS application capture measured digital silence on the same build (2026-12-29,
  -91 dB against -13.5 dB on the same minute of the desktop device), so other sounds the machine makes during a
  browser session are in the mix too. Joining is by a located label from `rules.json` (`Join now`, `Ask to join`,
  `Join Room`, …) with a verification read; a page with no join control raises `needs_attention` instead of being
  recorded silently. One real Demio webinar has been recorded this way (2026-12-29, 6:52, `verify` PASS); join
  clicks on a page that shows one, and the Meet adapter, are still unmeasured — `main.py probe --url <link>`
  reports what it would click before you trust a scheduled entry.
- Chat transcription (`rules.json → chat`) is Zoom's toolbar OCR only; a browser page's chat is not captured.
- A registration wall on a browser page is filled (name/email, each verified) and submitted only when every field
  took its value; labels are `rules.json` → `"registration"`. Google's sign-in wall is not automated — it needs a
  password, so the dedicated profile is signed in once and the session raises `needs_attention` if Meet still asks.
- A Zoom **registration** page (`/webinar/register/…`, `/meeting/register/…`) is refused up front instead of
  waiting out the join timeout: the client cannot join it. Paste the join link Zoom sends after registering.
- **OBS is configured for you**: the scene, the Zoom-window capture (DXGI — Windows Graphics Capture renders
  Zoom's CEF windows black) and per-process audio. OBS's global `Desktop Audio`/`Mic/Aux` devices are muted on
  every run, because the desktop device already contains Zoom and would record every voice twice (echo).
- Your microphone is recorded only when the event asks for it (`--mic`, or **Also record my microphone** in the UI).
  Remote audio is always captured; OBS's global `Mic/Aux` stays muted, so a voice is never in the mix twice.
- Waiting rooms are not admitted automatically — nothing on the client side can. Recording starts on the waiting
  room window and keeps going; if you are admitted, the capture re-points to the meeting window automatically. If
  the host never admits you, the recording stops once `--waiting-room-timeout` (30 min by default) is exceeded, and
  the waiting-room window is left open — closing it raises Zoom's "End meeting or leave meeting?" dialog, and a
  blind click there can end the host's meeting. The next scheduled run dismisses it with the *Leave & join* rule.
- Zoom's "Enter your email and name" prompt is answered from: the event's own **Zoom email** → the **Zoom email**
  in the Settings card (stored as `settings.email` in `schedule.json`) → an address Zoom spells out in its own
  config (`zoom_account.discover()`) → nothing. There is **no address in the source**; with nothing configured the
  prompt is left alone and the run reports `needs_attention`. Zoom keeps the signed-in address in encrypted
  config, so it cannot be read reliably — set it once in the UI.
- A meeting passcode is taken from the link (`?pwd=…`), from a `Passcode:` line in a pasted invite, or from
  `--passcode` — all three end up in the `zoommtg://` URL, so the client is never asked to type one. If none is
  known and the meeting requires one, Zoom's prompt is left alone and the run reports `needs_attention`.
- The "Join new meeting? … Leave & join" dialog is dismissed automatically so a scheduled meeting can start. It
  leaves whatever meeting that Zoom client is already in; pass `--no-steal-meeting` (or remove the rule from
  `rules.json`) to refuse instead.
- Window class names are version-dependent. `main.py inspect` dumps every Zoom window, its OCR words and the
  click it would make; `rules.json` is data, so a relabelled button is a config change, not a code change.
- The recording container is forced to **mkv** before every start. Measured: force-killing OBS during an
  `hybrid_mp4` recording leaves a **0-byte** file (the footer is written on shutdown), while mkv keeps everything
  written so far; `postprocess` remuxes it to mp4 afterwards.
- The file is named `<date>_<time>_<topic>.mp4`. The topic comes from the meeting window; when that window is only
  "Zoom Workplace" (waiting room) the **prejoin window's** topic is used — that is what carries "Day 1 of Wealth
  Workshop" — and only when neither has one does the meeting id become the name (`zoom-89538600487`).
- If OBS dies (or its socket drops) mid-meeting, the recorder relaunches OBS, keeps the finished part and resumes
  into a `…-part-2` file — up to two resumes per meeting. A part shorter than OBS's first flushed frame is
  discarded rather than left as a 0-byte file.
- `.ics` import keeps `FREQ`, `INTERVAL`, `BYDAY`, `UNTIL`, `COUNT` and `TZID`. A rule it cannot express
  (`BYMONTHDAY`, `WKST`, …) imports as a single occurrence and is logged; edit the entry afterwards, or add it with
  `--rrule`.
- Chat capture is OCR: the panel is opened, followed and transcribed from screen text. A message that leaves the
  pane between two polls is missing from the sidecar, and an unrecognised layout is left alone (warning) rather
  than clicked.
- The GUI is a localhost control panel with a per-launch token, not a multi-user service; do not bind it to a
  public interface.
