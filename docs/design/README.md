# Plans, and what waits

The plans of the platform, each in its own document with its phases, and the queue of phases that are not built. A phase starts at the administrator's word ("go next S0").

Last brought up to date: 29 November 2026.

## The queue

In the order they would be taken, unless you say otherwise.

| Phase | Plan | What | Where it stands |
| --- | --- | --- | --- |
| C1 | [inkling-models.md](inkling-models.md) | The arrangement a model that writes code is asked in: a wrong shape asked for again, the shape held, the upstream named, the quick check knows `node --test`, room for reasoning | Done. Its trial ended for a reason of the code: no answer of the wrong shape in 118 questions; the reviewer asked for changes 8 times and the step limit was reached ($1.40) |
| C2 | [inkling-models.md](inkling-models.md) | Inkling as an agent with tools, through OpenRouter | Done. In its trial the reviewer passed Inkling's change in the first round ($0.09); the run was stopped by the scan for secrets, and nothing was published |
| C3 | [inkling-models.md](inkling-models.md) | A trial of Inkling on more than one delivered item | Waits for delivered items: Deliver issue has past runs of one item only. Nothing more has to be built for it |
| S0 | [replaced-services.md](replaced-services.md) | The services of a project, and saying on a connection that a project replaces one. What that touches, counted without a model | Done; on live |
| S0+ | [replaced-services.md](replaced-services.md) | The list of services is read from the files that deploy the project (Helm charts, Compose, Kustomize), in its own repository or one named after it; not typed in | Done; on live. falcone has 19 services from `gntik-ai/falcone-charts`, Knative among them |
| S1 | [replaced-services.md](replaced-services.md) | The guard: work on a service that is being replaced is marked and held | Done; on live |
| S2 | [replaced-services.md](replaced-services.md) | Sorting every touched record into what it is to the old service; tagging what belongs to the new one | Done; on live. A run waits for your word |
| S3 | [replaced-services.md](replaced-services.md) | Carrying it out by approved batches: closing, rewriting, proposing in the new project, labels | Done; on live. Waits for marked records |
| S4 | [replaced-services.md](replaced-services.md) | The migration plan: what the old service does, what covers each capability, a readiness number, and proposals for what is missing | Done; on live. Its two runs wait for your word |
| S5 | [replaced-services.md](replaced-services.md) | Following a replacement: the card, the digest, arrivals, tests and documentation | Done; on live |
| S6 | [replaced-services.md](replaced-services.md) | Cut-over and retirement, proven by a search of the repository; taking a replacement back | Done; on live. A service replaced inside one project is left out, with the reason |

All of S0 to S6 is on live. falcone's list of services is read from its charts by itself; a replacement begins when you say, on the connection, that falcone-serverless replaces Knative. Nothing is held before you move the replacement to "migrating".

## Reviews asked of a subscription (29 November 2026)

Asked by the administrator: the runs in Connections ask the OpenAI and Claude APIs, and it should be possible to use the subscriptions too.

**What is built.** The model that answers, judges, is asked third or writes (Reviews, Settings) can now be one a signed-in subscription's client takes, beside the models of the API accounts. Those settings are what every run in Connections asks (the plan of a connection, the sorting, the rewriting, what a service does, what covers it), and every other review as well.

- **A question to a subscription is a run of one step in a sandbox** (`sandbox/question.py`, kind `question`). The sandbox holds the client of a signed-in subscription and nothing else: no repository, and for Claude no tool at all. The client is given the question; what it finally says is the answer. It is the way the supervisor's turns work.
- **The answer is held to the same shape** as an API's, and what does not have it is not used. It is asked once: a sandbox for every asking is too slow to ask again for a wrong shape; the next run asks the record again.
- **It costs nothing a question.** Estimates say $0.00 for a subscription, and the tokens its client reports are counted toward the project's review tokens.
- **It is slow.** A sandbox starts for each question: about a minute, against a few seconds for an API. So that it does not hold up other reviews, a run that asks a subscription is asked in the background: its run stays claimed and the others go on.
- **The rule of two makers stands.** A Claude subscription counts as Anthropic's and a ChatGPT subscription as OpenAI's, like their APIs: one can answer and the other judge, and a project's texts go to a subscription only where its maker is allowed.
- **Such runs are no work on a project**: they are not listed among the runs, and each is dropped once its answer is taken.

**What it does not do.**

- **Flows are not changed.** Their agent steps already run on subscriptions; their "ask a model" steps still take API accounts.
- **No batch.** Batches are an API's; a subscription is asked one question at a time.
- **ChatGPT's client keeps its tools** in its sandbox (there is no switch for them); the sandbox is the boundary, as for every agent step.
- **Not tried on live with a real question**: that needs a subscription to be chosen in a project's settings, which is the administrator's.

**Read on live (29 November 2026).** Reviews, Settings of every project now offers thirteen models of the two subscriptions beside the 313 of the API accounts: fable, opus, sonnet and haiku of the Claude subscription, and nine of the ChatGPT subscription. Nothing was chosen: falcone still answers with gpt-5.6-luna and judges with claude-haiku-5-5, both by API. The account "claude one" is ready; "codex one" has not been tried since it was signed in, and should be tried on the Accounts page before a review relies on it.

## A connection's list: pages in place, and everything accepted at one word (30 November 2026)

Reported by the administrator on the list "Every link and proposal of this connection" of falcone and falcone-serverless (some 1,200 lines): turning a page reloaded the whole page, so that the list closed and had to be scrolled to and opened again; and there was no way to accept everything at once.

**Pages.** The page was never reloaded by the browser: the console threw away what it showed of the connection while the next page of the list was fetched, and drew it all again, closed. It now keeps what it shows and changes only the list. The list stays open, is dimmed while the next page comes, and its top is brought into view when the page was turned from under it. The filter by decision does the same.

**Accept all pending.** One button beside the filter, for everything that waits on every page (`connections.accept_all`, `POST …/connections/{key}/findings/approve-all`). Before it does anything it says how many are links, how many propose a new record and how many change a text.

- **Each is checked as when it is accepted alone.** What changed since it was proposed is left waiting and counted, and so is a second change to a text the same word has just rewritten.
- **What is in doubt is left out unless asked for.** Where a judge was asked and did not suggest the same, the line stays first in the list; a tick in the question takes those too.
- **It reaches as far as what was counted.** What arrives or changes after the count the administrator saw waits for the next word.
- **Nothing reaches GitHub by it.** A link is recorded; a changed text is written to the record here; a proposed record goes to the planning tables of the project it is for, where it still waits for approval.
- **What a run of the plan found can be undone** from the plan's lists for 30 days, as when accepted one by one.

"Connect all issue links" stays beside it, for the links of Issues alone.

**The heading says how many wait.** The number in the heading is every line the connection has had, decided or not. It now also says how many of them wait for the administrator, which is what the button takes.

**A page is read, not the list.** The server read every line of the connection for each page, and again every four seconds while the page was open: on live, 0.6 to 1.6 seconds a page for 1,215 lines. It now reads the 25 that are shown and what waits.

**Not built.** No "dismiss all", which was not asked for.

**Read on live (30 November 2026), nothing pressed.** The connection of falcone and falcone-serverless has 1,215 lines in 49 pages: 866 approved, 284 outdated and 65 waiting (28 links, 37 proposals of a new record and 8 changes to a text when first counted, 73 in all; the number fell while it was read, as lines were being decided). None is in doubt. Three pages were turned: the list stayed open, the browser loaded no document, and the top of the list was brought into view. The question of "Accept all pending" was read and closed with "Not now"; no change was sent.

**Read on live after the second deploy (30 November 2026, image 5f91042d), nothing pressed.** The connection had grown to 1,652 lines in 67 pages: 1,167 approved, 244 outdated and 241 waiting, which the heading now says ("1652, of which 241 wait for you"). A page takes 0.25 to 0.5 seconds; the first of a visit about a second. Of the 241 that wait, 231 are in doubt: the judge of the run, asked the same without seeing the answer, made 10 of the suggestions too. The question of "Accept all pending" therefore offers "Accept 10" until the box for those in doubt is ticked. What the judge suggested instead is not kept, so it cannot be told from the records whether it answered little or otherwise.

## Work a model holds done that no closed record shows (30 November 2026)

**What happened on live.** A run of Organize, User Stories and Issues, of falcone stopped itself while writing Issues for User Stories that have none, at 20 of 225: "3 calls in a row failed, the last with: It said the work is done and named no closed record." The model had answered; the platform threw the answer away as unusable, counted it as a failed call, and after three in a row held the run as it does when an account cannot be asked.

**Why the answer was given.** The rule is that only closed work shows that something is done: a "done" must name a closed Issue (for an Epic, a closed User Story) among the records shown. A project whose product was built before its Issues were kept has User Stories whose documents describe them as existing and no closed Issue that did them. For such a Story the model had no answer that fitted, said "done", and named a document or nothing.

**What it is now.** The rule stays. A "done" that names no closed record is kept as "could not tell", with the sentence "It held the work to be done already, and named no closed record that shows it." in front of the model's own reason. It is a case before the administrator, in the group that is kept open together and never closed so; no second model is asked about it, as for every answer that cannot tell; and the run goes on. The model is also told so in the question: a document says what is meant, not that it was done, and where it holds the work done and no closed record did it, it answers that it cannot tell and says why.

**What stays as it was.** Three calls in a row that fail still hold a run: an account that cannot be asked, an answer in no shape that can be read. An answer that names no record at all for what it writes is still thrown away.

**Not done on live.** The held run was not resumed: that is the administrator's word. The three answers that were thrown away stand as failed and are asked again by the next run.

## A run held for tokens says what the rest of it needs (30 November 2026)

**What it said.** "The project's review tokens are used up. Raise the limit by at least 16,542 tokens." The number was what the next question holds while it is asked, not what was short, and it said nothing of the rest of the run: the limit was raised by it, one question was asked, and the run was held again. A question holds far more than it uses (its whole text in bytes and the longest answer it may give), so the number was no measure of the run either.

**What it says now.** How many tokens are left, what the next question holds, and by how much the limit is short for it. For a run, it adds what its remaining records are expected to use, at what each record used so far (or, where none was answered yet, at most what a question holds), and by about how much to raise the limit to ask them all. Where the run's own limit of tokens comes first, it says that the run stops there and is run again for the rest. A connection's run, which said only that the tokens are used up, carries the same wording.

**On live.** The coverage run of falcone was held at 190 of 2,003 with 148,718 tokens used: about 780 a record, so about 1.5 million for the rest, against a run limit of 1,000,000.

## What a connection's judge agreed with, and what it suggested instead (30 November 2026)

**What was seen.** Of 241 lines that waited on falcone and falcone-serverless, 231 were in doubt: the judge, asked the same without seeing the answer, had not made them too. That read as a judge that agrees with almost nothing.

**What it was.** A link both models make is recorded without the administrator. So what waits is what is left. Counted over every line a judge was asked about: 300 of 454 links were made by both (66%), 11 of 85 changes to a text (13%) and 1 of 43 new records (2%). The judge works as measured for links. For a change to a text or a new record, two models asked separately seldom propose the same thing, whatever its worth: there "in doubt" says little.

**What the list says now.** Above the list: how often the judge made a suggestion too, by links, changes to a text and new records, and that the links both made were recorded already. On a line the judge did not make: what it suggested for the same record instead (a link to another record, a change, a new record, by title), or that it suggested nothing for it. Lines written before this say only that it did not suggest them.

**Not built: a check of what was written.** For new records and changes to a text the fitting second look is the one Organize uses for what it writes: the judge is shown the suggestion and the records and says whether they support it. It costs one more call of the judge for each batch that has such suggestions (with a subscription, about a minute and the batch's tokens again). That is a change to what a run spends, and waits for the administrator's word.

## Several questions to a subscription at once (30 November 2026)

**What it was.** A run had one question out at a time. A subscription answers in a sandbox, which takes about a minute, and with a judge every record is asked about twice: a run of 2,000 records took more than a day. Several runs were already asked side by side; one run was not.

**What it is.** The question that is out is kept with the record it asks about (migration 0107), not with the run. A run with nothing out may always ask, as before. A run that has a question out may put another only to a subscription, and only while the questions out to that subscription from all runs are fewer than its accounts allow sandboxes at once: the number set on each account under Accounts ("Sandboxes at once", 2 unless changed), counted over the accounts that are signed in, not paused and not refused for now, and never more than 8. Runs with nothing out come first, so what room there is beyond one question a run is shared. A model of an API account was asked one question at a time until 1 December 2026; see "The lanes of API accounts" below.

**What stays true.** Every question holds its tokens until it reports what it used. A run at its limit of tokens or dollars waits for what it has out and stops then. A run that is ended with questions out counts what they used when they come back and keeps no answer of them. A question that never comes back is given up after eight minutes: what it held goes back, and its record is asked again when the run is resumed. The page of a run says how many questions are out.

**What limits it besides.** The sandboxes of the cluster: 6 pods at once by its quota, shared with the runs that deliver work. With one account of each subscription at 2 sandboxes, a run that answers with one and judges with the other has up to four questions out, where it had one.

**Read on live after the deploy (30 November 2026, image 9457387d, migration 0107), nothing pressed.** The list of falcone and falcone-serverless says: "haiku, asked the same without seeing the answers, made 300 of 454 links, 11 of 85 changes to a text and 1 of 43 new records too." The lines that wait were written before and say only that the judge did not suggest them. The pages of the runs answer and show no question out. The two held runs of falcone still carry what was written when they were held; the new wording of a hold, and several questions out at once, show when a run asks again, which is the administrator's to start.

## Bug or enhancement, where no tag says so (1 December 2026)

A queue holds one type of work, so an issue needs a type before it can be queued. A tag decides first: the administrator's word, the type on GitHub, a label, the title (`dashboard/issue_types.py`). Then the plan: a bug belongs to no User Story, so an issue under one that no tag calls a bug is an enhancement (`said()` answers `("enhancement", "user story")`), with no model asked. For the open issues that neither says, `dashboard/issue_typing.py` adds two kinds of run to the run engine (`parent_choice.py`), shown on the card "Bug or enhancement" of a project's Queue page.

- **`issue_type`.** One model answers bug, enhancement or cannot tell, with a passage of the issue; the judge of another maker answers the same unseen. An answer both give from a passage that is in the issue is kept as the issue's type, said by "two models", only while the trial says the two can be trusted. Everything else waits for the administrator, who says the type, sets the answer aside, or keeps at one word all the answers the two agree on.
- **`issue_type_trial`.** The same question about issues that carry a tag, with the tag hidden (type labels left out, the title's marker taken off): up to 120, the same ones every time. Trusted when at least 40 agreed answers were compared with their tag and no more were wrong than the project's accepted error for what adds and can be undone.
- **Labels.** A type two models gave writes nothing to GitHub. `type_by` is `models` until the administrator approves the batch, then `models_labelled`; approving enqueues the same "label" action a type said by the administrator does.
- **Told** in Reviews, Needs you: answers that wait, labels not approved.

Routes: `GET /api/dashboard/projects/{name}/issue-types`, and `POST` to `…/runs` and `…/control` (with `trial`), `…/agreed`, `…/labels`, `…/{issue}`.

## The written cases of the supervisor (1 December 2026)

A version of the supervisor's definition that changes the prompt, a skill or a tool is tried before it is in force (`supervisor/cases.py`).

- **A case** (`CASES`) is a request and a check. It runs as a run of kind `supervisor_case`: the flow `SupervisorCase` (`supervisor/turn.py`) is a turn that is given the case's request instead of the conversation.
- **A made-up project.** For a case's turn the tool service (`supervisor/service.py`, `World`) builds an in-memory SQLite database with the schema, seeds it (`cases.seed`) and serves the turn's tools from a toolbox bound to it. After each call it writes `cases.trace` (calls and outcomes, queues, runs started, types confirmed) into the real run's data.
- **The verdict** is `Case.check(trace, reply)`: plain code. `Cases.settle`, called on each pass of the launcher, says of each ended case whether it passed and of each version whose cases are all in whether it is in force.
- **A version's state** (`supervisor_definitions.state`, migration 0112): not set or `in_force`, `trying`, `failed`, `aside`. What answers is the highest version that is in force (`Definitions.current`); the settings page goes on from the newest that is not set aside (`Definitions.newest`).

Routes: `POST /api/dashboard/supervisor/cases` (`again`, `aside`) and `POST /api/dashboard/supervisor/cases/force` (with the password); `GET /api/dashboard/supervisor/settings` carries `in_force` and `cases`.

## A project's staging, read from Argo CD (1 December 2026)

- **`argo.py`**: `ArgoCD(server, username, password)` signs in (`POST /api/v1/session`) and reads one application (`GET /api/v1/applications/{name}`); nothing else. `installed(application, repository)` turns the answer into what is kept; `said(found)` is the one line for a bug's "Seen in".
- **`dashboard/staging.py`**, `Staging(sessions, key)`: `connect` / `disconnect` (table `argo_connections`, password sealed by `models/sealing.py` with the row's id), `name(project, application)`, `read(project)` (raises `StagingUnknown` with the reason, which the environment keeps too), `shown(project)`, `seen(project, item, found)`. The console sets its key from the model service's sealing key; the launcher builds its own for the engine (`Services.staging`).
- **`project_environments`** (migration 0113): project, `staging`, the application's name, `state` (never, read, failed), `detail`, `read_at`, `installed`. The addresses and the test identity stay with the project's application.
- **Task `staging.version`** (`engine/bench_tasks.py`, `StagingVersion`): carried out in the run's workbench with a job that does nothing; the reading happens in `conclude`, on the platform.

Routes: `GET` and `POST /api/dashboard/projects/{name}/staging`, `POST …/staging/read`, `POST /api/dashboard/argo`, `POST /api/dashboard/argo/forget`.

**Whether a bug shows there** (`engine/reproduction.py`, task `staging.reproduce` in `engine/tasks.py`, prompt `staging_reproducer`).

- The step's job: clear the script's folder, the agent (a reader: what it changes in the checkout is reset), then two commands `again 1` and `again 2` that run the script the agent left at `/workspace/.run/staging/reproduce.cjs`, and one that hands the script back.
- `reproduction.judged(said, runs)` is the verdict, from the two runs' last lines and exit codes; the agent's own answer only tells "does not show" from "cannot tell" when both runs show nothing.
- The task has the catalogue flag `staging` (not `application`): a flow that has it starts for a project with no application address too, and the run carries the application only where one is set (`traits()["stages"]`).
- `Staging.confirm` sets `bug_records.confirmed_at` when the bug shows; `bug_section.why_no_fix(…, confirms)` lets a new bug start where `_engine(...)["confirms"]`; `fix_of` and `triage_of` read `run.data["reproduction"]` for the standings `cannot_reproduce` and `needs_report`.

## The lanes of API accounts (1 December 2026)

**What it is for.** An API takes calls side by side, and until now every run asked an API account one question at a time. And when a provider said it was busy, every caller waited and asked again for itself: each asking one more call to a provider that had asked for fewer.

**What it is.** An account with an API key is a lane, like a subscription's account (migration 0114):

- It takes **four questions at once** unless it is given its own number under Accounts, Change, "Questions at once".
- **A model can have a lane of its own,** narrower than the account's: "Models with a lane of their own", one model per line with how many calls at once ("model-name 1" is that model, one at a time). It holds for questions and for agents in sandboxes, on API keys and subscriptions.
- **A provider that says it is busy closes the lane** for as long as it asked. Nothing is sent meanwhile; the call that was refused goes first when the time is over, and when it is answered the rest follow. A run waits and goes on by itself; it is no longer paused for the administrator because its account rested.
- **A run puts its questions side by side,** as many as the lanes take, and each of its models (answer, judge, third) waits in its own lane.
- **Limits in dollars hold as before:** what is out is counted at twice the run's average so far, and a run asks one at a time until its first answer is paid.

The page "Calls" shows each lane's width, the models with their own, and when a lane is closed and why. The plan and what was tested are in `supervisor-queues-and-bug-flow.md`, "L3 as built".

## Tokens, limits and time in the line of calls (1 December 2026)

**What it is for.** A question held its share of the project's review tokens from the moment it was prepared. With calls waiting their turn in a line, the calls that wait would hold what they do not use and stop a project at its limit for nothing. And before a deployment somebody had to look by hand whether a run was asking.

**What it is.**

- **A call holds when it is sent,** not while it waits (migration 0115). One that does not fit beside the calls that are out waits for them; the project is held only when the next call would not fit even alone.
- **A run that stops leaves the line:** what it has waiting is taken away and asked again when it is resumed, not marked failed; what it has out comes back and is counted.
- **How long:** a run that waits says how many calls go before it and about how long that is; a run that asks says when it is expected to be through. On "Calls" and on the run.
- **One switch, on "Calls": "Empty the line".** Nothing new is sent, to any model, for any project; what is out comes back. When the page says nothing is out, a deployment loses no call: what waited is asked again when the platform is back. "Let the line go again" afterwards.
- **Connections and the planning reviews wait their turn** for as long as it takes, each automatic review in a loop of its own.

Left as it was: the evidence review holds when it prepares a call. The plan, what was tested and what is not as planned are in `supervisor-queues-and-bug-flow.md`, "L4 as built".

## How closed bugs were fixed, and where a bug is looked for (1 December 2026)

**What it is for.** An agent that fixes a bug started from the top of the repository. Where bugs like it were mended before, and which files the report most likely means, was known to nobody.

**What it is.**

- **How a closed bug was fixed** is read from GitHub's record of its issue, by itself: the commit that closed it or the merged pull request that names it, and the files that changed (migration 0116). Nothing is typed and nothing is written to GitHub.
- **"Where the bug most likely is"**, a task for flows: the ten most likely files with why, and the fixes of the three closed bugs most like this one, left as a note for the agents after it. Ranked from the map of the code, how close the report lies to each file, and a second reader; no model is asked.
- **"Measure on past fixes"**, on the Bugs page under "Where a bug is looked for": how often a file a past fix changed is among the ten, by each way of ranking.

The task is not in the flow "Fix a bug" yet: what of Q3 is put in force is decided from its comparison. The plan and what was tried are in `supervisor-queues-and-bug-flow.md`, "Q3, first part, as built".

## A fix with a plan, a reader in a fixed shape, and a decision model (1 December 2026)

**What it is for.** In "Fix a bug" the maker changes the code at once and a reviewer answers in free text. A wrong cause is found, if at all, after the code is written, and nothing checks what a reviewer's "pass" rests on.

**What it is.** A second flow, **"Fix a bug, weighed"**, beside "Fix a bug", which stays in force. On the Bugs page a bug has "Fix, weighed" beside "Fix".

- **The likely files first**, ranked without a model (the section above).
- **A plan before the change**: the cause, what will change, how the test will tell, the risk. An agent of the other subscription reads it; a plan it rejects goes back once.
- **The tests, the scan and the collection, then the reader.** The reader answers four questions (removes the cause or hides the symptom; is the test the bug's; more than the fix needs; what could break), each with a passage of the change. The platform checks that the passage is in the change. A pass that says the symptom is hidden is not a pass.
- **A decision model on what the reader passed**: how sure it is that the change fixes the bug and breaks nothing. Sure enough, on; otherwise a **third model** reads it, and what stays in doubt waits for the administrator with the reasons. Both models are chosen under Reviews, Settings, "Fixes of bugs"; neither approves anything.
- **"Try the reading on past fixes"**, on the Bugs page under "How a fix is read": for closed bugs whose fix is known, the bug's own fix and another bug's fix are each read against its report, and the card counts what was passed.

Migration 0117. What was built, where it differs from the plan and why, and what was tried: `supervisor-queues-and-bug-flow.md`, "Q3, the rest, as built".

## The plans

| Plan | About | Built |
| --- | --- | --- |
| [kubernetes-architecture-study.md](kubernetes-architecture-study.md) | The platform on Kubernetes: sandboxes, flows, supervisor, queues | All of it |
| [project-workspaces.md](project-workspaces.md) | A project's pages | All of it |
| [planning-reorganization.md](planning-reorganization.md) | Reorganizing a project's plan (R1 to R13) | All of it; its views are now Organize and Coverage |
| [judged-reviews.md](judged-reviews.md) | A second model checks every answer (J0 to J6) | All of it |
| [organize-and-coverage.md](organize-and-coverage.md) | Reviews in two pages (O0 to O6, OC) | All of it |
| [bugs-section.md](bugs-section.md) | Bugs, apart from the plan (B1 to B5) | All of it |
| [inkling-models.md](inkling-models.md) | Inkling for writing code; a cheaper model first in reviews (M0 to M2) | M0 to M2, C1 and C2; C3 waits for delivered items |
| [replaced-services.md](replaced-services.md) | A connected project that replaces a service (S0 to S6) | S0 to S6, but a service replaced inside one project |
| [supervisor-queues-and-bug-flow.md](supervisor-queues-and-bug-flow.md) | Queues by type made by the supervisor, the bug-fixing flow on staging through Argo CD, a supervisor that follows and changes a run (Q0 to Q7), and one line for the calls to models, sent one or two at a time (L0 to L5); with [the review](flows-and-supervisor-review.md) it begins with | Q0 |
