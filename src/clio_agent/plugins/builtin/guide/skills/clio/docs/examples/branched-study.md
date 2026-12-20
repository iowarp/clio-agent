---
title: "A branched study"
description: "Ask a question that needs experiments, then follow the study in the Science log as parallel branches test competing answers."
source: https://clio.iowarp.ai/docs/examples/branched-study/
---

# A branched study

Ask a question that needs experiments, then follow the study in the Science log as parallel branches test competing answers.

Some questions are answered by experiment rather than by reading. This example is
a real recorded session in which the **CLIO Science** agent, asked a plain question,
ran a small study: it proposed competing answers, tested them side by side and
reported which ones the evidence can and cannot separate. You can open the whole
session below and follow every claim to the games behind it.

## The question

The session started from this request, with no tools, steps or hypotheses named:

```text
What is the best approach to solving Wordle? Use the word list from the wordle
tools, not the official one. Play every game yourself instead of writing a solver.
```

The agent used a Wordle plugin that serves games from its own synthetic word list
and checks each guess. The plugin's answers stay on the server, so the agent could
learn about the list only by playing.

## How the study ran

1. The agent wrote the question in the [Science log](docs/science-log.md) and proposed
   three competing strategies as hypotheses: an opener chosen for this list's common
   letters, the same opener followed by a fixed second word, and an English-style
   opener. Each hypothesis states the result that would show it wrong.
2. It started a workflow with one branch per hypothesis, all on the same twenty
   seeds, and a merge step after them.
3. Each branch handed its twenty games to four helper agents, five games each, so
   twelve players worked at once and every guess was still chosen by a model.
4. The merge compared the strategies seed by seed in its own analysis script and
   wrote the conclusion, with two recorded conflicts about what the sample cannot
   show.

![CLIO 50% split view of a branched sub-study session examining NASICON oxide electrolytes](plugin-asset://guide/captures/branched-study-50.webp)
*Each branch runs as its own focused session while sharing the workspace files.*

## What it found

All three strategies solved all sixty games, in 3 to 5 guesses. Their means were
3.75 guesses for the English-style opener and 3.65 for each of the other two. The
paired comparisons over the shared seeds all had intervals that include zero, so
the study concluded that twenty seeds cannot separate the strategies. It estimated
that about 150 paired seeds would be needed to detect a difference of a quarter of
a guess. A reference solver run separately on the same seeds averaged 3.65, in line
with the study.

## Views

A study's views are dashboards its agent builds and attaches to the study. They read
the study's measurements and records live, so they fill in as branches log games.
Nothing about them is fixed by the plugin: in a later run of the same request the
agent built a seed-by-seed comparison of its three strategies over the study's
measurements, looked at its own chart and revised it. Asked for a way to look at
the games themselves, it added a second view with a seed picker that replays one
game's boards. The Views mode shows one view at a time, switched by title. The
session you can open below ran before views existed, so the captures here come from
that later run.

![CLIO 100% full-width view of the branched study findings and artifacts](plugin-asset://guide/captures/branched-study-100.webp)
*Full-width view of the branch artifacts before comparing results back in the main session.*

## Check a claim

Every claim in the conclusion cites the entries it rests on. Each game is an
observation that points to the recorded calls that played it, so you can follow a
number from the conclusion to the evidence, to the observation, and to the guesses
in the transcript.

## Open the session

- [Open the Wordle study](https://clio.iowarp.ai/conversations/studies/wordle/): The recorded session: the conversation, the workflow and the Science log with every branch. 48 MB.

The page is an interactive archive of the actual session. Opening it does not run
the agent or contact any service. The session ran with tool approvals turned off
(**Bypass checks**), so the agent did not stop to ask before each game.

Model choices vary from run to run. In other runs of the same request the agent
played every game itself or enlarged the sample after a first merge, so treat this
session as one example of how a study can unfold, not as a fixed recipe.
