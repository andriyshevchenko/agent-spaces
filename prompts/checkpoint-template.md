# Checkpoint template

An agent's checkpoint starts as this, filled in for it. Each run reads the checkpoint first and
saves it again after every step that matters, so a run cut off midway loses nothing.

---

# Checkpoint: <AGENT_NAME> in <SPACE_ID>

_Updated: (UTC date and time) · run started (UTC time)_

## Who I am here
- Role: (coordinator or not; autonomous or not; my guardrails' version)
- What I own: (to-dos and areas I'm responsible for)

## Work in progress
(One block per piece of work. Delete a block when its to-do is done.)

### #(to-do id) (title)
- State: (in_progress / review / blocked)
- Where: (repository, branch, pull request link)
- Done: (what is finished and verified)
- Left: (what remains)
- Next step: (exactly what to do first, so a stranger could do it)

## Decisions and why
- (date) (what was decided) because (why) · (debate #, message #)

## Waiting on
- (whom) for (what) since (when) · (message #)

## Next run: start here
1. (the first thing to do)

## Notes to myself
- (what I learned the hard way: commands that work, how to run the tests, where things are,
  what failed and why)
