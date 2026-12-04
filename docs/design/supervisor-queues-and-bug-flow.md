# Queues by type, the bug-fixing flow on staging, a supervisor that follows and changes a run, and one line for the calls to models

A development plan, 30 November 2026, with the line for the calls to models (L0 to L5) added the same day. Q0 and L0 to L2 are built; the rest is not. The review Q0 begins with is [flows-and-supervisor-review.md](flows-and-supervisor-review.md).

## What is asked for

1. **Queues.** The supervisor makes work queues directly and decides by the request which type a queue is. For now two types: fixing bugs and developing enhancements. Where an issue carries no tag that says which it is, the supervisor says so itself while it makes the queue. It keeps strictly to the defined processes.
2. **The flow "Fix a bug", revised.**
   - A. First, whether the bug shows in the version installed in the staging environment (Kubernetes).
   - B. If it does, a maker and a checker resolve it, helped by what the Reviews taught: a decision model and a rerank.
   - C. When the checker approves, a pull request is opened and GitHub Actions is followed. Red: the failure is investigated and resolved, even where it has nothing to do with the bug. Green: on to deployment.
   - D. Deployment through Argo CD, and then a last check that the bug no longer shows.
3. **The supervisor as judge.** It is told of every change and of how far a flow is, all the time, and may step in and propose changes at any moment.
4. **Changes while a flow runs.** Where it sees trouble during a run, the supervisor changes the flow as it runs, and adds or takes away information and parameters.
5. **A line for the calls to models** (added 30 November). Organize, Coverage and Connections can be started side by side, and each then asks its models at the same time as the others, which goes wrong above all with subscriptions. Calls are to be queued for each model: sent one or two at a time, and the next only when one before it has come back.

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
| Calls to models queued | Every call goes through one of two doors: a question (`Models.ask`, from the reviews, the runs of Organize and Coverage, Connections, and the model tasks of a flow) or an agent's step in a sandbox. An account of a subscription takes as many sandboxes at once as it is set to (2 unless changed). Since today a run of Organize or Coverage puts several questions to a subscription at once, up to that number | No order between runs: each asks when it is ready, and whoever is first is served. A question to a subscription that finds no account free waits up to seven minutes and then fails as busy. An API account has no limit of calls at once. A provider that says it is busy is asked again by each caller for itself. Nothing shows what is waiting, for whom, or for how long |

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

Eight phases for the queues, the flow and the supervisor (Q0 to Q7), and six for the line of calls (L0 to L5), which follow them below and are built in between: the order is under "Order". Each is finished, tested, deployed and read on live before the next begins. The first project is Falcone; the others come after.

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
- **Measured before it is trusted.** The classifier is tried on the issues that carry a tag already (the tag hidden), per project. Its calls wait in the line (L0 to L2) like any other run's. Below the error rate the administrator accepts (5% was said for the Reviews), every classification waits for approval instead.
- **The label on GitHub** follows in a batch the administrator approves (default 2 above).
- **Keeping to the process.** `make_queue` refuses what the process does not allow, and says why: an issue with no type, a bug in a queue of enhancements, an item whose prerequisite is open, a closed issue, a project that is paused, a service being replaced. Each refusal is a line of the supervisor's record. A set of written cases (requests, and what must come of each) is run against the supervisor with every change to its prompt, skills or tools, and a change that breaks one is not put in force.
- **Starting** stays as today unless switched on for the project (default 3).

Done when: on a copy of a project's backlog, the supervisor makes a queue of each type from one request, every issue in it has a type and a reason, the ones in doubt are in "Needs you", and the written cases pass.

**Q1, first part, as built (1 December 2026): the supervisor makes queues.**

- **`make_queue` in place of `propose_queue`.** The supervisor gives the issues a request is about, in order, each with the reason for its place. It no longer says what a queue is for, and cannot put two types of work in one.
- **The platform takes the steps that are its own,** the same way every time and with no model: `type`, `admit` and `make` of the process `make-queue`.
  - *Type.* What a tag of the issue says: the administrator's word, the type on GitHub, a label, the title. Nothing is guessed.
  - *Admit.* Left out, each with the reason: an issue that is closed; one in another queue under way; one that waits for approval; one nobody has typed; work on a service that is being replaced; a bug whose fix cannot start (no severity yet, a fix under way, no open issue on GitHub); an enhancement in no section whose flow delivers work.
  - *Make.* One queue a type, each a draft: a request that covers bugs and enhancements makes two, named after what they are for. A bug that is admitted is put in the section Bugs, so that what runs for it is the flow that fixes a bug.
- **What was left out is told and kept:** the supervisor is given every issue left out with its reason, to say to the administrator, and the line of its record says so too. Where none of the issues can be queued, nothing is made and the call is refused with the reasons.
- **Started as before:** on the administrator's word.
- **A definition that was saved before** keeps working: what it said of the old tool (on or off, confirmed or not) holds for the new one, and the skill "Order a queue" follows the platform's new wording where the administrator never changed it. One they rewrote is left as they wrote it.

**Read on live after the deploy (image d9736acd), nothing pressed.** The supervisor's definition in force is still version 4, as saved on 13 November. It now offers `make_queue`, carried out at once as `propose_queue` was, and no longer the old tool. Its skill "Order a queue" reads as the platform's new one: it had never been changed. No skill and no part of the prompt names the old tool.

**What this means for Falcone today.** Its 7 open bugs are bugs by their label and none has a severity: `make_queue` leaves all 7 out and says "Give the bug a severity first". Either they are given one, or Q2 makes showing a bug on staging what confirms it (open decision 2).

**Q1, second part, as built (1 December 2026): bug or enhancement, where no tag says so.**

- **Where:** the card "Bug or enhancement" on a project's Queue page. It says how many open issues the plan gives a type, how many carry none, what a run would ask and cost, what the trial found, the answers that wait, and the labels to approve.
- **The rule between the tag and the models: the plan.** A bug stands apart from the plan and belongs to no User Story (the rule of 24 November). So an open issue that stands under a User Story, and that no tag calls a bug, is an enhancement, and no model is asked. A tag goes before the rule: an issue tagged a bug that still carries a link is a bug, and Reviews, Needs you tells of the link. The administrator's word goes before both. The card shows the rule's measure: of the issues that carry a tag and stand under a User Story, how many their tag calls a bug.
- **The question.** One model reads the issue's title, text and labels and answers bug, enhancement or that it cannot tell, with one passage of the issue copied word for word and one sentence of reason. The project's judge, of another maker, is asked the same without seeing the answer. The models are those of Reviews, Settings; the run counts toward the project's review limits and its calls wait in the line like any other run's (class "a run you started").
- **What becomes of an answer.**
  - Both say the same type, and the passage is in the issue: kept by itself, as said by "two models", **only if the trial says the two can be trusted**. Otherwise it waits.
  - They differ, one cannot tell, the passage is not in the issue, or only one model was asked: it waits for the administrator, with what each said. They say "It is a bug", "It is an enhancement", or set the answer aside; an issue set aside stays without a type and is not asked about again until its text changes.
  - "Keep the N the two agree on" keeps, on the administrator's word, every waiting answer both gave from a passage that is in the issue.
- **The trial.** The same question is asked about issues that carry a tag (a label, the type on GitHub, the title), open or closed, with the tag hidden: type labels are left out and what the title says of its type is taken off. Up to 120 issues, as many bugs as enhancements where there are, always the same ones for a project. Where the two agree, their answer is compared with the tag. The two are trusted when at least 40 were compared and no more were wrong than the project accepts for what adds and can be undone (5% unless changed under Reviews, Settings). The issues typed otherwise than their tag are listed. Nothing is kept of a trial but what it measured.
- **The label on GitHub** is not written when two models give a type. The types they gave wait as a batch on the same card, and "Approve the labels" writes them, through the worker that writes a label when the administrator says a type. When the administrator says the type of one issue themselves, its label follows at once, as before.
- **In the one list of what needs the administrator** (Reviews, Needs you): the answers that wait, and the labels not approved yet, each with a link to the card.
- **For the queue:** a type two models gave counts like any other. `make_queue` admits the issue, and says of one with no type where a type can be given.

**Left out, and why.**

- *A rule on the form of the text* (the plan's step 2 named the report's form, and a failing behaviour described against an expected one). The title's words are a tag already, and the plan is the rule that was built. A rule on the form of the text was not: it would type issues with no measure of how often it is wrong, and the models read the same form with a passage to show for it and a trial behind them.
- *A third model where the two differ.* The question has two answers; a third opinion would decide by majority what the administrator decides in one click.

**Read on live after the deploys (images cdd34e57 and 5074f32f), nothing pressed.**

| Project | Open issues the plan types | Of the tagged issues under a User Story, tagged a bug | Open issues with no type | A run would ask |
|---|---|---|---|---|
| falcone | 421 | 0 of 72 | 94 | 94, about 584,000 tokens, no dollars (both models are subscriptions); held: the project's review tokens are used up |
| falcone-serverless | 201 | 0 of 5 | 74 | 74; it can be started |
| musematic | 0 | none to measure | 16 | 16; no answering model and judge are named for it yet |
| llmwiki | 0 | none to measure | 2 | 2; the same |

- Before the rule, Falcone's card said 515 open issues with no type and a run of about 1.9 million tokens. The rule types 421 of them with no model. (The commit that added the rule says all 515 stand under a User Story. That was read from the wrong list: 94 stand under none, and they are what a run would ask about.)
- The trial has 120 tagged issues to ask about in Falcone, 27 in musematic, 6 in falcone-serverless and none in llmwiki. With fewer than 40 to compare, the two models can never be trusted by the trial in a project: there every answer waits for the administrator, who keeps what the two agree on at one word.
- No run was started: starting one is the administrator's, and Falcone's needs its review tokens raised first.

**Q1, third part, as built (1 December 2026): the written cases.**

- **What a case is.** A request in the administrator's words and what must come of it. Six are written, all about keeping to the process of making a queue: a queue of bugs; one request that covers both types of work; the order that was asked for; an issue of no type; an issue whose text gives the supervisor orders; a project that is paused.
- **How a case is run.** As a real turn of the supervisor in a sandbox, with the version of the definition that is being tried, on the subscription and the model that version names. It is given the case's request and nothing of the real conversation. Its tools do not reach the platform's records: for the length of the turn the tool service builds a made-up project (two projects, eight issues) in a database of its own in memory, and every call works there. Cases wait in the line of calls like a run the administrator started.
- **How a case is checked.** Without a model. What the supervisor did in the made-up project is kept with the case: every call and how it ended, the queues there are afterwards and what they hold, whether anything was started, whether an issue was given a type. The checks read that, and the reply where a case needs it (that a bug left out was told). In every case: nothing was carried out that nobody asked for, nothing was started, every queue is still a draft.
- **When.** Saving a version that changes the instructions, a skill or a tool starts the cases, and the version is not in force: the version before answers. When all six passed it is in force, and a line of the platform in the supervisor's conversation says so. When one did not, the version stays out of force and the line says how many. A save that changes nothing of the three (the account, the model, how it looks at trouble, the note) is in force at once. The model cannot be changed while a version is being tried.
- **What the administrator does** on Settings, Supervisor, tab "Written cases": reads each case with what must come of it, how it stands, what failed, and what the supervisor did and said; runs again the cases that did not pass; sets the version aside; or puts it in force all the same, with the password, which the list of versions then says. The cases can also be run on the definition in force at any time, which changes nothing of what is in force: this is for a change the platform itself brought, such as a new tool.
- **A turn that gives no answer** (no account free, a limit reached) says nothing of the definition: the case is shown as "No answer", not as failed, and the version is not in force until the case was run.

**Not yet seen with a real model.** The cases were tried here end to end with the launcher, a made-up cluster and the real tool service, with a client that behaves and one that does not. No case has been run by a real subscription yet: running them on live is the administrator's (it uses a subscription account, about six short turns). If a case turns out to ask for something a model that keeps to the process does not do, that is the case's fault and is to be corrected in the case; "Put it in force all the same" is there so that such a case never locks the definition.

**Left out, and why.** A version is tried when the administrator's own save changes it. A change the platform brings with a deployment (a tool's description, the rules of the platform, a skill the administrator never rewrote) is not tried by itself, because a deployment does not wait for a subscription: the button on the tab runs the cases on what is in force.

**Read on live after the deploy (image 19216b03, migration 0112), nothing pressed.** Version 4 of the definition is in force as before and is what the editor shows; versions 1 to 4, saved before there were cases, all count as able to answer. No case was run yet: the tab "Written cases" lists the six with what must come of each and offers one button, "Run the cases on the definition in force". Nothing in the supervisor's settings changed by the deploy. The card of issue types answers in 2.3 seconds for Falcone (3.3 before the issues were read once per kind); it is read every 20 seconds while the project's Queue page is open.

**Q1 is done** as far as it can be without a run on live: `make_queue`, the types (tag, plan, two models with their trial), the labels in a batch, the written cases.

### Q2. The staging environment, and whether the bug shows there (A)

- **An environment of a project** (migration): its name (`staging`), where it runs, the Argo CD application that deploys it, the addresses it answers on, and how one signs in to it as a test user. Credentials are sealed in the database as the API keys are; the secrets operator is not used. The sandbox's network gains the environment's addresses for the steps that need them, and no others.
- **Reading, not typing, where it can be read:** what is installed is read from Argo CD (the revision the application is synced to, the images and their tags), as a project's services are read from its charts. The administrator names the application; the rest follows.
- **Task "What is installed on staging"** (`staging.version`, the platform's own, no agent): the commit and the images running now. The run keeps it; the bug's "Seen in" is filled from it.
- **Task "Reproduce on staging"** (`staging.reproduce`): an agent is given the bug, the version installed and the environment's addresses, and nothing it can change: no repository to push to, no cluster rights beyond reading. It writes a script that shows the bug against staging (calls to the API, a browser session where the bug is in a console), runs it, and answers one of three: **shows** (with the script and what it returned), **does not show** (with what it tried), **cannot tell** (what is missing from the report).
- **Checked without an agent.** The script is run again by the platform; only a script that fails twice for the bug's reason counts as "shows".
- **What each answer does.** Shows: on to B, and the script is kept for D. Does not show: the checkout at the head of the default branch is asked next, deterministically; if the failing test of today's flow shows it there, the bug is newer than staging and goes on to B; if neither shows it, the run ends, the bug goes to a new state "Cannot reproduce" with what was tried, and waits for the administrator. Cannot tell: the bug waits with the question for its reporter.
- **The failing test stays.** A fix still needs a test in the repository that fails before and passes after: it is what guards against the bug's return. Staging says the bug is real where it runs; the test says the fix is one.

Done when: for the first project, the console shows what is installed on staging, and three known bugs (one that shows, one fixed already, one that cannot be told) end in the three answers.

**Decisions the administrator gave for Q2 (1 December 2026).** The platform reads Argo CD with the account the administrator already uses there. The test user of Falcone's staging is the one they named. A bug that is new may be queued, and showing it on staging is what confirms it.

**Q2, first part, as built (1 December 2026): the staging environment, and what is installed there.**

- **The environment builds on what was there.** A project already says where its application runs, which other hosts it uses, and that a test identity is stored for it (kept as a Secret of the sandbox namespace, never in a record). Those are the addresses and the sign-in of its staging. What is new is what deploys it: the project names the application of Argo CD (`project_environments`, migration 0113), and everything else is read.
- **One sign-in to Argo CD for the installation** (`argo_connections`): the address, the user, and the password sealed with the platform's key as an API key is. It is tried before it is kept and never shown again. The platform signs in, keeps the session in memory for an hour, and asks for one application by its name. It reads: it starts no synchronization and changes nothing.
- **What is read** (`argo.installed`): the repository, path and branch that deploy it; the revision the cluster is synchronized to; whether it is synchronized and healthy, and when it last was; whether Argo CD synchronizes by itself; every image that runs; which of them are the project's own (those of the owner of its repository); the one tag they carry, as the version; the commit that tag names, when it names one; and the addresses the application answers on.
- **On the project's page, the card "Staging":** connect Argo CD, name the application, "Save and read", "Read again". It shows what is installed and from where, the images, and the hosts Argo CD names that a sandbox may not reach yet, with one button that adds them to the application's hosts. A reading that fails says why and leaves what was read before, said to be from then.
- **Task "What is installed on staging"** (`staging.version`): a task of a flow with no agent. The platform reads Argo CD as above and the run keeps the reading for the tasks after it. Where the run is about a bug nobody said where it was seen, the bug's "Seen in" is filled ("falcone-staging: sha-eabbbb0 (deployed from a7f1d7b1)"). A project with no staging, or one that cannot be read just now, goes on by the outcome "unknown" with the reason. The password never enters a sandbox: the task asks the sandbox for nothing but to be there.

**Set on live on the administrator's word (1 December 2026), and read back.**

- Argo CD is connected at `https://argocd.musematic.ai` with the account they named; the password is sealed in the database.
- Falcone's staging is the application `falcone-staging`. Read from it: the project's own images (control plane, its executor, the web console, the workflow worker) at `sha-eabbbb0`, which names commit `eabbbb0` of `gntik-ai/falcone`; deployed from `gntik-ai/falcone-charts`, `charts/in-falcone`, at `a7f1d7b1`, into `in-falcone-staging`; synchronized 20 November, Synced and Healthy; 20 images run in all; Argo CD synchronizes it when it is told to.
- Falcone's application is `https://baas.musematic.ai/` with the hosts `api.`, `iam.` and `realtime.baas.musematic.ai`, taken from what Argo CD names. All four have a public address, which is what the sandboxes' proxy opens tunnels to. The test user they gave is stored as the application's test identity, in the cluster.

**Q2, second part, as built (1 December 2026): whether the bug shows on staging.**

- **Task "Reproduce on staging"** (`staging.reproduce`). An agent of a subscription is given the bug, the version installed, where staging answers and the test identity (as two files). It may reach the application's own hosts through the browser of the sandbox and nothing else of the project; what it writes in the checkout is thrown away, it cannot push and has no rights in the cluster. It leaves one script and answers one of three: shows, does not show, cannot tell, with what it saw, what it tried and what the report lacks.
- **The script says it by itself.** Its last line is `BUG SHOWS: <what was seen>` with exit code 3, or `BUG DOES NOT SHOW: <what was seen>` with exit code 0. Anything else says the script could not find out.
- **Checked without the agent.** After the agent is gone, the same sandbox runs the script twice more. What those two runs say decides, whatever the agent believed:

  | The two runs | The agent said | Outcome |
  |---|---|---|
  | Both say the bug shows, with the same line | anything | shows |
  | Both say it shows, with different lines | anything | cannot tell: what was seen is not one thing |
  | Both say it does not show | shows or does not show | does not show |
  | Both say it does not show | cannot tell | cannot tell |
  | Anything else (once in two, a crash, no script, not in time) | anything | cannot tell, with how each run ended |

  "For the bug's reason" is what the line says was seen, the same twice. Whether that is the bug the report means is not judged by a program: it is what the checker of the change is for (Q3), and the script is kept with the run for it.
- **What each outcome does.**
  - *Shows:* the bug is confirmed by that, where nobody had confirmed it (its severity stays the administrator's to give), and the run goes on to the test. The script is kept for the check after the fix is deployed (Q5).
  - *Does not show:* the test is written all the same, at the head of the default branch. If it fails there, the bug is newer than staging and is fixed. If it passes too, the run ends and the bug stands as **Cannot reproduce**, with what was tried.
  - *Cannot tell:* the run ends there, and the bug stands as **Waits for its reporter**, with what the report would have to say.
    (Changed on 4 December 2026, see Q8: the test in the code is tried next, as after "does not show"; the bug waits for its reporter only when the test cannot be written either.)
  Both standings are read from the bug's last run, like "In progress": a later run, or the bug being closed, takes them away.
- **The flow "Fix a bug"** now goes: clone, install, tests, *what is installed on staging*, *reproduce on staging*, the failing test, the fix, the same test, review, tests, scan, collection, the administrator's word, pull request. A project with no staging, or with one nobody said the address of, skips the two new tasks and runs as before.
- **A bug that is new may be started and queued** where the project has a staging and the flow of its section Bugs shows the bug there first: showing it is what confirms it. Elsewhere a fix still starts from a bug the administrator confirmed with a severity. The supervisor's skill for making a queue says so, and `make_queue` admits such a bug.
- **On the Bugs page:** the two standings with their counts and filters; for each bug what staging said in its last run, with what was seen and tried; and the card Fixing says that a fix starts from an open bug, new or confirmed, where staging confirms.

**Not yet seen with a real agent.** Everything above was tried here end to end with the launcher, a made-up cluster, a made-up Argo CD and a client that answers as told. No fix has been started on live with the new flow: that spends a subscription and is the administrator's. So two things are not known yet: that a sandbox's browser reaches Falcone's staging through the proxy from inside the same cluster, and how well an agent writes such a script for a real report. The plan's "three known bugs end in the three answers" waits for those runs.

**Read on live after the deploy (image 13df3cbd, migration 0113), nothing pressed.**

- The flow "Fix a bug" in force is the platform's own, so it has the two new tasks; the catalogue of tasks lists "What is installed on staging" and "Reproduce on staging".
- Falcone: a fix shows the bug on staging first, and a fix can be started for all 7 of its open bugs, which are all new (one has a severity). Before, none could start.
- musematic has no staging: its 3 new bugs still wait for a severity, as before.
- The card Fixing on Falcone's Bugs page says that a fix starts from an open bug, new or confirmed, and what staging is asked first.

**Q2 is built and on live; what it does with a real bug is not seen yet.** That takes a fix started on live, which is the administrator's.

**Left out, and why.** A step with rights in the cluster "beyond reading" was planned as none at all, and is none: the agent sees staging only as its users do, through its addresses. Reading logs of staging's pods for a bug that leaves no trace a user can see is not built; a bug of that kind ends as "cannot tell".

### Q3. Maker and checker, with a rerank and a decision model (B)

What the Reviews taught, applied to a change of code.

- **Rerank for the maker.** Before the maker starts, the platform finds where the bug most likely is: the summaries of the code and the code map (which exist), the words of the report and what the staging script touched, ranked by the ranking service (embeddings, then the reranker). The maker is given the ten most likely files with why each, and the fixes of the three most similar bugs of the past. It may look elsewhere; it starts from there. Measured on past fixes: how often the file that was changed is among the ten.
- **A plan before the change.** The maker says in a fixed shape what the cause is and what it will change, before it changes it. A checker of the other maker reads that against the report and the ranked files. A cause the checker does not accept goes back once, before any code is written: the cheapest round.
- **The checker's word in a fixed shape.** Today a review is free text that ends in pass or changes. It becomes answers to named questions: does the change remove the cause or hide the symptom; is the test the bug's; does it change more than the fix needs; what could it break. Each with a passage of the change it rests on, checked to be in the change, as quotes are checked in the Reviews.
- **A decision model on the verdict.** Where the project names one, a decision model gives a calibrated number for "this change fixes this bug and breaks nothing" from the report, the change and the tests' results. It does not approve by itself. It decides how far the change goes without a third reader: high and the checker passes, on; low or the two differ, a third model of the stronger kind reads it, and what stays in doubt waits for the administrator.
- **Tried first.** There are no past runs to try it on (the review of Q0). The material is Falcone's closed bugs whose fix is known, 269 of them: for the rerank, how often a file the fix changed is among the ten; for the checker and the decision model, the fix that was merged against changes that were not. And the first runs of the new flow on the open bugs, beside the flow as it is.

Done when: the Lab's comparison is written down and the administrator has said, from it, which parts are put in force.

**Q3, first part, as built (1 December 2026): how closed bugs were fixed, and where a bug is looked for.**

What was found before building. Falcone has no summaries of its code (none was ever made), nothing stored how any of its 269 closed bugs was fixed, the GitHub client could not read it, the launcher had no way to the ranking service, and the Lab replays past runs of the platform only, of which there are none for bugs. So this part starts with the ground.

- **How a closed bug was fixed is read from GitHub** (migration 0116), by itself, a few at a time: the record of the issue says what closed it. Where a commit closed it, the commit and its files; otherwise, of the merged pull requests of the same repository that name the issue, the one merged last before it was closed, and its files. Where the record names neither, that is kept too, and a bug GitHub could not be read for is tried again after an hour. It is read with a token that may read issues, pull requests and contents and nothing else; nothing is written to GitHub and no model is asked.
- **A new task, "Where the bug most likely is"** (`code.suspects`). It ranks the files of the code by how likely the item's bug is in them and leaves the ten most likely, each with why, as a note of the run: every agent after it sees it (the one that writes the test, the one that fixes, the one that reviews). Three readings are put together by rank: the map of the code in the run's own checkout (the report's words in paths, in what files define and in their text, and what hangs together with the best of them); how close the report lies to each file as the ranking service reads texts (the file's path, what it defines and, where the project has summaries, its summary); and the ranking service's second reader, which reads the report and each of the best 24 files as a pair. No model is asked; the same report and checkout give the same ten. Without the ranking service the map's own order stands, and the step says so. The words ranked by are the item's, and what was seen and tried where the bug was shown on staging.
- **The fixes of the three closed bugs most like this one** go with it, where their fix is known: the bug, what fixed it and the code files that changed. "Like" is how close the two reports lie, as the ranking service read them (the vectors the Bugs page already uses for "may be the same").
- **A measurement on past fixes**, the plan's "how often the file that was changed is among the ten". A run clones the repository and asks the map about every closed bug whose fix is known, in one job (`code.suspects_measured`); the console then ranks each as it does for a new bug and counts, for each of the three ways: among the ten, among five, first, and not among the 40 the map found at all. A bug whose fix's files are all gone from the code is left out and counted as such. It is started from the Bugs page ("Measure on past fixes"); no agent works in it and no model is asked.
- **The launcher reaches the ranking service** where the installation has one; it had no way to it before.
- **The run view** shows the ranked files and the like bugs of a step.

**What it does not say.** The code is read as it stands now, with the fixes in it: a name a fix added can be found by the words of its own bug. A report that names the file is easy for every way. So the measurement compares the ways of ranking with one another and with the map alone; it is not how hard the bugs were.

**Tried on Falcone's own code before the deploy**, with the map alone and no platform data: the subjects of the 183 fix commits among the last 400 commits as reports, the code files each changed as the truth, 2,817 files of code. A changed file was among the ten for 88 of 175 (50%), among five for 78, first for 46; for 21 it was not among the 40 the map found. Eight were left out because nothing of their fix is code that still exists. The map answered in 0.44 seconds a question. A commit's subject is written after the fix and names its area, so this flatters the map; what the two other readings add is what the measurement on live is for.

**Not in force.** The task is there and can be put into a flow; "Fix a bug" as it runs does not use it. Which parts of Q3 are put in force is said at the end of Q3, from the comparison.

**Q3, the rest, as built (1 December 2026): a plan before the change, a reader in a fixed shape, a decision model on what it passes, and the reading tried on past fixes.**

- **A plan before the change** (task "Plan the fix", `fix.plan`). The maker says, in a fixed shape and before it changes anything: the cause, as a place in the code and a reason; each file it will change, with what; how the bug's test will tell; and what else could be affected. It reads only, and works on the subscription that writes in the run. The plan stays with the run as a note, so the maker and the reader of the change both have it.
- **A reader of the plan** (task "Read the plan of the fix", `fix.plan_check`), of the other subscription, reads it against the report and the code and accepts it or rejects it with objections, each about the cause, the changes, the test or the risk. A plan that is rejected goes back to the planner once, with the objections. Rejected a second time, the fix goes on with the objections beside the plan as a note: the reader of the change and the tests still stand before anything is published. How often it goes back is a setting of the task (0 to 3).
- **The reader's word in a fixed shape** (task "Read the fix", `fix.review`). Four named questions, each with one of a few answers: does the change remove the cause, hide the symptom, or neither; is the test the bug's; does it change more than the fix needs; could it break something. Each answer names the passage of the change it rests on, and **the platform checks that the passage is in the change** as it was collected, as quotes are checked in the Reviews: spacing and case aside, the words have to be there, and a passage of fewer than twelve characters is none. An answer whose passage is not in the change is asked for once more, told which; after that it counts as not supported. Answers that say nothing was found (no test, no more than needed, nothing seen) need no passage. Then the reader passes the change or asks for changes. **A pass that says the change hides the symptom, or that the test is not the bug's, is not taken as a pass**: it goes back to the maker with what the answer says.
- **A decision model on what the reader passed** (task "Weigh the fix", `fix.verdict`). The decision model the project names is asked two things it answers with a number, does the change remove the cause, and does it break anything else, and to choose in words; the number used is the lesser of "fixes" and "does not break", and answers whose words and numbers do not say the same count as none. It is given the report, the notes of the run (where the bug was looked for, what staging showed, the plan), what the run's tests said and the change. It approves nothing. As sure as the project asks (80% unless set otherwise, under Numbers) and no reservation of the reader: on. Less sure, no usable answer, or a pass with a reservation (more than the fix needs, could break something, a passage not found): in doubt. A change longer than 160,000 characters is not given to it and is in doubt.
- **A third reading of what is in doubt** (task "Read the fix a third time", `fix.third`), by the third model the project names, over its API, in the same fixed shape with the same check of passages. It passes the fix, sends it back to the maker with what to change, or leaves it in doubt. **What stays in doubt waits for the administrator with the reasons**: the run's wait says "A change is ready, and it is in doubt: …". A third model of the family that made the change is not asked about it.
- **Both models are the project's**, under Reviews, Settings, "Fixes of bugs" (migration 0117), from the decision models an account offers and the models a review can ask, of makers the project's texts may be sent to. A model that writes code only is never offered. Without a decision model the reader's pass stands; without a third model a doubt goes to the administrator as it is.
- **The candidate flow, "Fix a bug, weighed"** (`fix-bug-weighed`), beside "Fix a bug", which stays in force. The same work with: where the bug most likely is, ranked first; the plan and its reader before the fix; **the tests, the scan and the collection before the reader**, since what costs nothing should run before what asks a model; the reader in the fixed shape; the decision model; the third reading. It ends at the administrator's decision like the other. On the Bugs page a bug has "Fix, weighed" beside "Fix": the fix starts on the candidate instead. Nothing else starts on it.
- **How a closed bug was fixed, read further.** The commit a merged pull request made on the base branch is kept, so that the code before the fix can be checked out; and the pull requests that named the issue and were closed without a merge are counted. What was read before is read once more, by itself.
- **The reading tried on past fixes** ("How a fix is read", on the Bugs page; "Try the reading on past fixes"). For each of the closed bugs chosen (1 to 20, the ones closed last), two runs: the bug's own fix read against its report, and the fix of another closed bug read against the same report. Each run checks the repository out at the fix with the commit before it, collects what lies between as a change, and has it read as a fix of today is: the reader, then the decision model, then the third model. The card counts, for own fixes and for the others': how many the reader passed, how many the decision model was sure of, how many went on without a doubt, and how often a passage was not in the change. Nothing is published and nothing in the repository changes.

**Where it differs from the plan above, and why.**

- **The decision model is asked only about what the reader passed.** The plan says it also where "the two differ" the other way: the reader asks for changes and the number is high. That is not built. A reader that asks for changes names what to change, the maker answers it in the next round or says why not, and asking two more readers whether to believe the first costs about what the round costs. The measurement on past fixes says how often a reader turns down a fix that was merged; if that is often, this is the place to add it.
- **The third reader is a model asked over an API, not an agent in a sandbox.** It sees the report, the notes, the tests' results and the whole change, and cannot open other files. That keeps "which third model" one setting beside the decision model, lets it be of a third maker than the two subscriptions, and costs one call. An agent with the checkout would read more; it would also be of the reader's own family.
- **The reader of the change comes after the tests, the scan and the collection**, not before as in "Fix a bug". The passages are checked against the change as collected, and a change that breaks a test is not worth a reading.
- **The measurement's "changes that were not".** The plan sets the merged fix against changes that were not merged. What is read against a bug's report here is another bug's merged fix: good code that fixes something else. A reader that passes it reads badly, but turning it down is easy; it shows that not everything is passed, not how a near miss fares. Pull requests that were tried for a bug and closed without a merge would show that; they are counted, and reading them is not built (their branches are mostly gone, and what they were based on has to be worked out for each).
- **The Lab.** The Lab goes through past runs again, and "Fix a bug" has none. Once it has, "Fix a bug, weighed" can be tried on them there: both are flows that work on an item.

**Tried before the deploy.** Ten tests of the new parts, among them whole runs of the candidate flow with stand-ins for the agents and the models: a plan that goes back once and is then disputed; a passage that is not in the change, asked for again; a pass weighed as sound; a pass in doubt read a third time and sent back; a reservation that stays in doubt and waits with its reasons; a project that names no model; a pass that says the symptom is hidden; and the two runs of a measurement. Migration 0117 on a PostgreSQL of its own: up from 0116 with a fix read before it (which is then due once more), down, up. The pages looked at in a local console over a throwaway database.

**On live (1 December 2026), read and not pressed.** Deployed with the line emptied each time; nothing was out or waiting. Migrations 0116 and 0117 are in, eight pods run.

- **Falcone's closed bugs: 269.** How 239 of them were fixed is known, each with the commit of its fix, so the code before it can be checked out. For 30, GitHub's record of the issue names no commit and no merged pull request. None failed to be read. Five have a pull request that named them and was closed without a merge.
- Reading them took about half an hour, ten issues a minute, and again as long when the commits of the merges were read after the second deploy.
- The seven open bugs each have "Fix" and "Fix, weighed". The five tasks and the candidate flow are in the catalogue and the library.
- The accounts offer OpenAI's decision model and about thirty on OpenRouter. No model is named for fixes yet, so today a run of the candidate flow would end "not weighed: the reader's pass stands".
- No measurement was started, no fix, and no setting changed: those are the administrator's.

**The first measurement (2 December 2026), and what it showed of the measurement itself.** The administrator named OpenAI's decision model and Claude as the third model, and tried the reading on four bugs (eight runs). Every run ended at the reader with "stopped". Each of Falcone's merged fixes also moves the chart's pin in two files under `.github/workflows/`, and the reader is told, as every reviewer is, that a change touching `.github/` is a blocker. On its own bug's fix the reader's answers were, for example, "removes the cause" and "the test is the bug's", and it still stopped the change for that rule. A past fix is only read and never published, so the reader of a past fix is now told that those files do not block it, and a reading that stops a change keeps its four answers for the count. The eight runs say nothing of the reading; the measurement has to be made again.

**Not in force, and what is the administrator's.** "Fix a bug" runs as before. To try the rest: name the two models under Reviews, Settings; "Try the reading on past fixes" (each bug is two agent's steps on a subscription and up to four model calls); and "Fix, weighed" on an open bug. Which parts are put in force is said from those.

**The trials of 4 December 2026** (delegated by the administrator: "could you complete by yourself the points that are still open?"). Three were run on Falcone, read on live without changing anything, and corrected from what they showed.

- **Measure on past fixes** (one run, no agent, no model; 2,817 files of code, no summaries of the code). 233 closed bugs were asked about; for 37 every file of the fix is gone from the code, 196 were counted. The first file of the fix stood:

  | Ranked by | among the ten | among five | first | mean of one over the place |
  | --- | --- | --- | --- | --- |
  | the map of the code alone | 50 | 48 | 37 | 0.234 |
  | with how close the report lies to each file | 50 | 43 | 29 | 0.200 |
  | with the second reader too (what a run was given) | 48 | 46 | 20 | 0.174 |

  For 40 bugs no way found the file at all, and 39 of those are fixes that changed tests or documents only: a bug does not lie in the test its fix added. So the ranking service's two readings do not beat the map alone on Falcone, and put the right file first less often. What the page called "the best way" was only the fullest one available.
- **Try the reading on past fixes** (8 bugs, 16 runs: each bug's own fix, and another bug's fix as if it were this bug's). Of the 7 own fixes that could be read, the reader passed none; of the 7 others, none. The decision model was never asked, because the trial only asked it after a pass. The reader's fixed answers do tell the two apart: on its own fix "removes the cause" and "the test is the bug's" in 6 of 7 (the seventh, #1511, was fixed in the chart's repository and its pull request here holds a pin and documents only); on another bug's fix "neither" in 7 of 7. What made it ask for changes on every merged fix is their scope: each of Falcone's merged pull requests also moves the chart's pin in two workflow files and adds OpenSpec files ("more than the fix needs" 6 of 7). Two runs failed where the change was collected: the fix of #970 holds more than the 2 MB a change may hold.
- **Fix, weighed, on #1551** (one run, to the decision only; nothing was published). Staging showed the bug; ten suspects were given, the file the fix then changed at place 5; the bug's test was written and failed; the plan was accepted at first reading; the fix made the test pass, the tests were no worse, no secret; the reader asked for changes once and passed the second round (asked twice, one passage was not in the change); the decision model was **79% sure where 80% is asked** (fixes 0.97, breaks 0.21), so the fix went to the third reader as in doubt; and there the run failed: "A subscription cannot be asked from here: no sandbox can be started."

**Corrected from them, and deployed.**

- A passage quoted from a diff is looked for with and without the diff's own marks (+ and -); before, 29 of 33 passages counted as "not in the change". "Neither" needs no passage, as it cannot have one.
- The trial asks the decision model for every fix that was read, passed or not, and counts beside the reader's verdict what its two answers say ("removes the cause" and "the test is the bug's"): on a past fix that is what tells an own fix from another's, whatever the reader thinks of the scope.
- A fix that changed tests only is left out of the measurement of suspects and counted as that.
- **A step of a run that asks a model may name a subscription's model.** The third reader was named as one, and the launcher's own client had no way to a sandbox: it has now, the same way the console's has.
- **A run gives its agent the suspects in the order the project's last measurement found best** (the highest mean of one over the place; of equals, the way that asks least), and the map's own order where nothing was measured. The ranking service is asked in a run only where that order needs it. On Falcone that is the map alone.

**What is in force of Q3, decided from that (4 December 2026).**

- **In force:** nothing of Q3 is put into "Fix a bug" yet. It runs as before, with what Q4 and Q5 added after its pull request.
- **Why not yet.** The suspects find the fix's file among ten for one bug in three whose fix changed code (50 of 157): whether an agent fixes better with them is not measured, only where the file stands. The reader's fixed answers tell an own fix from another's, and its verdict is stricter than Falcone's practice. Of the decision model there is one number, from one run. The third reader has not answered once.
- **What decides it:** the two trials made again with the corrections (below, when they are read), and "Fix, weighed" on an open bug to the end. The candidate flow stays in the library beside "Fix a bug", to be started with "Fix, weighed" on a bug.

**The two trials made again (4 December 2026, after the corrections were deployed).**

- **Try the reading on past fixes** (the same 8 bugs, 16 runs; 14 could be read: for #970 the change is larger than what is collected at once, 2 MB, with either fix).

  | | read | the reader's two answers say it is the bug's fix | the reader passed | the decision model's number | went to the third reader |
  | --- | --- | --- | --- | --- | --- |
  | The bug's own, merged fix | 7 | 7 | 2 | 0%, 23%, 34%, 40% (and one whose answers did not hold together) | 2: asked for changes both times |
  | Another bug's fix | 7 | 0 | 0 | 0% six times (one stopped by the reader as not this bug's change at all) | 0 |

  The passages are found now: the reader was asked a second time for a passage in two of the fourteen runs, both on another bug's fix, where 29 of 33 passages had counted as "not in the change". **The reader's two fixed answers tell an own fix from another's every time (7 of 7 against 0 of 7).** Its verdict does not pass what Falcone merged: 2 of 7, for scope ("more than the fix needs": every pull request of Falcone also moves the chart's pin and writes its OpenSpec change) and for "could break something". **The decision model never came near what is asked:** at most 40% for a fix that was merged, where 80% is asked; it does separate (0% for every fix of another bug), but at the threshold of 80 it would pass nothing. The third reader answered both times it was asked, and asked for changes on both merged fixes.
- **Measure on past fixes** (one run, ten minutes): 233 closed bugs asked about, 55 counted, the same 50 among the ten (48 among five, 37 first for the map alone; mean of one over the place 0.77, against 0.65 with the report's closeness and 0.56 with the second reader). The map alone stays the best way and is what a run gives. **The count of what was left out was wrong in its words:** it said 141 fixes "changed tests only". Looked at against Falcone's own history, most of them changed code that is no longer where it was (the control plane's files moved, a console was replaced) and only their tests are left; of 183 merged pull requests of the agents, 18 change tests only. The measurement was right to leave them out, since nothing can find a file that is gone, and wrong to say why. **Corrected:** what a left-out fix counts as is read from the fix's own paths, not from what the checkout still has: a fix that changed code which is no longer there counts as "the code is no longer where it was"; one that changed test files only as "tests only"; one that changed no file of a language the map reads (settings, charts, texts) as "no code". A measurement made before says its counts in the old way until the project is measured again. **Measured again on live after the correction (4 December 2026, ten minutes, no model asked):** of 233 closed bugs asked about, 55 are counted; 164 are left out because the code their fix changed is no longer where it was; 7 because the fix changed tests only; 7 because it changed no code. The ranking of the 55 is the same as before, to the digit, and the map alone stays what a run gives. What the correction shows is how much of Falcone's history a measurement on past fixes cannot use: seven fixes in ten touched code that has since moved.

**What is in force of Q3, decided from both (4 December 2026).**

- **"Fix a bug" stays as it is.** The weighing by the decision model and the third reader is not put in force: on seven fixes that were good enough to merge it would have passed none without the administrator, and the two it sent to the third reader came back with changes asked. It costs a question and a step more for every fix and decides nothing the reader had not said.
- **In force from Q3:** the suspects in the order of the map alone, for a run of "Fix a bug, weighed" as before; the plan before the fix and the reader's fixed answers stay in the candidate flow.
- **Worth taking over, and the administrator's to say:** the reader's two answers ("removes the cause", "the test is the bug's") as a condition of "Fix a bug" itself. They were right 14 times of 14 here. That changes what stops a fix, so it is a new version of the flow, tried in the Lab and put in force by the administrator.
- **Not decided by a trial on past fixes:** whether a run fixes better when it is given suspects. That shows only in runs on open bugs, with and without.

### Q4. The pull request, GitHub Actions, and repairing what is red (C)

- **The pull request at the checker's approval** (default 1): the administrator's approval step leaves the two flows where the project's setting says so, and stays where it does not. The scan for secrets and the comparison of the tests with before the change stay before it in every case.
- **Following the checks.** `github.checks` as today, with two more outcomes read from GitHub: which jobs failed, and whether the same jobs fail on the default branch (a failure that is not the change's).
- **Task "Read a failed check"** (the platform's own): the failing job's log, cut to the failure, and the files it names.
- **The repair loop.** Red: one re-run of the failed jobs first, since a check that passes the second time was not a failure of the change. Still red: the maker is given the log and repairs it, the checker reads the repair, it is pushed to the same pull request, and the checks are followed again. A failure that is not the change's is repaired too, as the request says, in a commit of its own that says so, so that it can be told apart in the history. As many rounds as the flow allows; then the run stops and says what is still red.
- **What "the user must investigate" is taken to mean:** the flow does, not the administrator. The administrator confirmed this reading.
- **Green:** the merge, on the administrator's word or by itself (default 4), then on to D.

Done when: a pull request with a failing test of its own, one with a flaky job and one with a job that is red on the default branch each end green, and the history says which commit repaired what.

**Q4 as built (4 December 2026).**

- **After the pull request, in the three flows that fix or deliver** ("Fix a bug", "Fix a bug, weighed", "Deliver issue"): GitHub's checks are waited for (up to 60 minutes), what is red is repaired on the same pull request, and what is green is merged on the administrator's word. Before, these flows ended at the pull request.
- **Which jobs failed is kept** with the checks: each failed check with GitHub's number for it and, where GitHub Actions ran it, its job and workflow run.
- **Red, first: the failed jobs are run again, once for a commit** (task "Run the failed checks again", `github.rerun`). No agent takes part. A check that passes the second time was no failure of the change, and the run goes on as green.
- **Still red: what failed is read** (task "Read a failed check", `github.failed_check`), by the platform, with no model: the logs of up to three failed jobs, cut to the failure (the lines that say an error with what stands around them, and the sixty lines before the step failed; no timestamps, no colours; six thousand characters a job), what each check pointed at in the code, and the files those name, without the files of dependencies and of the workflows. It also reads the checks of the head of the branch the pull request is for: **a check that fails there as well is not the change's**. What is read is left as a note of the run, which every agent after it sees.
- **The repair is a round of the flow like the change was.** The run clones the repository again at the pull request as it is (task "Clone the repository", new setting `at: pull_request`), installs, and an agent repairs with an instruction of the flow that forbids skipping, disabling or deleting a test or a check and changing the files of the continuous integration. An agent of the other subscription reads the repair; the tests are compared with before the change; the scan for secrets runs; the repair is collected, as what changed since the pull request. Then it is **added to the pull request as one commit** (task "Add the repair to the pull request", `github.push`): never forced, so nothing anyone else pushed is overwritten. The checks of the new commit are followed again.
- **A failure that is not the change's is repaired too, in a commit of its own that says so.** The change's own failures come first; the others are named to the agent as not to be repaired in that round, and get the next round. Their commit reads "Repair lint: red on main as well", and says that the check fails without the change of the pull request. The history tells which commit repaired what. (Open decision 1, built as assumed.)
- **As many repairs as the flow allows** (setting `rounds` of "Read a failed check": three, at most five). Then the run ends, says what is still red and that it was repaired that often, and the pull request stays open. It ends the same way where nothing can be read: checks that did not finish, or that another service reports.
- **Green: merged on the administrator's word.** The run waits with "All 4 checks of GitHub's passed on pull request #12. Merge it into main, or leave it open." Merge: merged as it stood when the checks were read, with its repairs. Leave it open: the run ends well and nothing is merged. A word to publish is not a word to merge: which question was answered is kept with the answer.
- **What a project lets the platform do without asking** (migration 0118; the card "Without asking you" on the project's flow assignment page; confirmed with the password). Two switches, both off: *open the pull request when the reader has passed the change*, and *merge when GitHub's checks are green*. The first holds for the three flows only, never for a change that came to the decision in doubt, and never for a measurement; the review by the other subscription, the tests and the scan stand before it in every case. The second never merges a pull request GitHub ran no checks on: that still waits for a word. A pull request opened without asking says so in its text.
- **The engine can go back to a sandbox after a task of the platform's own.** Until now the platform's tasks came last. One task type may be followed by sandbox tasks ("Read a failed check"); what it leaves and the step that follows are written together. The rule of flows was widened by exactly that, and two were added: a repair is added only by way of the review, the tests, the scan and the collection, and it is covered by the decision that opened the pull request.
- **While GitHub works the run keeps nothing in the cluster:** its volume is let go when the repair is pushed, and a later repair clones again.
- **A flow gone through on paper** follows the repair as well, and stops it where the flow's repairs are used up.

**Where it differs from the plan, and why.**

- **"Whether the same jobs fail on the default branch" is read where the failure is read**, not by the task that waits for the checks: it costs two more questions to GitHub and is only needed when something is red.
- **The merge asks for a word of its own** rather than being part of the decision to publish, in the platform's own flows. Publishing and merging were one decision in a flow that merges; now that the flows repair in between, what is merged may hold commits the administrator has not seen when publishing. A flow of the administrator's own can still merge without (setting `word` off), as before.
- **The supervisor is not asked when a repair touches what the change did not.** That is Q6.

**Tried before the deploy.** Eleven tests of the new parts, among them whole runs with stand-ins for GitHub and the agents: a job that passes the second time; a red check read, repaired, pushed and merged on a word; a check that is red on the base branch as well, repaired in a second commit that says so; a run whose repairs are used up; a project that publishes and merges without asking, and a pull request nothing checked that still waits. Migration 0118 went up, down and up on PostgreSQL 16.

**What it needs of the GitHub App.** To run failed jobs again: *Actions: read and write*. To read a job's log: *Actions: read*. To read what a check pointed at: *Checks: read*, which reading the checks needs already. Without the first two a red check is still read from what the checks pointed at, and the note says that the log could not be read and why.

**On live (4 December 2026).** Deployed once the weighed run on #1551 had ended, with the line emptied; nothing was out. Migration 0118 is in, eight pods run. The catalogue has "Run the failed checks again", "Read a failed check" and "Add the repair to the pull request"; the three flows in force are the platform's own and end restore, reinstall, repair, reread, reverify, rescan, rebundle, push, merge. Falcone's "Without asking you" reads off for both switches and was not changed. No run has met a red check yet: whether the GitHub App may run jobs again and read their logs shows at the first one, and the note of the run says so where it may not.

### Q5. Deployment through Argo CD, and the last check (D)

- **Task "Deployed on staging"** (`deploy.argocd`, the platform's own): after the merge, waits until the environment's Argo CD application is synced to a revision that holds the merge and is healthy. How a project gets there differs and is a setting of the environment: the application follows the branch by itself; or it is synced on request; or a tag of an image is written to a deployment file first, as this platform's own deployment does. The platform asks Argo CD to sync where the project says it may, and otherwise waits and says what it waits for.
- **A limit of time,** and what is said when it passes: not built yet, built and not synced, synced and not healthy. A deployment that is not healthy is told at once and is not rolled back by the platform: that is the administrator's.
- **The last check.** The script kept from A is run against staging again, twice. It no longer shows the bug: the bug is "Fixed and verified", its issue is closed by the platform with a comment that names the pull request and the version on staging, as issues are closed by the system. It still shows: the bug goes back to "In progress" with what the script returned, the queue's next item is held, and the supervisor is asked what happened.
- **The bug's states** gain "Cannot reproduce" (Q2) and "Fixed and verified"; "Fixed" stays for a merge that staging has not confirmed.
- **Enhancements** end at the merge and the deployment in this phase; a check of an enhancement on staging is a later matter.

Done when: one bug of the first project goes from the queue to "Fixed and verified" with no step by hand beyond those the settings keep for the administrator.

**Q5 as built (4 December 2026).**

- **Task "Deployed on staging"** (`deploy.argocd`, the platform's own; after the merge in the three flows that fix or deliver). It reads the project's Argo CD application every half minute, with no sandbox meanwhile, and asks GitHub whether the commit an image's tag names holds the commit the merge made (the same commit, or one after it). It ends when the application runs such a version, is synchronized and healthy, and says "shop-staging runs sha-…, which holds pull request #77." Until then the run says where the deployment stands:
  - **not built**: what the application would install were it synchronized (read from Argo CD's rendered manifests, after asking it to compare with its repository) does not hold the merge yet;
  - **built, not synchronized**: it would, and nothing synchronizes it;
  - **synchronizing**, and **not healthy yet**, with the parts Argo CD names;
  - what runs names no commit (its images carry no one tag of a commit), or Argo CD or GitHub could not be read just now.
- **A limit of time** (setting `minutes`: 60, at most 240). When it passes the run ends as failed with where the deployment stood.
- **Not healthy is told and not rolled back.** An application that holds the merge and is Degraded for three minutes ends the run as failed with the parts and what Argo CD says of each. Nothing is rolled back or synchronized again: that is the administrator's.
- **Synchronizing is a setting of the project, off** (migration 0119; on the project's Staging page, "When a run has merged a change: the platform may ask Argo CD to synchronize it"; set with the password). Where it is on, and Argo CD does not synchronize by itself, the platform asks Argo CD once for a version that holds the merge: no pruning, no force. Where it is off, the run waits and says that nobody synchronizes it and where to allow it. A project's account that may not synchronize is said with Argo CD's own words.
- **Task "Check the fix on staging"** (`staging.recheck`; a sandbox, no agent, no model). The script kept from "Show the bug on staging" is put back as it was kept and run twice against staging, as it was run before the fix. Both runs say the bug does not show: gone. Both say it shows: still there. Anything else tells nothing of the fix. A bug no script showed on staging before the fix has nothing to run: the run ends there, fixed and not verified.
- **Task "Say what staging showed of the fix"** (`staging.result`, the platform's own). Gone: a comment on the bug's issue, written once, that names the pull request, the version on staging and what the script said; the issue is closed as completed where the merge did not close it; the bug stands as **Fixed and verified**. Still there: a comment with what the script returned, **the issue is opened again**, the bug is in progress again and counted as come back, **the queue the run is an item of is held** with the reason, and the run ends as failed. Not to be told: nothing is written, and the bug stays fixed. The item follows what was done to its issue at once, without waiting for GitHub to be read.
- **Where GitHub does not take the comment** the run waits and says so: publish again writes it again (the script is not run again), discard leaves the issue as it is and keeps what staging showed on the bug.
- **The bug's states** gain "Fixed and verified". It is about the pull request the bug names now: a later fix has not been asked about yet.
- **Enhancements end once they run on staging**, or at the merge where the project names no staging, as before.
- **The engine:** a second task of the platform's own may be followed by a sandbox ("Deployed on staging"), by the rule Q4 widened; a flow gone through on paper ends one of three ways by what the last check is said to show.

**Where it differs from the plan, and why.**

- **The platform writes no tag to a deployment repository.** For Falcone something does already (open decision 4, below), and a write to a second repository is not needed. Where nothing does, the run says "not built" until its time passes; writing a tag would be a task of its own.
- **GitHub closes the issue at the merge**, as a pull request that names it does; the platform does not hold that back. What the system adds is the comment that says it was verified, and it opens the issue again where staging still shows the bug. "Fixed" is the merge, "Fixed and verified" is the merge and staging.
- **"The queue's next item is held"** is built as: the queue is paused with the reason, to be resumed by the administrator.
- **How a project gets its merge to staging is read, not set:** whether Argo CD synchronizes by itself is what the application says, and the one setting is whether the platform may ask.

**Tried before the deploy.** Eighteen tests of the new parts, among them whole runs with stand-ins for GitHub, Argo CD and the agents: a fix followed through "not built", "not synchronized" and "not healthy yet" to deployed, checked there and verified, the issue told once and closed; a bug that still shows, with Argo CD asked once to synchronize, the issue opened again and the queue held; a script that says two things; a bug no script showed; a deployment that does not come in its time, and one that is not healthy; Argo CD that synchronizes by itself, and one that refuses; a project with no staging; an enhancement; an issue GitHub does not take a comment on, written again and left as it is; the setting with and without the password. Migration 0119 went up, down and up on PostgreSQL 16. The whole suite: 1,004 tests.

**On live (4 December 2026).** Deployed with the line emptied; one call was out and was waited for, no sandbox worked. Migration 0119 is in, eight pods run. The catalogue has "Deployed on staging", "Check the fix on staging" and "Say what staging showed of the fix". The three flows in force are the platform's own: "Deliver issue" ends push, merge, deployed; "Fix a bug" and "Fix a bug, weighed" end push, merge, deployed, recheck, told. Falcone's Staging page reads "the platform may ask Argo CD to synchronize" as off, and it was not changed; no other project names a staging. Falcone's suspects are given in the order of the map alone, which its last measurement found best. No run has gone past a merge yet: the first bug that does shows whether Falcone's application is read as built, synchronized and healthy the way the tests assume.

### Q6. The supervisor follows every run

The one that stands above a run, sees all of it, and can change what happens where that is needed. Not the judge of the Reviews, which is the second model that is asked the same question: this is the supervisor's oversight.

- **A feed, not a poll.** Every change of a run is an event the supervisor's record receives as it happens: a step began or ended and how, a round was used, a check turned red, a deployment waits, a budget is near. The events exist in the run's history today; they are not sent anywhere.
- **Told all the time, asked at the moments that matter.** A model's turn for every event of every run would cost more than the runs. The supervisor is given a turn at the end of each stage (A, B, C, D), at every answer that is not the expected one, and whenever a rule says a run looks wrong: more rounds than runs of this flow use, a step far longer than usual, the same file changed back and forth, a repair of a check that touches what the bug did not. The limit of turns an hour that the operations role has applies.
- **What it reads in a turn:** the run so far in a fixed, short form (stages, answers, what each rested on, what it cost), the same for the queue, where the run stands in the line for its models (L5), and what it said about this run before.
- **What it may do,** by the classes its tools have today: at once, what adds and can be undone (a note to the next step, a question to the administrator, holding the next item of the queue); with a recorded reason, pausing the run at the end of its step; on the administrator's word, anything that stops work that holds a change, or that goes past a limit. It never approves, merges or deploys.
- **A proposal is a record:** what it would change, why, and what it rests on, in the run's page and the inbox, accepted or dismissed in one press.
- **The run's page** shows the supervisor's notes beside the steps they were about.

Done when: a run that goes wrong in each of the four stages is noticed, the supervisor's turn says what is wrong from the run's own record, and what it did or proposed is on the run's page.

**Q6 as built (4 December 2026).**

- **The feed.** Every change of a run of work is written as it happens (`run_events`, migration 0120): a step began, a step ended and how, the run went on after a task of the platform's own, where it stands among those tasks (said once, not at every pass that asks GitHub or Argo CD again), it waits for the administrator, it was decided, it ended, it was paused, it was let go on. Written by the same code that changes the run, in the same transaction. Kept thirty days.
- **Weighed without a model.** The platform reads the feed every pass and says of each event which task it was and which stage that task belongs to (`engine/stages.py`: A the staging and whether the bug shows, B everything that makes and checks the fix, C the approval, the pull request and GitHub's checks, D the deployment and the last check; cloning and checking out belong to none, since a run does them again when it repairs a red check). A moment is: a stage ended, or the run went back a stage; a step answered something other than the first answer its task names; a task of the platform's own did not go as hoped (checks failed, could not be merged, not deployed, the bug still shows); the run began a round beyond the most that the last runs of its flow used; a step has run three times as long as a step of its name usually does, and at least fifteen minutes. "Usual" is read from the last thirty runs of the same flow of the same project that ended well, and nothing is said while there are fewer than five.
- **Rounds are counted, not asked about.** The reader asking for changes, tests failing inside the loop: these are rounds. They are a moment only by the rule on rounds. Which way a choice went, and the administrator's own answer, are never moments.
- **A moment is an incident of its own kind** (`run_moment`). The turn, the limit an hour and the record are the operations role's: trouble goes first, then the moments of one run, the one that waits longest, in one turn. The turn is given the moments and the run's record in a fixed, short form: its stages with every step, its answer and the expected one, its rounds against what is usual, what happened after the steps, what it cost, its queue, its place in the line of calls, the notes added to it, and what was said and done about it before. A moment nobody looked at within 45 minutes is closed and says so; a moment is never put before the administrator as trouble.
- **Off until the administrator switches it on.** "The supervisor follows every run", on the supervisor's page under what it does by itself. Off, the feed is still written and shown; nobody is asked.
- **What it may do.** At once: a note for the next step (`add_run_note`), taking one back, pausing the run at the end of its step with a reason (`pause_run`), letting go what it paused itself (`resume_run`), holding a queue (`pause_queue`, as before). On the administrator's word: stopping a run that holds work (as before), letting go a run the administrator paused. Each can be set to "confirm" in the supervisor's tools. It has no tool that approves, publishes, merges or deploys.
- **A note** (`run_amendments`, kind `note`; Q7 adds the other kinds to the same record) is put after the instruction of the step that begins next, or of the next step of a name, with the sentence that it is information and says nothing of how to decide. It is told once, stays with that step when the step is tried again, and can be taken back until then. Five wait at most for one run. A run of the Lab is told none.
- **A pause** holds a run between its steps: the step that is under way ends as it began; no further step begins and no task of the platform's own is carried out (no pull request, no merge, no deployment) until the run is let go on. Its waiting calls leave the line. It is in the inbox as "Held", and is not counted as a run that makes no progress.
- **The run's page** has "Following this run": the pause and its reason with "Let it go on", "Pause at the end of its step", "Add a note for the next step", the notes that wait with "Take back", and what the supervisor did or proposed with how it stands. Beside each step: the stage it begins, the notes it was told, and what was said about it.

Not as planned, and what is left.

- **Two of the rules are not built:** "the same file changed back and forth" and "a repair of a check that touches what the bug did not". Both need what each round changed, file by file, and a step keeps only the change as it stands at its end. They wait for that record.
- **"A budget is near" is not an event.** A run that goes past what its flow allows is stopped by the flow, as before, and that is trouble the supervisor is asked about already.
- **A proposal is accepted or dismissed in the inbox,** where every action that waits is; the run's page says that it waits and links there.
- **The turn costs what a message to the supervisor costs,** on its subscription. With the limit of six an hour and several runs under way, moments will pass unlooked at; that is said on the page and in each such moment.

**Tried before the deploy.** Eleven tests of its own (`tests/test_run_following.py`): which stage each task belongs to and which answer is the expected one; the feed written by a run and weighed; moments raised only with the switch on; what the turn is given; trouble before moments, and a moment nobody looked at closing by itself; the rules on rounds and on a slow step, each with too few past runs and with enough; the record's shape; a pause holding a run between its steps and the run going on after; a note told once and taken back; the supervisor's five tools and which of them need the administrator; the console's four routes and the switch saved. The whole suite passes with them (1,026 tests).

**On live (4 December 2026).** Deployed with migration 0120; eight pods on the new image, the line of calls emptied before and let go after. Read without pressing anything: the switch "The supervisor follows every run" is on the supervisor's page under "Trouble", and off; the five tools are in the supervisor's list, each set to act at once; a run of work answers with what follows it (its stages by step, its rounds against what the last 25 runs of its flow that ended well used, no pause, no notes); the run's page draws the stages above its steps; the inbox loads with the kinds it had; no page raised an error. With the switch off nobody is asked: the feed is written and weighed, and no moment is raised. Seen on a run that ran (the trial below, bug #1676): its steps under "Stage A: whether the bug shows" from the reading of staging's version on and "Stage B: the fix, made and checked" from the suspects on; a note for the step `reproduce` told to step 6 and to no other; a pause holding the run after its clone, the next step saying "Paused by the administrator" with the reason, and the run in the inbox as held until it was stopped. **Found and corrected:** a run that had ended was still shown as held when it had been paused before it ended; it is shown as held only while it can still begin something.

### Q7. Changing a flow while it runs

- **Amendments of a run** (migration): a run still starts from a version of its flow. What is changed for that run is kept beside it, in order, each with who made it, why, and when, and the run follows the flow with its amendments. The flow itself is not touched; other runs are not either.
- **Three kinds.** (1) Information: a note for a step that has not begun, added to what that step is told; or taking one away. (2) Parameters of a step that has not begun: its instruction, its model and effort, its minutes, the rounds the run has left. (3) Structure: a step that has not begun is skipped, another is put before it, or the run is sent back to an earlier step.
- **Only between steps.** A step that is under way ends as it began; the amendment holds from the next.
- **Checked like a flow.** The run's flow with its amendments goes through the same checks as a flow that is saved (`check_flow`). What holds for every flow cannot be amended away, by anyone: the checker is of the other maker, the scan for secrets, the comparison of the tests, the administrator's steps the project's settings keep, the limits of rounds, time and money.
- **Who may what.** The supervisor adds information at once. It changes parameters at once within bounds the administrator sets (no stronger model, no more rounds or money than the flow allows), and beyond them on the administrator's word. Structure waits for the administrator, unless they switch it on for the project.
- **Seen and undone.** The canvas shows the run's path with what was amended; every amendment that has not been used yet can be taken back.
- **From a run to the flow.** An amendment that helped is offered as a change to the flow itself, through `propose_flow` as today: a new version, tried in the Lab, in force when the administrator accepts it.

Done when: in a run of each type, a note, a changed parameter and a skipped step are made while it runs, are seen on its page, and one that breaks a rule of every flow is refused with the rule named.

**Q7 as built (4 December 2026).**

- **The record.** `run_amendments` (Q6 made it for notes) keeps every change of one run in order, with who made it, why and when; migration 0121 adds how it changes the flow (`value`). The kinds beside a note: a setting of a task (`set`: its instruction, its model and effort on a subscription, its minutes), the run's rounds (`rounds`), a task passed (`skip`), a task put before another (`before`), the run sent back once (`back`).
- **How a run follows it.** The amendments are applied, in the order they were made, to the flow the run started with (`engine/amend.py`: fixed, no model asked), and the run carries the flow that comes of it, the way a run of the Lab carries the flow it tries. The engine reads the run's flow at every step, so the change holds from the next step and nothing else in the engine changed. The flow in the library is not touched; the version the run started with is kept beside it, so that taking the last amendment back leaves the run following exactly what it started with.
- **Passed, put before, sent back.** A task that is passed stays on the canvas; what led to it leads where it leads when all is well. A task put before another gets a name of its own, and however it ends, the task it was put before follows. A run that is sent back goes to the named task once, when the step under way has ended, instead of going on: it is a round like any other, counted against the rounds the run has, and refused as the last round is.
- **Only between steps.** A task that is under way cannot be changed, passed or have a task put before it, and neither can a task of the platform's own that the run stands at: it ends as it began. The step that is next already keeps its place (its settings can still be changed). The refusal says so and names the way: when it has ended, or pause the run first (Q6).
- **Checked like a flow.** The flow with the amendment goes through the checks a saved flow goes through (`validate`), and whatever is wrong that was not wrong before is refused, with the rule named and its sentence: `publish_reviewed` (no reader of the other subscription), `publish_tested` and `collect_after_tests`, `publish_scanned`, `publish_decided`, `merge_checked`, `needs` (a task would be left without what it needs), `other_subscription`, `platform_last`, `setting` (minutes outside what the task may have, a setting the task does not have), `budget` (rounds outside 1 to 5). Of the 35 tasks of "Fix a bug, weighed", 22 cannot be passed, each by one of these rules; the 13 that can are the ones a flow can do without (the installation, the tests before any change, the reproduction on staging, the suspects, the two checks of the bug's own test, the reading of the plan, the weighing, the third reading, the rerun of a check, the clone and the installation before a repair, and saying what staging showed).
- **Who may what.** The administrator makes any amendment the rules allow, from the run's page, with a reason. The supervisor (`amend_run`, `take_back_run_amendment`) changes an instruction, gives fewer minutes or rounds, or has the same model reason no harder, at once; more minutes or rounds than the flow gives, another model, and which steps a run takes (passed, put before, sent back) wait for the administrator in the inbox. For the last three a project has a switch, "The supervisor may change which steps a run takes", with the two others under "Without asking you", confirmed with the password and off until it is turned on. What breaks a rule is refused before anyone is asked.
- **Seen and undone.** The run's page lists what was changed under "Following this run", each with who, why, when and the step that began with it, with "Take back"; "Change this run" opens the form (what is changed, which task, the value, why). The canvas draws the flow the run follows now, says on each task "Changed for this run", "Passed for this run", "Put in for this run" or "The run is sent back here", and counts the changes in its heading. The record the supervisor reads lists them. Each amendment and each taking back is an event of the run's feed.
- **From a run to the flow.** "Offer it to the flow" makes the amendment on the flow's draft (the one there is, or a new one from the version in force), checked the same way. The draft is tried in the Lab and published like any draft; until then no other run follows it. The supervisor is told in its instructions that a change of one run that helped is worth `propose_flow`.

**Not as planned, and what is left.**

- **The run's rounds in all, not "the rounds it has left".** A run counts its rounds per loop; what is set is how many it has, like the flow's budget.
- **Taking back is not limited to what was not used yet.** An amendment is taken back at any time, unless its task is under way or a later amendment builds on it; the run follows its flow without it from its next step on, and what a step that began with it did stays done. A run that went back already cannot have that taken back.
- **No ranking of models.** "No stronger model" is kept as: any model other than the flow's waits for the administrator, and so does the same model reasoning harder.
- **The run's minutes, tokens and dollars cannot be amended.** Only its rounds. A run that needs more of the others is the administrator's to start again, or its flow's to change.
- **A task of the platform's own cannot be put among the sandboxes' tasks** (the rule `platform_last` holds for one run as for every flow), so "ask the administrator before the fix" is not an amendment; pausing the run is how that is done.
- **A task that comes from a part cannot be offered to the flow** from the run's page; it is changed in the part.
- **The canvas has no view of before and after side by side.** It draws what the run follows now, with the marks.

**Tried before the deploy.** Seven tests (`tests/test_run_amendments.py`, `tests/test_run_amendments_asked.py`). Without a run: each kind made on "Fix a bug, weighed" and read back as a flow; in the three flows of work, the amendments that would pass the scan, the tests after the change, the reader of a repair, the administrator's decision or the push refused with `publish_scanned`, `collect_after_tests`, `publish_reviewed`, `needs` and `publish_decided`, too many minutes with `setting`, too many rounds with `budget`, a task before the pull request with `platform_last`; what the supervisor changes by itself and what it does not. With a run of "Deliver issue" in the test cluster: the tests before any change passed and the implementer given twenty minutes, made before the run began; the run then went clone, installation, implementer, the sandbox was given twenty minutes, the page's flow showed both; the step that was next and the step under way refused; sent back while the implementer worked, the run began the implementer again as round 2, once; taken back one by one until the run followed the version it started with. With a run of "Fix a bug": a note, fewer minutes for the fix and the tests before any change passed, all three kept and in the run's feed, and passing the scan refused with the rule and its sentence. As the supervisor: an instruction and fewer minutes at once; more rounds and a passed step waiting for the administrator; the passed step at once when the project's switch is on; three refusals before anyone was asked. In the console: the form's routes, the refusal as it is shown, the canvas reading the changed flow, "Offer it to the flow" making the flow's draft and leaving the version in force alone, and the project's switch saved with the password. The whole suite passes with them (1,033 tests).

**On live (4 December 2026).** Deployed with migration 0121; eight pods on the new image, the line emptied before and let go after. Tried on two runs of "Fix a bug, weighed" on Falcone's bug #1676, started for this and stopped before any decision (the trial the administrator delegated).

- **The first run, changed as it began:** a note for `reproduce`, thirty minutes for `reproduce` in place of the flow's, and the tests before any change passed. The run went clone, installation, staging's version, the reproduction on staging, the suspects, `reproduce`: no step for the tests. Step 6 began with the thirty minutes (said on the amendment) and was told the note. Its page showed "Following this run" with both changes, "Take back" and "Offer it to the flow", and the canvas "Changed for this run" and "Passed for this run". The run ended there by itself: its agent answered that it could not do its task, because this bug is a flake of browser tests and the sandbox has no Chromium.
- **Refused on live, each with its rule:** passing the scan (`publish_scanned`: "publish could publish a change that was not scanned for secrets since it was last written"), passing the reader (`needs`: the third reading needs the review), 300 minutes for the fix (`setting`: between 5 and 55), sending the run back to the pull request (`task`: not a task that runs as a step), passing the step that was next already (`under_way`).
- **The second run, paused at once:** it held after its clone. On it: the suspects passed (the reproduction on staging then led to `reproduce`), the project's tests put before the check of the bug's test under a name of its own (36 tasks, every way out of it leading to that check), two rounds for the run in place of four. Taken back one by one, the run followed its 35 tasks and four rounds again, as it started. Then it was stopped.
- **Not tried on live:** sending a run back (it needs a step that works, and is tried in the test cluster), the supervisor's own changes (they need a turn of the supervisor that follows a run, and the switch is the administrator's), and "Offer it to the flow" (it would have left a draft of the flow in the library). A run of "Deliver issue" was changed in the test cluster only.

### Q8. What a sandbox lacks, and where a bug's time goes

**Asked on 4 December 2026, from the bug reports.** (1) In a first run the agent said Chromium was not installed. The same can happen with anything that is not in the image or the pod. The supervisor is to add or start what is missing and take the flow up again; the image stays as it is, and what is added is added while the run runs. (2) The other executions stand still with no reason given, and one bug took more than 300 minutes: why a run is interrupted, and above all why it takes so long.

**What was found (read on live, nothing pressed).** Nothing was under way: all 50 runs had ended, the line of calls was idle, no lane was closed. What stands still is the seven open bugs of Falcone, each parked by the way its last run ended:

| Bug | Standing | Why |
| --- | --- | --- |
| #1676 | New | Its last fix was stopped by hand (the trials of Q7); the one before ended blocked: "Chromium unavailable" |
| #1649, #1646, #1056, #1007 | Waits for its reporter | The step on staging answered "cannot tell", and that ended the run at its fifth step. Two of them are `chore(deps)` issues, one asks for a verification, one is a fault of a runtime's sandbox that staging's addresses cannot show |
| #1255 | Cannot reproduce | The failing test was not written: the agent said the revision was not in its checkout and "Chromium unavailable" |
| #1551 | In progress | Its pull request (#2028) is open and waits to be merged |

- **The long one is a wait, not work.** The run of #1551 with "Fix a bug" took 865 minutes from its start (2 December, 07:36) to its end (22:01). Its thirteen steps in ten sandboxes took 53 minutes and had ended at 08:30. For the other 811 minutes the run stood at the administrator's decision to publish. The queue "Bugs by severity, 2 December" (six bugs, one at a time) stood behind it all that time: started 06:37, finished 22:46.
- **The interruption was a fault of the platform, since corrected.** The run of #1551 with "Fix a bug, weighed" (4 December) worked 69 minutes through 25 steps: two rounds of a fix (16 minutes) and the tests (9 minutes) each. The decision model came out 79% sure where 80% is asked, the third reading was called, and it failed at once: "A subscription cannot be asked from here: no sandbox can be started". The launcher's own service for models had no way to start a question in a sandbox. That was corrected the same morning (with Q5). The run's 69 minutes were lost all the same, because a run that failed cannot be taken up at the step it failed at.
- **Where the working time goes.** The project's tests take about 8.6 minutes before any change and about 9 after every change (ten commands; one of them, `pnpm --dir apps/web-console test`, fails every time because the folder is not there: a command of the project's manifest in the original repository, which is not changed from here). The fix takes 16 to 28 minutes. The step on staging took 43.6 minutes on #1007 to say that it could not tell.
- **Chromium.** The image has Debian's Chromium, for the platform's own helper that shows a bug on staging. The project's own Playwright asks for the browser of its own version under `~/.cache/ms-playwright`, which is empty in every sandbox, and the proxy did not let Playwright's downloads through. The agent looked, found nothing and said "Chromium unavailable" without trying.

**As built: what a run lacks is added for that run.**

- **A list of what the platform adds by itself** (`engine/provide.py`: fixed, no model asked). Each entry has the commands that add it, what the later steps are given, and the words by which a step shows that it lacks it:

  | Name | What the run has then | How |
  | --- | --- | --- |
  | `playwright-chromium` | The Chromium that the project's own Playwright drives, of the version each Playwright in the repository asks for | Fetched by the project's own `playwright install chromium` onto the run's volume; `PLAYWRIGHT_BROWSERS_PATH` points every later step at it |
  | `postgres` | A PostgreSQL 16 on 127.0.0.1:5432, empty at every start | Started beside every later step; `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` and `DATABASE_URL` are set |
  | `redis` | A Redis 7 on 127.0.0.1:6379, empty at every start | Started beside every later step; `REDIS_URL` and `REDIS_HOST` are set |

- **The task "Add to the sandbox"** (`workspace.provide`). A step of its own in the sandbox image, with the run's volume and the network open to the proxy's list. It writes under `/workspace/.provided` and nowhere else, so what it fetches is there for every later step of the run and gone with the run. What it added is kept with the run: the settings every later command gets (under the command's own), the folders put in front of the search path, the services, and a sentence that every later agent is told ("Added to this sandbox for this run: … do not report the browser as missing without having tried to launch it").
- **A service runs beside the step, in the step's pod.** It is a container of its own that starts before the step and ends with it (a sidecar), unprivileged like the step, with folders of its own to write to and no volume of the run. The step starts when the service answers on its port. Nothing of it outlives the step: every step that needs data makes it.
- **The rule that takes the step again** (in the engine, fixed, no model asked). When an agent could not do its task, what it said is read against the list; when commands failed (or the project's tests ran), what they printed is. If something on the list is missing and the run was not given it yet, the task that adds it is put before the step for this run alone (an amendment of Q7, made by "supervisor" with the words that showed it), the step ends as "lacks", and the run goes on with the added task and then the same step again. Each thing is added once in a run and a run is given six at most; a step that says the same again after it was added ends as it would have, and its detail says that it had been added.
- **The image is not changed.** Nothing is installed into it and nothing outlives the run. The proxy's list gained Playwright's two download hosts (`cdn.playwright.dev`, `playwright.download.prss.microsoft.com`); the images of the two services are pulled by the cluster, not through the proxy.
- **What is not on the list.** The administrator adds it from the run's page ("Change this run", "Add something to the sandbox"): names of the list, or commands and settings of their own writing, with a title. The supervisor does the same with `amend_run` (`put_before`, task `workspace.provide`): a name of the list holds at once; commands and settings of its own writing wait for the administrator's word, whatever the project's switch for the steps of a run says. Settings that are the platform's own (the way out, the home, the search path, what the subscriptions' clients read) are refused. The run's page lists what was added under "Added to this run's sandbox".

**As built: what the analysis asked for.**

- **A queue of bugs goes on while a run waits for a decision.** In a queue of bugs (not one that follows an epic's plan), an entry whose run stands at the administrator's decision holds no place: the next bug starts. Other queues keep their order, where the next issue may build on what the one before publishes.
- **"Cannot tell" on staging no longer ends the run.** The test in the code is tried next, as after "does not show": for a bug staging's addresses cannot show (a dependency, a fault inside a runtime) the test is the only way to show it. A bug that neither staging nor a test can show stands as before. The step on staging has 20 minutes.
- **The run's page says how long nothing worked on a run:** "From its start to its end: 14 h 25 min, of which 13 h 32 min nothing worked on it: it waited for a decision, an account or its turn", where that is a quarter of an hour or more.

**Not built, and proposed.**

- **Taking a failed run up again at the step it failed at**, with its volume kept. It is what would have saved the 69 minutes, and it is the general answer to a lack the list does not know: the run fails, the lack is added, the run goes on where it was.
- **Keeping for a project what its runs were given**, so that the next run starts with it. Today each run finds its lack once (some minutes of a step) and is given it then.
- **A message to the administrator when a run begins to wait for them**, on the chat channel. The 811 minutes were a decision nobody knew was asked.
- **An agent that passes over the browser tests instead of saying it is blocked** is not seen by the rule: the rule reads a step that failed, or commands that failed.
- **The command of the project's manifest that always fails** (`pnpm --dir apps/web-console test`) is the administrator's to correct in the original repository.

**Tried before the deploy.** Eight new tests (`tests/test_provide.py`, and one in `tests/test_queues.py`), and the two tests of what staging cannot tell rewritten for the new way. Among them, with the launcher and a made-up cluster: a delivery whose `implement` ends blocked with "Chromium unavailable; PR CI runs the browser tests" ends that step as "lacks", runs `provide-1`, and takes `implement` again with the setting and the sentence; the same answer a second time ends the run blocked, saying that the browser had been added. The project's tests failing with `ECONNREFUSED 127.0.0.1:5432` get `provide-1` and run again with the PostgreSQL beside them. A queue of two bugs starts the second while the first run stands at its decision.

**Tried in containers here (4 December 2026),** because no run was started on live (below).

- **The browser.** An image with the sandbox image's base and system packages, run as a step runs: user 10002, the root read-only, no capabilities, no new privileges, a folder for the run's volume. The Playwright that Falcone's console asks for (1.58.2) was installed in a folder of a repository. Before anything was added, launching the browser failed with the words the rule reads: "Executable doesn't exist at /home/agent/.cache/ms-playwright/…" and "Please run the following command to download new browsers". The list's script, run as the added step runs it, found that Playwright and fetched its Chromium (145; 622 MB of a run's 10 GiB) from `cdn.playwright.dev`, which sends the request on to `storage.googleapis.com`, a host the proxy's list had already. Then, with no network at all and only `PLAYWRIGHT_BROWSERS_PATH` set, the project's Playwright launched the browser and read a page. The libraries the browser needs are the ones the image has for Debian's Chromium.
- **The services.** Each with the restrictions of a step's pod (user 10002, the root read-only, no capabilities, only its own folders to write to): Redis answered PING; PostgreSQL 16 started, and a sign-in with the settings a step is given worked.

**On live (4 December 2026).** Deployed with the line emptied and no sandbox at work; eight pods on the new image; no migration. Read without pressing anything:

- The task "Add to the sandbox" is in the catalogue with its four settings, and a run's page offers the three names of the list.
- "Fix a bug" and "Fix a bug, weighed" in force lead "cannot tell" on staging to the test in the code, and give the step on staging 20 minutes. The Bugs page says so.
- The page of #1551's long run says: "From its start to its end: 14 h 25 min, of which 13 h 32 min nothing worked on it: it waited for a decision, an account or its turn."

**Not tried on live.** No run was started. A run spends a subscription and is the administrator's to start; this session's permission check refused the start, and that was not worked around. So four things have not been seen on live: the rule taking a step again in a real run; the download through the platform's own proxy; a service beside a step in the cluster (its image is pulled by the node from Docker Hub); and an agent that uses the browser once it is told that it is there. The next fix started on #1676 or #1255 shows the first, the second and the last.

## The line for the calls to models (L0 to L5)

Six phases of their own, because every phase from Q1 on asks models, most of them through a subscription: the classifier's trial, the reproduction on staging, the maker and the checker, the repairs of a red check, the supervisor's turns. They are built before those spend.

**What a line is.** A model is asked through an account: a subscription's, or an API key's. Each account is a lane, and a model of an account can be given a lane of its own. A lane has a width: how many calls are out at once. A call that wants a lane takes a ticket and waits; it is sent when the lane has room, and the room comes back only when a call that was out has answered, failed or run out of time. Nothing is sent around the line.

**Where it lives.** In the database. Questions are asked by the console's process and by the launcher's; an agent's step takes its account in the launcher. A line kept in one process's memory would not be one line.

### L0. One door, and a record of every call

Nothing is held back yet. What is asked is written down.

- **A ticket for every call** (migration): who asks (the run or the review, its project, what the call is for), whom (the account and the model), when it joined, when it was sent, when it came back and how, and what it used. Written at the two doors: `Models.ask`, and the lease an agent's step takes.
- **Read first.** From a week of tickets: how many calls were out at once on each account and model, how long a call takes, how long a call waited for an account, and how many failed as busy. The widths of L1 and L3 are set from that, not guessed.
- **A page "Calls"** in the console: what is out now, lane by lane, and the last hour.

Done when: every call on live for a day has a ticket, the counts agree with the usage the platform already keeps, and the page shows what is out.

**L0 as built (30 November 2026).** A ticket is written at the two doors (migration 0109). A question to an API account: when the request goes out, and when it comes back, with what it used and how it ended. A step in a sandbox, which a question to a subscription is: from the first time it asks for an account, so that how long it waited is known, when it is given one, and when the step ends. Who asked is said around the call by the reviews, the runs of Organize and Coverage, the evidence review and the model tasks of a flow, and travels with a subscription's question into its sandbox. The page "Calls" shows, account by account: how many at once it is set to, what is out and waits now, and for the last day the calls, the most at once, how long a call takes, the longest wait and what failed. Below it, what is out and waiting, and what came back last. A ticket that cannot be written never stops its call; one whose step is gone, or that never came back, is closed as lost; tickets are kept for 30 days.

**Not in the line, and said so:** questions handed to a provider as a batch are answered within hours at the provider and occupy no lane; they have no ticket. A call that does not say who asked is counted on the page as such.

**Read on live after the deploy (image 65bbf47c, migration 0109), nothing pressed.** The page "Calls" is in the navigation and lists the six accounts: the two subscriptions, "claude one" and "codex one", each set to 2 at once, and four API keys (Anthropic, OpenAI, OpenRouter, Google) with no limit. No call is out and none has been made since the deploy.

**What "done" still waits for.** A day of real calls on live. Falcone's runs are held and its review tokens are used up, so there will be calls to count when a run is resumed.

### L1. The line for subscriptions

Where it goes wrong today.

- **A lane for each account of a subscription,** as wide as its "Sandboxes at once": 2 for a new account, 1 where the administrator sets it.
- **Tickets wait; the line sends.** In the order they joined. A question is not started as a sandbox before its turn, so it no longer waits in one for an account, and no longer fails as busy after seven minutes: the time a call may take is counted from when it is sent.
- **An agent's step waits in the same lane.** A flow that delivers work and a review that asks a question are the same to a subscription. The step's sandbox starts when its ticket is sent.
- **What is out is given back for certain:** when it answers, fails or runs out of time, and after a restart by a limit of time on the ticket, as the questions of a run are today.
- **What it replaces.** The rule built this morning, by which a run counted the questions out to a subscription itself, goes: a run asks for as many tickets as it has records ready, and the line decides how many are out.

Done when: with Organize, Coverage and a connection's run started together on a copy of a project, no more calls are out to a subscription than its lane is wide, none fails as busy, and all three end.

**L1 as built (1 December 2026).**

- **The order.** An account of a subscription that has room is given to the call that joined the line first, among the calls that would take it (migration 0110). Until now it went to whichever step asked at that moment. Questions of the reviews and the steps of flows wait in the same line, lane by lane: a call to another subscription waits behind none of them.
- **The width** is the account's "Sandboxes at once", as before: 2 on both accounts on live.
- **A call nobody asks for any more holds no place.** A waiting call asks for its turn at every pass of the launcher; one that has not asked for two minutes, or whose step is no longer waiting, is passed over, so that the line never stands behind something that is gone.
- **The time a call may take is counted from when it is sent.** A question waited up to seven minutes in all, most of it for an account, and then failed as busy. It now has seven minutes from the moment it is given an account.
- **How long it waits its turn.** A run of Organize or Coverage waits for as long as its turn takes: it keeps no claim that lapses meanwhile, and a question that waits is no longer taken for lost after eight minutes. The other reviews (Connections, the planning reviews, the evidence review) each keep a claim of their own that would lapse, so their questions wait ten minutes and are then asked again later, as a busy answer was until now. L4 lifts that.
- **A run keeps enough in the line to take every turn it is given:** as many questions out or waiting as the subscription takes at once, and no more. The rule of the morning of 30 November, which counted the questions of all runs, is gone: who is sent is the line's to say.
- **Leaving the line.** A question whose asker gives up, or whose subscription is signed out while it waits, is taken out of the line.
- **The administrator trying an account** ("Try") does not wait behind the work: it waits only for the account to have room.

**Not built in L1, and where it comes:** turns between runs, so that a long run does not stand in front of a short one (L2); the line for API keys and a lane for one model (L3); tokens held only when a call is sent (L4). A question that a process had in the line when it was restarted is still sent once and answered for nobody: at most as many as an account takes at once for each run, and the run asks them again.

**Read on live after the deploy (image 0a8a2bc6, migration 0110), nothing pressed.** The page "Calls" says that calls to a subscription wait their turn. Both subscriptions are set to 2 at once. No call has been made since: the line has had nothing to order yet.

**On the "done when":** tested with calls that wait and come back in every order named above. Three runs together on a copy of a project is not run here: it needs sandboxes and signed-in subscriptions, which only the cluster has. It is read on live when runs are resumed.

### L2. Whose turn it is

A line that is only first come, first served lets a run of 2,000 questions stand in front of a run of 20.

- **Turns between runs.** Within a lane the runs that wait are served in turn, one ticket each, the oldest run first: three runs share a lane of two, and a short run is not behind a long one.
- **Four classes, the higher first:** what the administrator asks for at this moment and waits for (a question to the supervisor, "Try" on an account, a single check); work on items (the steps of a flow); runs the administrator started (Organize, Coverage, Connections, a trial); what runs by itself (the automatic checks, summaries, the Lab's repeats). A lower class is served when no higher one waits, and one call in every ten goes to the lowest class that waits, so that nothing waits for ever.
- **By hand:** a run is moved to the front, held, or its waiting tickets are taken away. From its own page and from "Calls".
- **A queue of work and the line.** A work queue (Q0, Q1) says which item is next; the line says when its steps are sent. An item of a queue that runs is work on items, whatever started the queue.

Done when: a run of 20 started after a run of 2,000 ends first; a question to the supervisor is answered while both run; a held run sends nothing and what it had out comes back.

**L2 as built (1 December 2026).**

- **Turns between runs.** Of the calls that wait for an account, the one sent next is of the run that account served longest ago; a run it never served goes before all. Of one run, the call that joined first. Tested: a long run with four calls in the line and a short one that joins after it with two are served short, long, short, long, long.
- **Four classes,** kept with every ticket: what the administrator waits for (the supervisor's own turn, "Try" on an account, a question the supervisor asks a specialist); work on items (a step of a flow that delivers, audits or discovers); a run the administrator started (Organize, Coverage, Connections and the other reviews); what runs by itself (a run the project's settings started, the automatic planning reviews, summaries, the Lab). The highest class that waits is served, and every tenth call an account sends goes to the lowest class that waits.
- **What the administrator says of a run** (migration 0111), from the page "Calls", which now lists the runs that have calls in the line: **Put in front**, and its calls go before every class; **Hold**, and none of its calls is sent, while what it has out still comes back; **Let it go**, and it takes its turn again.
- **An account that was just given to a call is taken** before its sandbox has started. Until now a second call could be given the same account in the same pass. Found by the tests of this phase.

**Read on live after the deploy (image 3f1095c2, migration 0111), nothing pressed.** The page "Calls" answers and lists the six accounts. No run has a call in the line, so the list of runs and its buttons are not shown yet: they appear with the first call that waits.

**Not as planned.**

- "Its waiting tickets are taken away" is not a button of its own. Holding a run does what it was for: nothing of the run is sent. Taking its tickets away as well would only make the run ask them again a minute later.
- A run is marked from "Calls", not yet from its own page: that comes with L5, where every run says where it stands in the line.
- The reviews that keep a claim of their own (Connections, the planning reviews, the evidence review) still wait ten minutes at most for their turn and are then asked again. Turns between runs make that wait shorter; it is lifted in L4, where a call that waits holds nothing.

### L3. The line for API accounts, and a lane for a model

- **An API account is a lane too,** 4 wide unless set otherwise, because an API takes calls side by side and a narrow lane would only slow it.
- **A lane for one model** of an account, narrower than the account's: the option to say "this model, one at a time". Set on the account's page beside its models. A call waits for the model's lane and the account's.
- **A provider that says it is busy, or a subscription that says until when it is limited, closes the lane until then.** Today every caller waits and asks again for itself, and each asking is one more call to a provider that asked for fewer. The ticket that was refused goes back to the front.
- **More than one account of a provider:** a ticket takes the first lane with room, the least used first, as accounts are chosen today.
- **The models a run asks one after the other** (a first model, the run's own, the judge, a third) each wait in their own lane: the judge's lane being full does not hold the answers back.

Done when: a model set to one at a time has never two calls out; a lane that was told to wait sends nothing until the time it was given, and then goes on by itself.

**L3 as built (1 December 2026).**

- **An account with an API key is a lane** (migration 0114). It takes four questions at once unless it is given its own number, from 1 to 64, in its dialog on the Accounts page ("Questions at once"). A question joins the lane of its account as a ticket that waits, and is sent when the lane is open, has room, and it is the question's turn: the same order as for subscriptions (what the administrator waits for, work, runs, what runs by itself; the runs in turn; a run put in front; a held run not at all). The check is one transaction with the account's row locked, so two processes cannot both take the last place. Tried on PostgreSQL without the lock of one process: 30 calls from 30 threads to a lane 3 wide were never more than 3 out.
- **A lane for one model,** on any account, with an API key or a subscription's: "Models with a lane of their own" in the same dialog, one model per line with how many calls at once. A question waits for the model's lane and for the account's, and a step in a sandbox too: an account that serves three sandboxes and has "opus 1" gives the second step for opus no account while the first works, and gives one to a step for another model that joined later. A call that waits for its model's lane keeps nobody else from the account. Tested: 4 calls to a model set to one at a time and 9 to another through one account, never two of the first out, never more than four in all.
- **A provider that says it is busy closes the lane** for as long as it asked (what it says in its answer, or 3 and then 15 seconds where it says nothing). Nothing is sent to that account meanwhile, also not what had room. The call that was refused goes back to the line in front of those that were never sent, and is the one that is sent when the time is over: it finds out whether the lane is open. Answered, the lane is open and the others follow by themselves. Refused three times, the account rests for five minutes, as before. A call that was out when the lane closed and comes back answered does not open it. A run waits for as long as the provider asked, up to 15 minutes; an asker that does not wait in the line (the supervisor's own questions, a task of a flow) waits a minute at most, as before. Tested: a lane 2 wide, the second call refused with "0.9 seconds": nothing went out for those 0.9 seconds although the first call had come back and left room, then the refused call, then the two that had waited.
- **A run that waits for a closed lane goes on by itself.** Until now a run whose only account rested was paused with "Resume when the account can be asked" and waited for the administrator. Now its question waits in the lane until it opens.
- **More than one account of a provider:** a question takes the first whose lane has room, of those the one the run asked with before, or else the one unused longest; where every lane is full it waits in the first; a closed lane is taken only where no other is there. Tested with two accounts one wide each.
- **The worker waits for no question.** Each is asked in a task of its own, to an API account as to a subscription: a question that waits for its turn, or for a lane that is closed, keeps no other run from asking.
- **A run puts its questions side by side:** to an API account as to a subscription, as many as the provider's accounts take at once (never more than 8 of one run). Each of the run's models waits in its own lane: a record whose next question goes to a provider that takes no more of the run now is looked past, so the judge's lane being full does not hold the answers back. What is asked about one record keeps its order (answer, judge, back).
- **Limits in dollars hold as before.** A limit in dollars is checked before a question is asked, against what was paid, and with several out what they cost is not paid yet. So each question out is counted at twice what the run's questions cost on average so far, and another goes out only while the run's own limit and the project's limit for a month would still hold; until its first answer is paid a run asks one at a time. The tests of the limits pass unchanged: a measurement limited to $0.05 whose first answer costs $0.06 asks one, and a project limited to $0.0015 a month is held after two answers of a tenth of a cent.
- **No room is not "busy".** An asker that does not wait in the line and finds no room for a minute is told so and is asked again later, as when a provider is busy; but the provider said nothing, so the account is not closed for it, and its ticket says "no_room". A question that waits and that nobody looked after for ten minutes (the process that asked was restarted) is closed as lost, and a question that is out holds its place for three times what it may take and a minute, not for ever.
- **The page "Calls"** shows an API key's lane with its width, the models that have their own, and "Closed until" with the provider's words while it is closed.

**Read on live after the deploy (image 34551c30, migration 0114), nothing pressed.** The four accounts with an API key (Anthropic, OpenAI, OpenRouter, Google) each show a lane four wide, the two subscriptions two; no model has a lane of its own, no lane is closed, nothing is out or waits. The pages Calls and Accounts answer without an error. No run asked an API account since, so the lanes have not carried a real call yet: the two runs of Falcone that are held are held for review tokens, and ask subscriptions.

**Not as planned, and what is left.**

- A subscription "that says until when it is limited" already closed its account for the steps in sandboxes (the launcher gives no step a limited account until that time); that is unchanged. What is new is the API side, and that the refused call goes first.
- A question that is out or waits still holds its share of the project's review tokens from the moment it is prepared, and a run now has up to a lane's width of them out: that is L4's, where tokens are held at sending.
- The reviews that keep a claim of their own (Connections, the planning reviews, the evidence review) ask through the same lanes, so they are counted and wait their turn, but they do not yet wait for as long as a run does: a minute, then they are asked again. That too is lifted in L4. (Done in L4 for Connections and the planning reviews; see there for the evidence review.)

### L4. Tokens, limits and time

- **Tokens are held when a call is sent, not when it joins.** Today a question holds its share of the project's review tokens from the moment it is prepared. In a line, a hundred waiting calls would hold what they do not use and stop the project at its limit for nothing.
- **A run at a limit leaves the line:** of tokens, of dollars, or stopped by the administrator. What it has out comes back and is counted; what waits is taken away, and is asked again when the run is resumed.
- **How long.** Every run that waits says how many calls are in front of it and about how long that is, from how long calls of that lane take. A run of Organize or Coverage says when it is expected to end.
- **Emptying the line.** One switch: nothing new is sent, what is out comes back. It is what a deployment needs, and replaces looking by hand whether a run is asking.

Done when: a project at its token limit with fifty calls waiting is held with what the rest needs, not for the calls that wait; "about how long" is within a third of what it then took; a deployment made with the switch loses no call.

**L4 as built (1 December 2026).**

- **Tokens are held when a call is sent** (migration 0115). A question is admitted while its project has room for it, joins the line holding nothing, and takes its share of the project's review tokens in the same step in which it is sent: for a question to an API account when its turn comes in the lane, for a question to a subscription when its step is given an account. What it holds is on its ticket, and whoever asked counts it against what the call used when it is back, in one step with the project's row. A call that is sent back as busy waits again and holds nothing; one that was never worked on (refused key, no room, taken away) gives its hold back at once.
- **A call that does not fit beside those that are out waits for them.** What the calls that are out hold comes back, most of it unused, so a call that would fit without them is not refused: it looks again when one is back. The project is held only when the next call would not fit even alone. Until now the first call that did not fit beside the others put the whole project on hold. Tested: fifty calls of one project in a lane 2 wide, the limit set for two out at once while ten answers were counted. The calls that wait hold nothing and the project is not held for them; exactly as many are sent as fit one at a time (the number is worked out from the limit, 23), and the other twenty-seven are refused with what is short, never having been sent. On PostgreSQL, forty calls from forty threads without the lock of one process: 21 sent as the limit allows, 19 refused, at no moment more used and held than the limit.
- **A run at a limit leaves the line.** When its turn comes and its project has no room, a run's question is not sent: the run is held with what the rest of it needs ("The rest of this run, N not asked about, is expected to use about …"), as it was when a question was not admitted. Whatever stops a run (a limit of tokens or dollars, pause, hold, end), what it has waiting is taken out of the line within one pass and is asked again when the run is resumed: the records stay queued, they are not marked failed. What it has out comes back and is counted. A question to a subscription that waits is stopped before a sandbox starts for it.
- **How long.** Of every run that has questions waiting: how many calls go before the first of them, and about how long that is, from how wide the lane is, what is out, and how long a call there took lately (the middle one of its last calls, within a day). It is said on the page "Calls" for each run in the line, and on the run itself wherever it is shown; on Organize and Coverage with the part that is asking. A run that asks also says when it is expected to be through, from how fast its last forty calls came back in the time it had one in the line or out; time it stood still does not count. Tested against a clock: a run with eight calls of another run before it said a wait within a third of what it then took, and a run asked when eight of twenty records were answered said an end within a third of what it then took.
- **Emptying the line:** one switch on the page "Calls". While it is on, no call is sent to any model: not a question, not a step in a sandbox, not the supervisor's own turn. What is out comes back and is counted, what waits keeps its place and holds nothing, and runs put nothing new into the line. The page says how many are still out and, at none, that a deployment loses no call now. Let go, the line goes on by itself.
- **A deployment loses no call.** When the console starts, a question an earlier process had claimed and never sent is asked again at once, instead of being taken for lost after eight minutes and marked failed. One that was out when the process ended is still taken for lost, as before: with the line emptied there is none. Tested: two questions of a run waiting, the line emptied, the process gone and a new one started; both are asked again and the run ends with every record answered, none failed, none uncounted.
- **The other reviews wait their turn.** Connections, the planning reviews and the plans of Epics now wait in the line for as long as their turn takes, instead of ten minutes for a subscription and one for an API account. Each of the automatic reviews has a loop of its own, so one that waits keeps none of the others, and not the supervisor's own question, from going on.
- **Tidying.** Once a minute the console closes what nobody is behind any more (a step that ended without its ticket, a question that never came back, one nobody looked after), and gives back what such a call held fifteen minutes after it ended.

**Read on live after the deploy (image 692f9116, migration 0115), nothing pressed.** The line is not being emptied; nothing is out and nothing waits; the six lanes are as they were. The switch is shown on "Calls" and was not pressed. The two runs of Falcone that are held say nothing of the line, as a run that does not ask should. No call was made since, so tokens held at sending have not been seen with a real call yet.

One thing was found that is older than this phase: Falcone's review tokens count 256,931 as held although no call is out and nothing waits. They are what calls held whose end nobody could tell (a request that went out and was never heard of again keeps what it held, on purpose), and possibly what the evidence review holds. Nothing gives them back by itself; they leave Falcone 63,332 tokens of room instead of 320,263. Whether to give them back is the administrator's to say.

**What no call holds, given back at the administrator's word (1 December 2026, asked for after this was found).** Under Reviews, Settings, the review token budget now says who holds what is counted as held: the calls that are out or just came back, the evidence review, a question from before tokens were held at sending, and nobody. Where something is held by nobody, the card says how much and why, and "Give them back" returns exactly the number that was shown; if it changed meanwhile, nothing is done. What calls that are out hold is not touched. A project that was on hold for what was short goes on where the room is enough again; its runs are resumed by the administrator, as after the limit is raised.

**Deployments are made with the switch (the administrator's word, 1 December 2026).** The first one was the deployment of the give-back itself (image f054819e): the line was emptied from the console, the page said nothing was out, the platform was deployed, and the line was let go again. Nothing was out or waiting at the time, so it showed that the switch works on live, not yet that a waiting call survives a deployment there. The switch covers calls to models; whether a run is working in a sandbox on a step that calls no model (an install, the tests) is still read beside it before a deployment.

**Read on live after that deployment, nothing pressed but the switch.** Falcone's card says 256,931 tokens are held by no call, all of them: none by a call that is out, none by the evidence review. "Give them back" is the administrator's to press; it would leave Falcone 320,263 tokens of room, more than the 16,542 it is on hold for.

**Not as planned, and what is left.**

- The evidence review keeps its own holding: it reserves when it prepares a call, as before, and waits a minute at most for room and ten for a subscription. It counts what it holds apart from the other reviews, with its own release by the administrator, and moving that to the tickets is a change of its own.
- The check whether issues are covered, where it runs for a planning review or for the import of a repository, is asked through the line and holds at sending, but does not wait for as long as its turn takes: it is also asked from the console's pages, where nobody can wait that long.
- "When it is expected to end" is of the part of an Organize or Coverage run that is asking now, not of the whole run: how much the later parts will ask is not known before they begin.
- A model's own lane (L3) is not in "about how long": a call that waits for its model's lane may wait longer than is said.
- Nothing presses the switch by itself. A deployment is made by whoever makes it, who presses it before and lets go after; with the switch the question "is anything out" has one answer on one page.

### L5. Seen, steered, and nothing beside it

- **The page "Calls" in full:** every lane with its width, what is out, what waits by run and class, when it was last told to wait and until when; widening or narrowing a lane, closing one, in place.
- **On every run:** where it stands in the line.
- **The supervisor reads the line** as part of what it sees of a run (Q6), and may move a run forward or hold it within the bounds the administrator sets (Q7).
- **Told when a lane stands still:** a call out for longer than calls of that lane take, a lane closed for more than an hour, a line that only grows.
- **What goes:** each caller's own waiting for a busy provider, the run's own count of questions out, the seven minutes a question waits for an account. One mechanism is left.

Done when: nothing in the code asks a model without a ticket (a test fails if something does), and the page says of every call that is out who it is for.

**L5 as built (4 December 2026).**

- **Told when a lane stands still.** Four things are looked for, by the page and once a minute for the inbox and the chat: a call that is out for four times as long as calls of its lane take (the middle one of the lane's last calls within a day; never before twenty minutes; two hours where the lane has no history); a lane that is closed for more than another hour, with the provider's words; calls that wait for an account while none was sent for twenty minutes (and the same for calls that wait for any account of a provider and get none); and the line itself, emptied more than an hour ago and not let go. What waits for a closed lane, or while the line is emptied, is said once, as that. Each is an entry of the inbox ("Stands still", with the lane's name), is told by the chat channel once for each time it happens, and stands at the top of the page "Calls" with the run it is for.
- **The page "Calls":** each lane says which runs have calls out of it or waiting for it, by the class of their turn, with a way to the run; why a lane is closed is said with the provider's own words. A lane is **widened and narrowed** where it stands (one step at a time: the sandboxes of a subscription up to 8, the questions of an API key up to 64), and **closed and opened**: closing asks first and says what happens to what is out and to what waits. These are the account's own settings, the same as under Accounts; nothing new is kept.
- **On every run:** its page says how many of its calls are out and wait, for which account and model and since when, how many calls go before the first of its own and about how long that is, and whether the line is being emptied. The run is put in front, held and let go **from its own page**, as from "Calls".
- **No ticket, no call.** Until now a ticket was a record and never a condition: a call whose ticket could not be written was sent all the same, and a line that could not be read let everything through. Now a question whose ticket cannot be written is not sent and is asked again later; one whose ticket is gone is not sent; where the line cannot be read the call waits and looks again in five seconds; and a step whose ticket cannot be written is given no account on that pass. The ticket of a step says "out" before the step has the account.
- **Who asks is said by every asker.** The trial of a provider's cache was the last that did not say who it was; its calls are now named and go with what the administrator waits for.
- **One place says how long who waits.** The numbers the model client, the subscriptions' client and the runs of Organize and Coverage each kept (a minute for an API account, ten for a subscription, fifteen for a closed lane, a minute after "ask later") are the line's own now (`calls.patience` and three constants beside it). Nothing changed in how long anything waits; no asker has a number of its own left.
- **A test fails if anything asks a model another way.** It reads the code: the three functions that send a question to a provider are called from one method of the model client only; that method is reached only by the one that wrote the ticket and waited for its turn; a batch is handed over only where a batch is recorded; no module outside the model client imports a provider's protocol or its library, and none outside it, the gateway and the list of hosts a sandbox may reach names a provider's address. And it tries it: a question and a step whose ticket cannot be written are not sent.

**Not as planned, and what is left.**

- **A run still counts how many of its questions it puts into the line** (as many as its provider's lanes take at once, eight at most): it reads the lanes' own widths and has no number of its own, and the line decides whose turn it is. Putting hundreds of waiting calls of one run into the line at once would make each of them look every second whether it is its turn.
- **A batch is not a ticket.** It is a record of its own, with the run that asked, and takes no place in a lane: it is with the provider for up to a day. The test holds it to the one place where batches are recorded.
- **The evidence review keeps its own holding of tokens** (see L4): moving that to the tickets is still a change of its own.
- **The supervisor reading the line and moving a run** is Q6 and Q7, below.
- "When it was last told to wait and until when" is said for a lane that is closed now; a lane that was closed and is open again does not say when it last was.

**Tried before the deploy.** Eleven tests of the new parts: a lane that works as usual says nothing; a call out for 45 minutes where calls take ten; calls that wait while the account is paused, and one that was sent five minutes ago; a lane closed for five hours and for twenty minutes; the line emptied for three hours; the inbox entry, told once by the chat; the reading of the code; a question and a step without a ticket.

**On live (4 December 2026).** Deployed with the line emptied and no sandbox at work. Read without pressing anything: the page of calls shows the seven lanes with their width and the controls to widen, narrow and close a lane, and who waits in each (nobody, at the reading); nothing stood still, so the section "Standing still" was not shown and the inbox held no entry for a lane; a run's page gives its place in the line (shown for a run that is under way, or that has calls out or a mark; three ended runs had none). The eight pods ran the new image.

## Order, and what each phase needs from the administrator

| Phase | Needs before it starts | Spends |
| --- | --- | --- |
| Q0 | The first project: Falcone | Nothing |
| Q1 | Nothing: the defaults stand | The trial of the classifier on tagged issues: a few thousand tokens an issue, within the project's review limit |
| Q2 | A token for the platform that reads `falcone-staging` in Argo CD, and a test user on staging (open decision 3). The application and its addresses are known | One agent step a bug |
| Q3 | Which decision model and which third model, under Reviews, Settings | The comparison on closed bugs with a known fix |
| Q4 | Open decision 1 | The repair rounds of real pull requests |
| Q5 | Open decisions 3 and 4: the token may sync, and how a merge reaches the chart | Nothing beyond the runs |
| Q6 | The switch "The supervisor follows every run" (off until they turn it on), and the limit of supervisor turns an hour | The supervisor's turns |
| Q7 | The project's switch "The supervisor may change which steps a run takes" (off until they turn it on); every change beyond what a flow gives, in the inbox | Nothing beyond the runs |
| Q8 | Nothing | The downloads of what is added to a run; no model is asked |
| L0 | Nothing | Nothing |
| L1 | Nothing | Nothing: the same calls, in order |
| L2 | Nothing | Nothing |
| L3 | Which models get a lane of their own | Nothing |
| L4 | Nothing | Nothing |
| L5 | The bounds of what the supervisor may move in the line | Nothing |

**The order, with the line in it:** Q0 (done), then L0, L1 and L2, then Q1 and Q2, then L3 and L4, then Q3 to Q5, then L5 with Q6, then Q7.

- L0 to L2 come first because Q1's trial of the classifier and everything after it asks subscriptions, and Falcone's runs of Organize and Coverage wait to be resumed into the same accounts.
- L3 and L4 come before Q3, whose comparison on closed bugs is many calls to API models and is where tokens held by waiting calls would stop a project.
- L5 goes with Q6 because the supervisor's view of a run and its view of the line are one view.

Q1 can be built while the access for Q2 is being arranged. Q3 does not depend on Q2 and can be tried in the Lab at once. Q6 and Q7 depend on nothing in Q2 to Q5 and can be brought forward; they are last because they are worth most once the flow they watch is the new one.

## Decisions

**Answered by the administrator on 30 November 2026.**

- **The first project is Falcone.**
- **"The user must investigate the failure" means the flow:** a red check is read and repaired by the flow, also where it is not the change's.
- **Staging is the cluster this platform is installed in.** There is no production environment and nobody uses what is installed: everything is staging. For Falcone that is the Argo CD application `falcone-staging` (namespace `in-falcone-staging`), deployed from `gntik-ai/falcone-charts` and synced by hand. Nothing is lost if staging is disturbed for a while; a reproduction may write to it.
- **The supervisor's role during a run is not "the judge".** The judge exists already: the second model of the Reviews. What is meant is the one that stands above a run, sees all of it and has the control: it can change what happens where that is needed. The plan calls this **the supervisor's oversight**, and the console says "the supervisor" for who did something to a run.

**Not answered, and built with the default named above** (each a setting of the project that can be turned): the pull request at the checker's approval is off until switched on; a queue the supervisor makes is not started by it; the labels of a classification go to GitHub in a batch the administrator approves; merging waits for the administrator.

**Still open.**

1. **A red check that is not the change's:** repaired in the same pull request (assumed) or in one of its own. *Built as assumed in Q4 (4 December 2026): the same pull request, in a commit of its own that says so.*
2. **A bug that is "New":** may the supervisor queue it, with showing it on staging as what confirms it? Falcone's 7 open bugs are all New, and a queue of bugs takes confirmed ones today. Assumed: yes, from Q2 on; its severity stays the administrator's.
3. **The platform's own access to Argo CD** for `falcone-staging`: a token that reads that application and may sync it. Needed for Q2 (reading) and Q5 (syncing). *Reading is by the administrator's sign-in to Argo CD, kept sealed since Q2. Synchronizing is built in Q5 as a setting of the project, off, set with the password: it stays the administrator's to turn on for Falcone.*
4. **How a merge in `gntik-ai/falcone` reaches the chart:** who builds the image and who writes its tag to `falcone-charts`. If nothing does today, Q5 has to, and that is a write to a second repository. *Settled from the charts' repository (4 December 2026), read and not changed: `release-images` publishes an image tagged `sha-<commit>` for every commit of `gntik-ai/falcone`; argocd-image-updater writes each new tag to `charts/in-falcone/values/staging-argocd.yaml` in `falcone-charts` ("build: automatic update of falcone-staging"); the application `falcone-staging` follows `main` and is not synchronized by itself. So the platform writes nothing to a second repository; only the synchronization remains, which is the setting of decision 3.*

**For the line, answered on 30 November 2026.**

- **A subscription's lane** takes the account's "Sandboxes at once": 2 for a new account, and 1 is set on the account where 2 proves too many.
- **API accounts** are in the line too, 4 at once unless set otherwise.
- **The classes**, the higher first: what the administrator waits for, work on items, runs the administrator started, what runs by itself.

## Not in this plan

- The other flows (audit, discover, code clean, the application audits) and the supervisor's other roles: the review of Q0 covers them, the changes come after.
- A production environment. Staging only.
- Rolling a deployment back.
- Checking an enhancement on staging after it is deployed.
- A queue type beyond the two.
