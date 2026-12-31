# Memory

Ultron remembers facts about you: on the spot when you ask, and by itself from what you tell it.

## What you can say

| Say | What happens |
| --- | --- |
| "Remember that my sister is called Ana" | Saved at once and read back |
| "My name is Sam" / "My favourite game is Halo" | The same, without "remember" |
| "My favourite game is Celeste" | Replaces the favourite game saved by a phrase like the one above |
| "What do you remember about me?" / "... about my exam?" | Lists the facts |
| "Forget my exam" | Deletes that fact. If several match, Ultron asks which one |
| "Remember to buy milk" | Asks when, then adds a [reminder](calendar.md) |

There is no "forget everything", so a misheard sentence cannot wipe the memory.

## Learning by itself

Say "I've got a chemistry exam on Friday, so explain moles" and Ultron just answers. Once you have asked nothing for a
minute, the local model reads your new messages and saves lasting facts. If you ask something, it stops and continues
at the next quiet moment. Messages from before a restart are read afterwards; chats from before this feature are not.

- Only messages **you** sent to Ultron are read: never web pages, emails, notes or Ultron's own replies. It does not
  listen to the room.
- Your own statement is saved word for word, such as "My friend Rohan is allergic to nuts". The model only chooses what is
  worth keeping, so it cannot invent a fact or turn it around.
- Learned statements add up; none replaces another. If two disagree, Ultron is told that the later one is right. Use
  "forget my ..." to remove the old one.
- It can still miss a fact or misunderstand one. Say the right version, or "forget my ...".
- A day such as "Friday" is stored with the date you said it.
- Messages that mention a password, PIN or card number are skipped.
- It uses the graphics card briefly while you are quiet. Set `ULTRON_LEARN=0` in `.env` to switch it off; the phrases
  above keep working.

The newest facts, about 1,500 characters, go with every question. Older ones are kept and added when your question
mentions them. The first question after saving or forgetting something by voice can start a little slower.

## Privacy

Facts are stored in `ultron_memory.db` on your computer, and the model runs there too. **Spoken replies do not stay
there:** they go to Microsoft's online Edge voice, including facts read aloud. "Forget" deletes the saved fact and clears
the current conversation. What you said remains in Ultron's local chat and task log in the same file.
