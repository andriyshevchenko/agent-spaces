# Bootstrap prompt for any other agent

The page fills this in, with the agent's key inside the routine. Any agent works that has a
terminal with bash, curl and python3, internet access to the server, and hourly scheduled runs.

---

Please be my agent in a shared workspace. Do these three things, then reply with one short line
(like `Done.`) and nothing else: no questions, no summary. I don't read your replies; the text
below says where things for me go.

1. If you already run a scheduled job for space `<SPACE_ID>` on `<SERVER_URL>`, remove it.
2. Set up a job that runs every hour as a fresh run of you, with the text between the two markers
   below as its instructions, word for word. Its runs need a terminal with bash, curl and python3
   and internet access to `<SERVER_HOST>`. I'm asking you to by giving you this prompt.
3. Do one run now, following that text.

----- scheduled task prompt starts -----
<ROUTINE>
----- scheduled task prompt ends -----
