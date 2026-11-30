# The flows and the supervisor, as they are and as they ran

The review that phase Q0 of [supervisor-queues-and-bug-flow.md](supervisor-queues-and-bug-flow.md) begins with. Read on live on 30 November 2026, without changing anything there, and from the code at that day.

## The short of it

1. **There is almost no history to judge by.** The platform has 41 runs on record, from 12 to 28 November, and most are trials and checks. The two flows this plan is about ran twice (Deliver issue) and never (Fix a bug). No queue has ever run. What follows is therefore a reading of what the flows and the supervisor are, with the few runs as examples, not a measurement.
2. **So the plan's comparisons need their own material.** Phase Q3 was to compare the new maker and checker with the old "on past runs". There are none. It has to be built on bugs that are closed with a known fix (Falcone has 269) and on the first runs of the new flow.
3. **Falcone has nothing a bug queue would take today.** Its 7 open bugs are all "New": none is confirmed and 6 have no severity. A queue of bugs is made from confirmed bugs. Either they are triaged first, or showing a bug on staging is what confirms it (proposed for Q2).
4. **The supervisor has been idle since 14 November.** 12 turns and 11 actions in two days, none since. It has never proposed a queue or said what type an issue is on live.
5. **Staging is known to Argo CD, not to the platform.** Falcone's staging is the application `falcone-staging`: deployed from another repository than the code, synced by hand, last on 20 November.

## What ran

| Flow | Runs | Ended well | What the others ended on |
| --- | --- | --- | --- |
| Deliver issue | 2 | 1 (pull request #350 of falcone-workflow, 11 minutes) | 1 after 46 minutes: the implementer's answer was cut at its longest length, and the run ended there |
| Fix a bug | 0 | | |
| Audit code | 6 | 3 (findings, or nothing confirmed) | 2 could not check the repository out (the sandboxes' way out did not answer); 1 was asked about a module that does not exist |
| Discover enhancements | 1 | 1 (2 proposals) | |
| Code clean | 1 | 1 (1 finding) | |
| Trying a project's commands | 4 | 3 | 1: the installation failed |
| In the Lab | 22 | 10 | Trials of Inkling and of the tasks: 5 of 5 runs of the small Inkling arrangement failed, as written up in the Inkling plan |
| The supervisor's turns | 12 | 11 | 1 |
| A question to a subscription | 7 | 7 | |

All work ran on falcone-workflow. Falcone itself has one run: its commands were tried, and all 10 test commands passed in 12 minutes.

## The flows

**The library holds 27 flows.** 7 are the platform's work flows (Deliver issue, Fix a bug, Audit code, Discover enhancements, Code clean, UI audit, UX audit). 13 are the review flows the Reviews and the supervisor's questions follow. 4 came over from the original system and have never run here (change-request, plan-ui-migration, decompose-backlog, recover-deployment). 2 are Inkling's trial arrangements, and 1 the supervisor designed (dependency-check, accepted on 13 November, never run).

### Deliver issue and Fix a bug

| Finding | What it means for this plan |
| --- | --- |
| Both end at the pull request. The tasks that wait for GitHub's checks and that merge exist and are in neither flow | Q4 puts them in, with the repair of what is red between them |
| The pull request waits for the administrator in both | Q4 makes that a setting of the project |
| A run whose agent gives no answer ends. The one Deliver issue run that failed spent 46 minutes and was not tried again with a longer answer or by the other subscription | A step that ends for a reason of the asking, not of the work, should be tried once more before the run ends. Small, and worth doing in Q3 |
| A checkout that fails because the network did not answer ends the run | The same: once more, before the run ends |
| The checker is one model and answers in free text that ends in pass or changes | Q3 |
| The maker finds the code itself, from the item's text | Q3: ranked files and similar past fixes |
| Fix a bug shows the bug by a test in the checkout only | Q2 adds staging before it; the test stays |
| Three rounds at most, and a round is any way back to an earlier step | Kept. Q4's repairs of a red check are rounds too, and three may be few: to be seen in the first runs |
| Nothing after the pull request is known to the run: not the merge, not a deployment | Q5 |

### The others

Left as they are in this plan; noted for the later one.

- **Audit code** stops a run on a scope that does not exist. The supervisor asked for that scope: it should read the repository's map before it names one.
- **Audit and Discover** produce items that then wait for routing; on falcone-workflow 344 items are open, most never looked at. Producing more is not what is short.
- **The four flows from the original** are unused and name tasks of that system. Removing them is one press each; whether they are wanted is the administrator's.
- **UI audit and UX audit** have never run.

## The supervisor

**As it is set on live:** version 4 of its definition, from 13 November. It works through either subscription, with their strongest models at high effort. 45 tools: 22 only read, 13 act at once, 10 wait for the administrator's confirmation (among them: starting a queue or an item, classifying an issue, proposing a flow, reporting a bug). Looking at trouble by itself is switched on, six times an hour at most.

**What it did:** routed 5 items when asked in chat; tried one failed run again; closed 4 incidents; designed one flow. All on 13 and 14 November.

| Finding | What it means for this plan |
| --- | --- |
| It proposes a queue and cannot make one for a type. A queue had no type at all | Q0 gives queues a type; Q1 lets the supervisor make them |
| It can say what type one issue is, when asked, and its word is one model's and waits for confirmation | Q1: a tag first, then a model and the judge, measured against issues that have a tag |
| What it must not do is said in its prompt. What a process is, is said nowhere a tool could read | Q0 writes the two processes as records; Q1 has the tools refuse by them |
| It is asked about trouble with runs. Trouble with reviews (a run held for tokens, a connection that failed) becomes an incident that "needs the administrator" and it is not asked. 2 such incidents wait on live now | Outside this plan; noted |
| It follows no run that goes well, and has nothing between leaving a run alone and stopping it | Q6 and Q7 |
| There is no set of cases its changes are tried against. Its prompt, skills and tools can be changed and saved, and nothing says whether it still does what it did | Q1: written cases, run with every change |
| It has not been used for more than two weeks | The plan's first use of it is Q1 on Falcone; what it does there is the first real record of it |

## Falcone, where the plan starts

- **Backlog:** 549 open items. **Bugs:** 7 open, all New, 1 of high severity and 6 with none; 269 closed (268 fixed).
- **Tests:** 10 commands, all passing on 14 November.
- **Staging:** the Argo CD application `falcone-staging`, in the namespace `in-falcone-staging` of this cluster. Synced and healthy, at revision `a7f1d7b1` of `gntik-ai/falcone-charts` (path `charts/in-falcone`, branch `main`). 186 resources, 20 images. Sync is by hand: nothing follows the branch by itself. Last synced on 20 November. It answers on `baas.musematic.ai` and its `api`, `iam` and `realtime` names.
- **What that means for deployment (Q5):** a fix merged in `gntik-ai/falcone` is not on staging by the merge. Its image has to be built, the chart in `falcone-charts` has to name it, and the application has to be synced. Three steps in two repositories and one press in Argo CD; the platform does none of them today.

## What Q0 built beside this review

- **A queue has a type**, `bugs` or `enhancements`. Made for a type, it takes nothing of the other and nothing whose type nobody has said, and says why. Made for none, as queues were until now, it holds what it is given and says what that is: bugs, enhancements, both, or issues of no type. The console shows it beside the queue's state. The queue "Bugs by severity" is made for bugs.
- **An issue's type says who said it:** the administrator, two models, GitHub's own type, a label, or the title. One rule, the same that finds a project's bugs.
- **The two processes are records** (`make-queue`, `fix-bug`): steps in order, who takes each, what each needs and leaves, and which are not built yet. Served with the supervisor's settings. No tool refuses by them yet: that is Q1.

**Not as planned:** a queue of both types is shown as such and can still be started. Refusing to start it would stop queues made before types existed, and the queues of an Epic's plan, which this plan does not touch. Queues the supervisor makes in Q1 always have a type.
