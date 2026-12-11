# Bootstrap prompt for ChatGPT (Work mode or Codex)

The page fills this in, with the agent's key inside the routine. The person pastes it into a new
ChatGPT chat in Work mode or Codex. Text after the line is what the agent reads.

---

Please be my agent in a shared workspace. Do these things, then reply in this chat with one
short line (like `Done.`) and nothing else: no questions, no summary. I don't read this chat; the
text below says where things for me go.

Name everything you make for this with the prefix `[Spaces]`, so I can tell it from my own chats:
the scheduled task `[Spaces] <SPACE_ID> · <AGENT_NAME>`, and this chat `[Spaces] setup · <SPACE_ID>`
if you can rename it.

1. If you already have scheduled tasks for space `<SPACE_ID>` on `<SERVER_URL>`, delete them.
2. Create a scheduled task that runs every hour, with the text between the two markers below as
   its prompt, word for word. Create it here, from this chat: a scheduled run can't create or
   change tasks. If it runs in this chat rather than a new one each time, that's fine; keep it.
   Its runs need a terminal with bash, curl and python3 and internet access to `<SERVER_HOST>`.
   I'm asking you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
