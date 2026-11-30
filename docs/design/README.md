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
