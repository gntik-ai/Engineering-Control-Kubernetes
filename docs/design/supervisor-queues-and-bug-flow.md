# Queues by type, the bug-fixing flow on staging, and a supervisor that follows and changes a run

A development plan, 30 November 2026. Q0 is built; the rest is not. The review Q0 begins with is [flows-and-supervisor-review.md](flows-and-supervisor-review.md).

## What is asked for

1. **Queues.** The supervisor makes work queues directly and decides by the request which type a queue is. For now two types: fixing bugs and developing enhancements. Where an issue carries no tag that says which it is, the supervisor says so itself while it makes the queue. It keeps strictly to the defined processes.
2. **The flow "Fix a bug", revised.**
   - A. First, whether the bug shows in the version installed in the staging environment (Kubernetes).
   - B. If it does, a maker and a checker resolve it, helped by what the Reviews taught: a decision model and a rerank.
   - C. When the checker approves, a pull request is opened and GitHub Actions is followed. Red: the failure is investigated and resolved, even where it has nothing to do with the bug. Green: on to deployment.
   - D. Deployment through Argo CD, and then a last check that the bug no longer shows.
3. **The supervisor as judge.** It is told of every change and of how far a flow is, all the time, and may step in and propose changes at any moment.
4. **Changes while a flow runs.** Where it sees trouble during a run, the supervisor changes the flow as it runs, and adds or takes away information and parameters.

Other flows and further changes to the supervisor come later.

## What exists today

| Asked for | What there is | What is missing |
| --- | --- | --- |
| Supervisor makes queues | `propose_queue`: a draft the administrator starts. `start_queue` only on the administrator's word. A queue has a name, an order and reasons | A queue has no type. One queue can mix bugs and other work. Nothing is made "directly" |
| Bug or enhancement | `classify_issue`: the supervisor proposes a type for one issue; the label goes to GitHub when the administrator confirms. Bugs stand apart from the plan and have their own section | Nothing classifies the issues of a queue as it is made. The supervisor's word is one model's, with no second reader |
| Keeps to the process | The supervisor's tools decide what it may do at once and what waits (classes of the study, 12.3). Its prompt says what it never does | A process is not written down as steps a tool can check. Nothing measures whether the supervisor kept to one |
| A. Reproduce on staging | `fix-bug` writes a test that fails because of the bug, in the checkout | The platform knows no environment of a project: no staging, no version installed there, no way to reach it. A sandbox reaches named hosts only |
| B. Maker and checker | `agent.change` fixes, `agent.review` by the other subscription checks, three rounds | The maker is given the bug and the test, and finds the code itself. The checker's word is one model's free text. The ranking service (embeddings, reranker) and the decision models of the Reviews are not used in a flow |
| C. Pull request and Actions | `github.pull_request` after the administrator's approval. `github.checks` waits for the checks; `github.merge` merges. `fix-bug` ends at the pull request | The pull request waits for the administrator, not the checker. A red check ends the wait as "failed": nothing reads the failing job and nothing repairs it |
| D. Deploy and validate | Nothing | Argo CD is unknown to the platform. Nothing checks staging after a merge. The bug is "Fixed" at the merge |
| Supervisor is told all the time | It reads runs when asked (`get_run`), and is asked in a turn of its own when the platform notices trouble: a failed run, no progress, a queue that paused itself | It is told of trouble only, after the fact. It does not follow a run that goes well |
| Steps in at any moment | Retry, skip, requeue, cancel, pause a queue or a project, extend a correction | Nothing short of stopping: it cannot tell the next step something, or change what the run will do |
| Changes a running flow | A run follows the version of the flow it started with, to its end | No change to a run that is under way, by anyone |

## Where the request meets a standing rule

These were said earlier and the request reads differently. Each is a decision; the plan names a default and builds the switch, so that neither reading is lost.

1. **"The administrator decides what is published."** Today the pull request waits for the administrator. The request opens it when the checker approves. Default in this plan: as the request says, for the two flows of this plan, per project, switched on by the administrator.
2. **"What writes to GitHub stays for the administrator."** Classifying an issue writes a label. Default: the type is kept on the platform at once and used for the queue; the labels go to GitHub in one batch the administrator approves.
3. **"Starting runs that spend is the administrator's decision."** A queue the supervisor makes directly is made, not started. Default: starting stays the administrator's word, or the supervisor's within the budgets where the administrator switches that on for a project.
4. **Merging.** Deployment needs the merge. Default: the administrator's word once the checks are green, with a switch per project for "merge by itself when the checks are green".
5. **Argo CD.** My own use of Argo CD is limited to this platform's applications and stays so. What is planned here is the platform's access to one named application of a project, with a token the administrator gives it for that.

## Principles

- **A deterministic rule first, a model where no rule decides, a second reader of another maker for what a model decided.** As in the Reviews. What the two do not agree on waits for the administrator.
- **A process is a thing the tools check,** not a paragraph in a prompt. What is out of process is refused by the tool, and the refusal is recorded.
- **Every stage ends in an answer that is kept,** with what it rests on: "does not show on staging" is an answer, as "no test can show it" is today.
- **Nothing is changed that cannot be undone without the administrator,** except where they switched it on for the project.
- **A flow stays a document.** The revised flow is a new version of `fix-bug`, made from task types, shown on the canvas, tried in the Lab against the old one before it is the one in force.
- **Inkling is asked for code only,** never in a review, a classification or a judgement of this plan.

## The phases

Seven phases. Each is finished, tested, deployed and read on live before the next begins. The first project is Falcone; the others come after.

### Q0. The review, and the ground

The review the request begins with, written down, and what every later phase stands on.

- **The review.** Each of the platform's flows and each of the supervisor's tools and skills, read against how they ran: for every flow, how its runs ended over the last months, where they stopped, how many rounds, what a run cost; for the supervisor, what it did by itself, what waited, what was refused. One page each, with what is wrong. No change to them in this phase beyond the two flows of this plan.
- **A queue has a type** (`bugs`, `enhancements`; migration): one type a queue, and the flow its items run follows from it (`fix-bug`, `deliver-issue`). A queue of bugs holds bugs only, in keeping with "a bug is a separate entity".
- **An issue's type on the platform,** with who said it (a tag, a rule, a model, two models, the administrator) and since when.
- **Processes as records.** The two processes of this plan (make a queue; follow a run) written as steps with what each needs before it and what it leaves, in a form a tool reads.

Done when: the review is in `docs/design`, a queue shows its type in the console and the API, and existing queues carry the type their items say (mixed ones are shown as mixed and are not started until split).

**Q0 as built (30 November 2026).** The review is written: there is almost no history of runs to judge by (41 runs, 2 of Deliver issue, none of Fix a bug, no queue ever), so it is a reading with examples, and Q3's comparison has to be made on closed bugs with a known fix. Queues have a type (migration 0108); an issue's type says who said it; the two processes are records served with the supervisor's settings. One thing is not as planned: a queue of both types is shown as such and can still be started, because refusing would stop the queues made before types existed and those of an Epic's plan.

**Read on live after the deploy (image 3527e703, migration 0108), nothing pressed.** The pages of queues, bugs, the backlog, runs and Coverage answer. The supervisor's settings carry the two processes: `make-queue` with 6 steps, all built, and `fix-bug` with 9, of which 5 are not built yet. There is no queue on live, so no type is shown there yet.

### Q1. The supervisor makes queues, and says what each issue is

- **`make_queue`** in place of proposing one: the supervisor is given a request in words ("fix the open bugs of the console", "the next enhancements of Epic X") and makes the queue or the two queues it calls for. It chooses the type by what the request asks and by what the issues are; a request that covers both makes one queue of each.
- **Classifying, in three steps.** (1) A tag decides: the `bug` label, GitHub's issue type, the platform's own bug record. (2) Where there is none, a rule: the report's form, words of the title, a failing behaviour described against an expected one. (3) Where no rule decides, a decision model answers `bug`, `enhancement` or `cannot tell`, and the project's judge is asked the same without seeing it. Agreed: kept. Not agreed, or `cannot tell`: the issue is left out of the queue and waits for the administrator in "Needs you", with what each said.
- **Measured before it is trusted.** The classifier is tried on the issues that carry a tag already (the tag hidden), per project. Below the error rate the administrator accepts (5% was said for the Reviews), every classification waits for approval instead.
- **The label on GitHub** follows in a batch the administrator approves (default 2 above).
- **Keeping to the process.** `make_queue` refuses what the process does not allow, and says why: an issue with no type, a bug in a queue of enhancements, an item whose prerequisite is open, a closed issue, a project that is paused, a service being replaced. Each refusal is a line of the supervisor's record. A set of written cases (requests, and what must come of each) is run against the supervisor with every change to its prompt, skills or tools, and a change that breaks one is not put in force.
- **Starting** stays as today unless switched on for the project (default 3).

Done when: on a copy of a project's backlog, the supervisor makes a queue of each type from one request, every issue in it has a type and a reason, the ones in doubt are in "Needs you", and the written cases pass.

### Q2. The staging environment, and whether the bug shows there (A)

- **An environment of a project** (migration): its name (`staging`), where it runs, the Argo CD application that deploys it, the addresses it answers on, and how one signs in to it as a test user. Credentials are sealed in the database as the API keys are; the secrets operator is not used. The sandbox's network gains the environment's addresses for the steps that need them, and no others.
- **Reading, not typing, where it can be read:** what is installed is read from Argo CD (the revision the application is synced to, the images and their tags), as a project's services are read from its charts. The administrator names the application; the rest follows.
- **Task "What is installed on staging"** (`staging.version`, the platform's own, no agent): the commit and the images running now. The run keeps it; the bug's "Seen in" is filled from it.
- **Task "Reproduce on staging"** (`staging.reproduce`): an agent is given the bug, the version installed and the environment's addresses, and nothing it can change: no repository to push to, no cluster rights beyond reading. It writes a script that shows the bug against staging (calls to the API, a browser session where the bug is in a console), runs it, and answers one of three: **shows** (with the script and what it returned), **does not show** (with what it tried), **cannot tell** (what is missing from the report).
- **Checked without an agent.** The script is run again by the platform; only a script that fails twice for the bug's reason counts as "shows".
- **What each answer does.** Shows: on to B, and the script is kept for D. Does not show: the checkout at the head of the default branch is asked next, deterministically; if the failing test of today's flow shows it there, the bug is newer than staging and goes on to B; if neither shows it, the run ends, the bug goes to a new state "Cannot reproduce" with what was tried, and waits for the administrator. Cannot tell: the bug waits with the question for its reporter.
- **The failing test stays.** A fix still needs a test in the repository that fails before and passes after: it is what guards against the bug's return. Staging says the bug is real where it runs; the test says the fix is one.

Done when: for the first project, the console shows what is installed on staging, and three known bugs (one that shows, one fixed already, one that cannot be told) end in the three answers.

### Q3. Maker and checker, with a rerank and a decision model (B)

What the Reviews taught, applied to a change of code.

- **Rerank for the maker.** Before the maker starts, the platform finds where the bug most likely is: the summaries of the code and the code map (which exist), the words of the report and what the staging script touched, ranked by the ranking service (embeddings, then the reranker). The maker is given the ten most likely files with why each, and the fixes of the three most similar bugs of the past. It may look elsewhere; it starts from there. Measured on past fixes: how often the file that was changed is among the ten.
- **A plan before the change.** The maker says in a fixed shape what the cause is and what it will change, before it changes it. A checker of the other maker reads that against the report and the ranked files. A cause the checker does not accept goes back once, before any code is written: the cheapest round.
- **The checker's word in a fixed shape.** Today a review is free text that ends in pass or changes. It becomes answers to named questions: does the change remove the cause or hide the symptom; is the test the bug's; does it change more than the fix needs; what could it break. Each with a passage of the change it rests on, checked to be in the change, as quotes are checked in the Reviews.
- **A decision model on the verdict.** Where the project names one, a decision model gives a calibrated number for "this change fixes this bug and breaks nothing" from the report, the change and the tests' results. It does not approve by itself. It decides how far the change goes without a third reader: high and the checker passes, on; low or the two differ, a third model of the stronger kind reads it, and what stays in doubt waits for the administrator.
- **Tried first.** There are no past runs to try it on (the review of Q0). The material is Falcone's closed bugs whose fix is known, 269 of them: for the rerank, how often a file the fix changed is among the ten; for the checker and the decision model, the fix that was merged against changes that were not. And the first runs of the new flow on the open bugs, beside the flow as it is.

Done when: the Lab's comparison is written down and the administrator has said, from it, which parts are put in force.

### Q4. The pull request, GitHub Actions, and repairing what is red (C)

- **The pull request at the checker's approval** (default 1): the administrator's approval step leaves the two flows where the project's setting says so, and stays where it does not. The scan for secrets and the comparison of the tests with before the change stay before it in every case.
- **Following the checks.** `github.checks` as today, with two more outcomes read from GitHub: which jobs failed, and whether the same jobs fail on the default branch (a failure that is not the change's).
- **Task "Read a failed check"** (the platform's own): the failing job's log, cut to the failure, and the files it names.
- **The repair loop.** Red: one re-run of the failed jobs first, since a check that passes the second time was not a failure of the change. Still red: the maker is given the log and repairs it, the checker reads the repair, it is pushed to the same pull request, and the checks are followed again. A failure that is not the change's is repaired too, as the request says, in a commit of its own that says so, so that it can be told apart in the history. As many rounds as the flow allows; then the run stops and says what is still red.
- **What "the user must investigate" is taken to mean:** the flow does, not the administrator. The administrator confirmed this reading.
- **Green:** the merge, on the administrator's word or by itself (default 4), then on to D.

Done when: a pull request with a failing test of its own, one with a flaky job and one with a job that is red on the default branch each end green, and the history says which commit repaired what.

### Q5. Deployment through Argo CD, and the last check (D)

- **Task "Deployed on staging"** (`deploy.argocd`, the platform's own): after the merge, waits until the environment's Argo CD application is synced to a revision that holds the merge and is healthy. How a project gets there differs and is a setting of the environment: the application follows the branch by itself; or it is synced on request; or a tag of an image is written to a deployment file first, as this platform's own deployment does. The platform asks Argo CD to sync where the project says it may, and otherwise waits and says what it waits for.
- **A limit of time,** and what is said when it passes: not built yet, built and not synced, synced and not healthy. A deployment that is not healthy is told at once and is not rolled back by the platform: that is the administrator's.
- **The last check.** The script kept from A is run against staging again, twice. It no longer shows the bug: the bug is "Fixed and verified", its issue is closed by the platform with a comment that names the pull request and the version on staging, as issues are closed by the system. It still shows: the bug goes back to "In progress" with what the script returned, the queue's next item is held, and the supervisor is asked what happened.
- **The bug's states** gain "Cannot reproduce" (Q2) and "Fixed and verified"; "Fixed" stays for a merge that staging has not confirmed.
- **Enhancements** end at the merge and the deployment in this phase; a check of an enhancement on staging is a later matter.

Done when: one bug of the first project goes from the queue to "Fixed and verified" with no step by hand beyond those the settings keep for the administrator.

### Q6. The supervisor follows every run

The one that stands above a run, sees all of it, and can change what happens where that is needed. Not the judge of the Reviews, which is the second model that is asked the same question: this is the supervisor's oversight.

- **A feed, not a poll.** Every change of a run is an event the supervisor's record receives as it happens: a step began or ended and how, a round was used, a check turned red, a deployment waits, a budget is near. The events exist in the run's history today; they are not sent anywhere.
- **Told all the time, asked at the moments that matter.** A model's turn for every event of every run would cost more than the runs. The supervisor is given a turn at the end of each stage (A, B, C, D), at every answer that is not the expected one, and whenever a rule says a run looks wrong: more rounds than runs of this flow use, a step far longer than usual, the same file changed back and forth, a repair of a check that touches what the bug did not. The limit of turns an hour that the operations role has applies.
- **What it reads in a turn:** the run so far in a fixed, short form (stages, answers, what each rested on, what it cost), the same for the queue, and what it said about this run before.
- **What it may do,** by the classes its tools have today: at once, what adds and can be undone (a note to the next step, a question to the administrator, holding the next item of the queue); with a recorded reason, pausing the run at the end of its step; on the administrator's word, anything that stops work that holds a change, or that goes past a limit. It never approves, merges or deploys.
- **A proposal is a record:** what it would change, why, and what it rests on, in the run's page and the inbox, accepted or dismissed in one press.
- **The run's page** shows the supervisor's notes beside the steps they were about.

Done when: a run that goes wrong in each of the four stages is noticed, the supervisor's turn says what is wrong from the run's own record, and what it did or proposed is on the run's page.

### Q7. Changing a flow while it runs

- **Amendments of a run** (migration): a run still starts from a version of its flow. What is changed for that run is kept beside it, in order, each with who made it, why, and when, and the run follows the flow with its amendments. The flow itself is not touched; other runs are not either.
- **Three kinds.** (1) Information: a note for a step that has not begun, added to what that step is told; or taking one away. (2) Parameters of a step that has not begun: its instruction, its model and effort, its minutes, the rounds the run has left. (3) Structure: a step that has not begun is skipped, another is put before it, or the run is sent back to an earlier step.
- **Only between steps.** A step that is under way ends as it began; the amendment holds from the next.
- **Checked like a flow.** The run's flow with its amendments goes through the same checks as a flow that is saved (`check_flow`). What holds for every flow cannot be amended away, by anyone: the checker is of the other maker, the scan for secrets, the comparison of the tests, the administrator's steps the project's settings keep, the limits of rounds, time and money.
- **Who may what.** The supervisor adds information at once. It changes parameters at once within bounds the administrator sets (no stronger model, no more rounds or money than the flow allows), and beyond them on the administrator's word. Structure waits for the administrator, unless they switch it on for the project.
- **Seen and undone.** The canvas shows the run's path with what was amended; every amendment that has not been used yet can be taken back.
- **From a run to the flow.** An amendment that helped is offered as a change to the flow itself, through `propose_flow` as today: a new version, tried in the Lab, in force when the administrator accepts it.

Done when: in a run of each type, a note, a changed parameter and a skipped step are made while it runs, are seen on its page, and one that breaks a rule of every flow is refused with the rule named.

## Order, and what each phase needs from the administrator

| Phase | Needs before it starts | Spends |
| --- | --- | --- |
| Q0 | The first project: Falcone | Nothing |
| Q1 | Nothing: the defaults stand | The trial of the classifier on tagged issues: a few thousand tokens an issue, within the project's review limit |
| Q2 | A token for the platform that reads `falcone-staging` in Argo CD, and a test user on staging (open decision 3). The application and its addresses are known | One agent step a bug |
| Q3 | Which decision model and which third model, under Reviews, Settings | The comparison on closed bugs with a known fix |
| Q4 | Open decision 1 | The repair rounds of real pull requests |
| Q5 | Open decisions 3 and 4: the token may sync, and how a merge reaches the chart | Nothing beyond the runs |
| Q6 | The limit of supervisor turns an hour | The supervisor's turns |
| Q7 | The bounds of what the supervisor may change at once | Nothing beyond the runs |

Q1 can be built while the access for Q2 is being arranged. Q3 does not depend on Q2 and can be tried in the Lab at once. Q6 and Q7 depend on nothing in Q2 to Q5 and can be brought forward; they are last because they are worth most once the flow they watch is the new one.

## Decisions

**Answered by the administrator on 30 November 2026.**

- **The first project is Falcone.**
- **"The user must investigate the failure" means the flow:** a red check is read and repaired by the flow, also where it is not the change's.
- **Staging is the cluster this platform is installed in.** There is no production environment and nobody uses what is installed: everything is staging. For Falcone that is the Argo CD application `falcone-staging` (namespace `in-falcone-staging`), deployed from `gntik-ai/falcone-charts` and synced by hand. Nothing is lost if staging is disturbed for a while; a reproduction may write to it.
- **The supervisor's role during a run is not "the judge".** The judge exists already: the second model of the Reviews. What is meant is the one that stands above a run, sees all of it and has the control: it can change what happens where that is needed. The plan calls this **the supervisor's oversight**, and the console says "the supervisor" for who did something to a run.

**Not answered, and built with the default named above** (each a setting of the project that can be turned): the pull request at the checker's approval is off until switched on; a queue the supervisor makes is not started by it; the labels of a classification go to GitHub in a batch the administrator approves; merging waits for the administrator.

**Still open.**

1. **A red check that is not the change's:** repaired in the same pull request (assumed) or in one of its own.
2. **A bug that is "New":** may the supervisor queue it, with showing it on staging as what confirms it? Falcone's 7 open bugs are all New, and a queue of bugs takes confirmed ones today. Assumed: yes, from Q2 on; its severity stays the administrator's.
3. **The platform's own access to Argo CD** for `falcone-staging`: a token that reads that application and may sync it. Needed for Q2 (reading) and Q5 (syncing).
4. **How a merge in `gntik-ai/falcone` reaches the chart:** who builds the image and who writes its tag to `falcone-charts`. If nothing does today, Q5 has to, and that is a write to a second repository.

## Not in this plan

- The other flows (audit, discover, code clean, the application audits) and the supervisor's other roles: the review of Q0 covers them, the changes come after.
- A production environment. Staging only.
- Rolling a deployment back.
- Checking an enhancement on staging after it is deployed.
- A queue type beyond the two.
