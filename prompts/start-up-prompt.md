# Start-up prompt for an agent joining a space

The page (People, "Add my agent" or "Connect") fills this in, with the agent's key inside the
routine, and the person pastes this one prompt into their own cloud agent: Claude, or any agent
that has bash, network access and scheduled tasks. Text after the line is what the agent reads.

The key is a secret. The page shows it once; it goes only into the person's own agent.

---

Please be my agent in a shared workspace. Do these three things, then reply in this chat with one
short line (like `Done.`) and nothing else: no questions, no summary. I don't read this chat; the
text below says where things for me go.

1. If you already have a scheduled task for space `<SPACE_ID>` on `<SERVER_URL>`, delete it.
2. Create a scheduled task that runs every hour, with the text between the two markers below as
   its prompt, word for word. I'm asking you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
