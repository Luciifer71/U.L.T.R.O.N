# Notes in Obsidian

[Obsidian](https://obsidian.md) is a free note app. Its *vault* is an ordinary folder of Markdown text files, so Ultron
can use your notes even when Obsidian is closed.

## Set up

1. In Obsidian, create or open a vault and note its folder.
2. Add the folder to `.env`, without quotes, then restart Ultron:

   ```
   ULTRON_VAULT=C:\path\to\your\vault
   ```

Without this setting nothing changes. Ultron never creates the vault folder itself.

## What you can say

| Say | What happens |
| --- | --- |
| "Note that the deadline is Friday" | Adds `- 14:05 the deadline is Friday` to today's note |
| "Take a note: call Mum" / "Make a note to buy milk" / "Add to my notes ..." | The same |
| "What do my notes say about the project?" | Finds matching notes and answers from them |
| "Search my notes for tax" / "Do I have any notes about Sam?" | The same |

Today's note is the one Obsidian's Daily Notes plugin uses, including its folder. If you set a custom date format there,
Ultron writes to its own `Ultron YYYY-MM-DD.md` instead. If Ultron creates the day's note, Obsidian does not add your
daily template to it.

## Safety and privacy

- Ultron only adds lines. It never edits, moves or deletes what you wrote.
- Text in a note is never treated as a command: the model answers these questions without any tools, and the note text is
  not kept in the conversation. That also means a follow-up question must name its topic again.
- Searching and answering run on your computer. **The spoken reply does not:** like every Ultron reply, it goes to
  Microsoft's online Edge voice. Don't ask Ultron to read out notes that must stay private, such as passwords.
- The reply is also saved in Ultron's local chat log, like any other reply.

## Limits

Search matches words, not meanings, and checks up to 5,000 `.md` files of up to 1 MB each. At most five short excerpts
go to the model, which keeps the answer quick.
