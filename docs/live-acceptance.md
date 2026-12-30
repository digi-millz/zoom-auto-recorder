# Live acceptance

The checks that need a real meeting (or a locked desktop), with the exact commands and the output that proves
each one. Everything else is covered by `python -m unittest discover -s tests -t .`

Preconditions: OBS Studio running with the WebSocket server enabled (port 4455), the Zoom desktop client signed in,
and a meeting you can host or join (passcode/disclaimer allowed — the point is that the dialogs appear).

Work in a scratch folder so nothing here touches your real schedule:

```powershell
$env:ZAR = "$env:TEMP\zar-accept"
New-Item -ItemType Directory -Force $env:ZAR | Out-Null
.venv\Scripts\python.exe main.py add --schedule $env:ZAR\schedule.json `
  --url "<your zoom link>" --start "<YYYY-MM-DD HH:MM>" --note "acceptance" --mic:$false
.venv\Scripts\python.exe main.py run --schedule $env:ZAR\schedule.json --output-dir $env:ZAR\rec
```

## 1. P4 — five minutes, window only, Zoom audio only

Join the meeting when the runner does. Talk for five minutes, share your screen once, end the meeting.

```powershell
.venv\Scripts\python.exe main.py verify $env:ZAR\rec --expected-minutes 5
```

Expect `verdict : PASS` (one video stream, audio present, duration within 10 %).

Then look and listen: only the Zoom window, no desktop or notifications; voices only, no system sounds, no echo.

## 2. P4 — OBS killed mid-meeting

Same recording, but halfway through:

```powershell
taskkill /F /IM obs64.exe
```

Expect in the runner log: `OBS stopped recording on its own … resuming as part 2`, then OBS relaunched and recording
again into a second file. After the meeting: two files, both play, the second named `… (part 2)`.

## 3. P6 — two unattended cycles

Schedule two meetings an hour apart; do not touch the machine. Expect both entries `done`, two verified files, two
lines in `logs/runs.jsonl`, and `python main.py runs` showing both.

## 4. P6 — runner killed mid-recording

During a recording:

```powershell
Stop-Process -Id (Get-Content $env:ZAR\schedule.json.lock) -Force
```

Restart the runner. Expect: `marked 1 interrupted entry/entries as failed`, the entry `failed`, and the untracked OBS
recording surfaced (`--stop-orphan-recording` stops it). The mkv must play.

## 5. P6 — locked session

Lock Windows (`Win+L`) before a scheduled start, leave it locked past the start time. Expect: exit 9, one clear log
line ("the Windows session is locked"), no file, and the entry still `pending`. Unlock; the entry records within
`--max-late` (600 s) if you unlock in time.

## 6. Chat panel + transcript

Join a meeting without opening the chat by hand. Expect in the log:
`clicking 'Chat' … to open the chat panel`, then `chat click verified`; the panel open and staying at the newest
message; and a message in `<recordings folder>\<stamp>_chat.txt`. A second meeting whose chat is already open must
produce **no** open click. If the log says `chat: no chat panel …` or `does not show its composer`, run
`main.py inspect --url …` in that meeting and put the real labels into `rules.json` → `"chat"`.

## 7. Browser platform — one Demio or one Google Meet session (partly run 2026-12-29)

What is proven: a real Demio webinar recorded end to end on 2026-12-29 (412.999 s, audio + picture, `verify` PASS,
luma 255 at middle and tail) once the picture came from the display — that page showed no join control, so the
located join click and every registration wall are still unmeasured. Run this before trusting a scheduled browser
entry:

```powershell
.venv\Scripts\python.exe main.py probe --url "<demio unique join link or meet link>" --auto-accept --observe 20
```

Expect: Edge/Chrome opens in its own `--app` window under `%LOCALAPPDATA%\zoom-recorder\browser\<platform>`, the
recorded picture is the page (the capture is a `monitor_capture` of the display holding that maximised window —
window capture renders Chromium black at every method, `docs/spikes.md` 2026-12-29), the
log shows the located click (`Join Room` / `Join now` / `Turn off microphone`) with `click verified`, and the
command closes that browser on exit. For a **registration wall** (a page asking for name/email before the join),
run the same probe with `--name "First Last" --email you@example.com` and expect a located click on each field,
`registration: <field> field confirmed` for every one, then `Register` — never a submit with an unconfirmed field.
Then record five minutes with `record --url … --platform <id>` and check
`main.py verify` for one video stream, audio present, and a picture that is the webinar — not a green room, not
black. If the log says `without a join/mute control`, the page showed no label from
`rules.json` → `"scope": "browser"`: run `main.py inspect --url … --platform <id>` and add the real label there.

## Record the result

Paste the outputs into `TODO.md`, tick the items, and delete this file if it has served its purpose.
