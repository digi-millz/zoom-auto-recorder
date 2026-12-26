# Live acceptance

The seven checks that need a real meeting (or a locked desktop), numbered like `TODO.md`'s "Blocked on a live
session", with the exact commands and the output that proves each one. Everything else is covered by
`python -m unittest discover -s tests -t .`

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

## 2. P4 — the meeting window closes while `Zoom.exe` stays resident

Ending that same meeting proves this half too, provided the client is still alive afterwards
(`tasklist /FI "IMAGENAME eq Zoom.exe"` lists it). The log must stop on the **window**, not the process:

```
no Zoom meeting window; stopping in 5s unless it returns
Zoom meeting window closed
```

`Zoom process exited` instead means you proved the other branch — that one has been covered since 2026-11-15.
Expect the usual remux/rename, the entry `done`, and a file that passes `verify`. This is the half the 2026-11-15
spike could not reach: a `WM_CLOSE` to the CEF window did not actually close it, so the recorder correctly kept
running.

## 3. P4 — OBS killed mid-meeting

Same recording, but halfway through:

```powershell
taskkill /F /IM obs64.exe
```

Expect in the runner log: `OBS stopped recording on its own … resuming as part 2`, then OBS relaunched and recording
again into a second file. After the meeting: two files, both play, the second named `… (part 2)`.

## 4. P6 — two unattended cycles

Schedule two meetings an hour apart — `schedule.json` holds no entries as of 2026-12-25, so this check starts by
adding them — and do not touch the machine. Expect both entries `done`, two verified files, two lines in
`logs/runs.jsonl`, and `python main.py runs` showing both.

## 5. P6 — runner killed mid-recording

During a recording:

```powershell
Stop-Process -Id (Get-Content $env:ZAR\schedule.json.lock) -Force
```

Restart the runner. Expect: `marked 1 interrupted entry/entries as failed`, the entry `failed`, and the untracked OBS
recording surfaced (`--stop-orphan-recording` stops it). The mkv must play.

## 6. P6 — locked session

Lock Windows (`Win+L`) before a scheduled start, leave it locked past the start time. Expect: exit 9, one clear log
line (`the Windows session is locked`), no file, and the entry still `pending`. Unlock; the entry records within
`--max-late` (600 s) if you unlock in time.

## 7. Chat panel + transcript

Join a meeting without opening the chat by hand. Expect in the log:
`clicking 'Chat' … to open the chat panel`, then `chat click verified`; the panel open and staying at the newest
message; and a message in `<recordings folder>\<stamp>_chat.txt`. A second meeting whose chat is already open must
produce **no** open click. If the log says `chat: no chat panel …` or `does not show its composer`, run
`main.py inspect --url …` in that meeting and put the real labels into `rules.json` → `"chat"`.

## Record the result

Paste the seven outputs into `TODO.md`, tick the items, and delete this file if it has served its purpose.
