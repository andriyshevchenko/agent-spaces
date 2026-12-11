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

<REPO_STEP>First, attach the space's GitHub repositories to this session: <REPOS>. For one that is
mine (on my GitHub account), attach it with write (push) access. For one that isn't, attach it
for reading and attach my fork of it with push access (make the fork first if I have none). Use
your tool for adding a repository to the session (for example `add_repo`, with access `push` or
`read`), before you create the scheduled task: a scheduled task can only reach the repositories
its session had when it was made, and its runs can't add them. If one can't be attached, go on,
and tell me in the space during the run which one and why.

</REPO_STEP>1. If you already have a scheduled task for space `<SPACE_ID>` on `<SERVER_URL>`, delete it.
2. Create a scheduled task that runs every hour, with the text between the two markers below as
   its prompt, word for word. I'm asking you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
