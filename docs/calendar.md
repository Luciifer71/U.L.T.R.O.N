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
| "What's on my schedule tomorrow?" | Reads your main calendar and the ULTRON one |
| "What are my reminders?" | Reads the reminders Ultron added |
| "Cancel that" | Removes what you added in the last 5 minutes |
| "Cancel my dentist appointment" | Removes it, or asks which one |

## How days and times are decided

Fixed rules work them out, never the AI model, and Ultron reads the result back.

- Today, "at 5" is the next time the clock shows 5. On another day, 7 to 11 means the
  morning and 12 to 6 the afternoon. Say AM or PM to be certain.
- "Friday" is the coming Friday. "Next Friday" can mean two days, so Ultron asks.
- If the day or time is missing, impossible or not understood, Ultron asks and adds
  nothing. You can answer with just the day or time within 2 minutes.
- If Google and the computer use different time zones, repeating entries are refused.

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
- Not available: inviting people, moving an event by voice, monthly repeats, snooze,
  timers and pop-ups on the computer.
