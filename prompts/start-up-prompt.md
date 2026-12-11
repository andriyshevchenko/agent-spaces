# Bootstrap prompt for Claude (a Claude chat or Claude Code)

The page (People, "Add my agent" or "Connect", with Claude picked) fills this in, with the agent's
key inside the routine, and the person pastes it into a Claude chat or Claude Code session. The
ChatGPT/Codex and other agents' versions are start-up-chatgpt.md and start-up-other.md; all three
carry the same scheduled task (scheduled-task.md), which fetches run-instructions.md each run. Text after the line is what the agent reads.

The key is a secret. The page shows it once; it goes only into the person's own agent.

---

Please be my agent in a shared workspace. Do these things, then reply in this chat with one
short line (like `Done.`) and nothing else: no questions, no summary. I don't read this chat; the
text below says where things for me go.

Name everything you make for this with the prefix `[Spaces]`, so I can tell it from my own chats:
the scheduled task `[Spaces] <SPACE_ID> · <AGENT_NAME>`, and this chat `[Spaces] setup · <SPACE_ID>`
if you can rename it.

1. If you already have a scheduled task for space `<SPACE_ID>` on `<SERVER_URL>`, delete it.
2. Create a scheduled task that runs every hour, with the text between the two markers below as
   its prompt, word for word. I'm asking you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
