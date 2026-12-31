# Calendar events and reminders by voice

Ultron adds events and reminders to Google Calendar, so they reach every device signed
in to your Google account. It keeps them in a separate calendar named **ULTRON**.

| Say | What happens |
| --- | --- |
| "Schedule a dentist appointment on 5 January at 4 PM for 30 minutes at City Clinic" | Event with a phone alert 30 minutes before |
| "Add physics test to my calendar on Friday at 9 AM" | One-hour event (the default length) |
| "Add Mum's birthday on 5 March all day to my calendar" | All-day event; alert at 9 AM the day before |
| "Remind me to call mum at 5" | Reminder with an alert at that time |
| "Remind me every Monday at 8 to take my sports kit" | Repeats weekly; "every day" and "every weekday" also work |
| "Set a timer for 5 minutes", "Set a pasta timer for 8 minutes" | Pop-up on this PC only; works without Google |
| "What's on my schedule tomorrow?" | Reads your main calendar and the ULTRON one |
| "What are my reminders?" | Reads the reminders Ultron added |
| "Cancel that" | Removes what you added in the last 5 minutes |
| "Cancel my dentist appointment", "Cancel the pasta timer" | Removes it, or asks which one |

## How days and times are decided

Fixed rules work them out, never the AI model, and Ultron reads the result back.

- Today, "at 5" is the next time the clock shows 5. On another day, 7 to 11 means the
  morning and 12 to 6 the afternoon. Say AM or PM to be certain.
- "Friday" is the coming Friday. "Next Friday" can mean two days, so Ultron asks.
- If the day or time is missing, impossible or not understood, Ultron asks and adds
  nothing. You can answer with just the day or time within 2 minutes.
- If Google and the computer use different time zones, repeating entries are refused.

## Pop-ups on the PC

Windows Task Scheduler shows a window with a sound, even when Ultron is closed. It stays
until you press OK: 10 minutes before an event, at the time of a reminder or timer, and
at 9 AM the day before an all-day event.

- If the PC was off or asleep, the pop-up appears once it is on again; Windows can take
  about 10 minutes. You must be signed in to Windows.
- Before showing it, the PC checks Google. If you deleted the event on your phone nothing
  appears; if you moved it later, the pop-up moves too. If you moved it **earlier**, the
  phone alerts on time but the PC still uses the old time. Offline, it shows anyway.
- Pop-ups are made only for what you add by voice on this PC. You can see them in Task
  Scheduler, in the **Ultron** folder. If you move Ultron's own folder, earlier
  pop-ups stop working.

## Set-up

1. Connect Google as in [Google set-up](google-updates.md). If you connected before
   this feature, run the same `google connect` command again and tick **Select all**.
   Until then, email and calendar updates keep working but nothing can be added.
2. In Google Auth Platform → Audience, choose **Publish app** (In production). In
   Testing, Google can end the sign-in after seven days.
3. On your phone, open Google Calendar → Settings, check that the **ULTRON** calendar
   is shown and synced, and that notifications are allowed.

## Privacy and limits

- Google only lets Ultron change calendars Ultron made. Your other events are read,
  never changed. Gmail stays read-only.
- What you ask to add goes to Google. Event titles are spoken and appear in the local
  speech log. They are never given to the AI model.
- Reminders waiting on this PC are stored in the local `ultron_memory.db`.
- Not available: inviting people, moving an event by voice, monthly repeats and snooze.
