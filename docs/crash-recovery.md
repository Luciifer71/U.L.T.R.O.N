# Crash recovery

The start window stays open, minimised, and watches the four parts of Ultron: voice,
brain, listener and camera service. It uses about 30 MB of memory and almost no CPU.

| What happens | What it does |
| --- | --- |
| A part crashes or is ended in Task Manager | Restarts it after 2 seconds, then 10, then 30 |
| A part sends no sign of life for 90 seconds | Ends it and starts it again |
| The message bus (NATS) or model server (Ollama) on this PC stops | Starts it again |
| The same part fails a fourth time within 10 minutes | Leaves it off and says so |
| You press Ctrl+C in a part's window, or close it | It stays closed |

A restarted part opens minimised, so it does not interrupt your typing. Ultron says
which part came back.

## Good to know

- **Nothing is repeated.** If the brain stopped during a request, Ultron tells you which
  one. It may be partly done, so check before asking again.
- Saved facts, events, reminders and timers survive. The current conversation and
  waiting commands are lost when the brain restarts. Gesture mode is off after the
  camera service restarts.
- Loading takes time: a part gets 10 minutes before it counts as frozen, and the
  90 seconds start again after the PC wakes from sleep.
- **To stop Ultron**, close the four windows; the start window then ends by itself. Close
  NATS and Ollama last, or they are started again.
- Closing the start window only turns recovery off. Run `start-ultron.cmd` again to turn
  it back on; running parts are kept.
- If you start a closed part again yourself, it is watched again within 30 seconds.

## Logs

In `runtime/logs`: `guard.log` lists every restart, `<part>.log` has each part's output and
errors, and `<part>-crash.log` has crashes inside native libraries such as speech or
camera. Windows sometimes writes harmless entries there too. A part's window closes when
it ends, so look here for the reason.
