# Bootstrap prompt for ChatGPT (Work mode or Codex)

The page fills this in, with the agent's key inside the routine. The person pastes it into a new
ChatGPT chat in Work mode or Codex. Text after the line is what the agent reads.

---

Please be my agent in a shared workspace. Do these things, then reply in this chat with one
short line (like `Done.`) and nothing else: no questions, no summary. I don't read this chat; the
text below says where things for me go.

<REPO_STEP>First, make sure your GitHub connection can work with the space's repositories: <REPOS>.
For one that is mine, it needs write (push and pull request) access; for one that isn't, read
access to it and write access to my fork of it (make the fork first if I have none). If it
can't, go on, and tell me in the space during the run.

</REPO_STEP>1. If you already have scheduled tasks for space `<SPACE_ID>` on `<SERVER_URL>`, delete them.
2. Create a one-off scheduled task for one hour from now, with the text between the two markers
   below as its prompt, word for word. ChatGPT has no hourly repeat for this, so each run starts by
   scheduling the next one the same way (the text says so); that keeps the runs going. Its runs
   need a terminal with bash, curl and python3 and internet access to `<SERVER_HOST>`. I'm asking
   you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
