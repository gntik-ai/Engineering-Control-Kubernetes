# A connected project that replaces a service

Plan, 28 November 2026. Asked by the administrator the same day. **S0 to S6 are built** (see the sections "as built"). Since 15 December the supervisor carries a replacement forward by itself up to the stage frozen; the cut-over, the retirement and taking a replacement back stay the administrator's (Q25 of `supervisor-queues-and-bug-flow.md`). One part of S6 is left out and says why: a service replaced by another service of the same project.

## What is asked for

falcone-serverless is meant to replace the Knative service of falcone entirely. That changes what the Epics, User Stories and Issues of falcone should be, and it may need new ones. So:

1. When a project is connected on the Connections page, it can be said that it **replaces** existing services. For that the platform keeps a **list of the services** a project has.
2. Saying so starts a process that:
   - finds the issues about the old service, and rewrites or removes them;
   - finds the issues already tied to the new project, and tags them as belonging to the new service;
   - prepares Epics, User Stories and Issues for the migration from the old service to the new one.
3. The aim: **no development work is done on a service that will no longer be used.**
4. Say what else would help manage such a migration. That is the section "What else helps" below, and it is built into the phases.

## What exists today

| | Today |
| --- | --- |
| A connection | Two projects, which depends on which, and what it is for. Nothing says that one replaces something of the other |
| Services | The platform keeps no list. falcone's repository has one of its own (`service-catalog.json`: ten components it deploys) and names what it runs on in its texts: Keycloak, PostgreSQL, Kafka, OpenBao, SeaweedFS, Knative |
| A connection's plan and run (OC) | Finds what ties the two projects together and proposes links, changed texts and missing records. It closes and deletes nothing |
| Work on the old service | Ordinary work. An Issue about Knative can be queued and delivered. Organize can write Issues for a User Story about it. Coverage writes records for parts of the documentation about it that nothing covers |

**Read on live, 28 November 2026** (records whose title or text names Knative; nothing was changed):

| | falcone | falcone-serverless |
| --- | ---: | ---: |
| Epics | 2 | 1 |
| User Stories | 14 | 11 |
| Issues, open | 35 | 6 |
| Issues, closed | 35 | 4 |

- falcone has an Epic "Support Knative and Fission execution across Functions and hosted MCP". Work under it is work on the service that is to go.
- falcone-serverless already has an Epic "Compatibility and Knative retirement". A migration plan does not start from nothing: what is there has to be found first, so that nothing is written twice.
- In falcone's repository 191 files name Knative: OpenSpec changes, the reference and architecture documents, the executor, both consoles, the deployment for kind.
- These counts are by one word. The real ones are larger: a record can be about the old service without naming it, and smaller: a record can name it in passing.

## Principles

1. **A replacement is your statement.** The platform proposes none and infers none.
2. **Stop the waste first, sort afterwards.** The moment a replacement is said, work on the old service is held. Sorting every record takes a run and your answers; holding takes neither.
3. **What is stated is read without a model.** A record that names the old service, carries its label, or changes its files is found by rule. Models are asked only about what a rule cannot tell, two of different makers, each with the passage that shows it, as in every review. Inkling is never asked.
4. **Nothing is closed, rewritten or labelled on GitHub without you.** These go in batches you approve, as closing does today. An issue is closed by the platform, as not planned, with a comment that names the replacement.
5. **Everything can be taken back**, for 30 days, and a replacement itself can be withdrawn.
6. **The old service is still running until it is cut over.** A bug in it is still a bug. It is kept, marked, and fixed by its severity; it is not closed because the service will go.
7. **A bug stands apart from the plan**, as decided on 24 November. Bugs of the old service are sorted on the Bugs page, not put under a migration Epic.

## The proposal

### The services of a project

Each project gets a list of services, on its own page. A service has:

| | |
| --- | --- |
| Name | "Knative" |
| What it is | A component the project builds and deploys, or something it runs on |
| How it is named | The words and marks that mean it: `knative`, `Knative Serving`, `ksvc`, `serving.knative.dev`, a label, a chart name, a package. You can add and remove them |
| Where it lives | Folders, charts and packages of the repository |
| Where it stands | In use, being replaced, frozen, cut over, retired |

The list is **proposed from the repository, without a model**: a catalog file where there is one, the charts and their dependencies, compose files, package manifests, and the names the documentation uses most. You confirm it, change it and add to it. When the documentation is read again, new names are proposed; nothing is added by itself.

### Saying that a project replaces a service

On a connection: "falcone-serverless **replaces** Knative in falcone". With it:

| | |
| --- | --- |
| The service | One or more from the list of the project that has it |
| By what | The connected project, or one named service of it |
| How much | All of it, or the capabilities you name |
| Where it stands | Planned, migrating, frozen, cut over, retired. Each stage says what is still allowed on the old service (see "Stages") |
| A date | Optional, for the cut-over |

Saying it prepares a plan at once and asks no model, as adding a connection does today.

### What each record is to the old service

Every Epic, User Story, Issue and part of the documentation the old service touches is one of six things. What follows from each:

| It is | Example | What is proposed |
| --- | --- | --- |
| **Work on the old service** | "Support Knative and Fission execution" | Close it as superseded. An Issue: on GitHub, as not planned, with the comment that names the replacement |
| **Needed until it is retired** | A bug in the Knative runtime; a security fix | Keep it, marked. It is held or allowed by the stage |
| **About a capability, worded by the old service** | "Autoscale functions with Knative" | Rewrite it for the capability, shown before and after. Where the work belongs to the new project, propose it there and close it here |
| **Already the migration** | An Issue linked to a Story of falcone-serverless | Tag it as belonging to the new service. Nothing else changes |
| **Names it in passing** | A changelog line | Nothing |
| **Cannot be told** | | You decide |

### The migration plan

Prepared as records, after what exists was sorted, so that nothing is written twice:

1. **What the old service does**, capability by capability, read from its documentation and from the records about it.
2. **For each capability, what in the new project covers it.** This is what Coverage does for documentation, pointed at the old service's parts and the new project's records. It gives one number: how much of the old service the new one covers.
3. **What is missing**, written as Epics, User Stories and Issues in the project that has to do the work, by the careful review that writes records today: one model writes, another checks each sentence, a twin is searched first. A new Epic waits for you.
4. **The work every migration has**, as a skeleton you can change: moving data and configuration, running both side by side, the cut-over and the way back, the consumers that have to change, the documentation, and the retirement.

### The guard

From the moment a replacement is said:

- An Issue marked as work on the old service **is not started** by a queue, a trigger or a flow. It is held and says why. One word of yours lets a single one through.
- Organize writes no Issue for a User Story of the old service, and Coverage writes no record for a part of the documentation about it. Those parts are counted apart, as "being replaced", and not as uncovered.
- An Issue that **arrives** from GitHub and names the old service is flagged under "Needs you" with the question which of the six it is.
- Findings of Audit code, Code clean and Discover enhancements that concern the old service's files are marked, and not turned into work.

### Stages

| Stage | On the old service |
| --- | --- |
| Planned | Everything is allowed and everything is marked. You see what the replacement would touch |
| Migrating | New work is held. Bugs and what is "needed until it is retired" go on |
| Frozen | Only bugs of the severities you name go on |
| Cut over | Nothing goes on. What still waits is proposed for closing |
| Retired | The service leaves the list. The check below has to pass |

### What else helps

Beyond what was asked, in order of what it saves:

1. **A readiness number.** Capabilities of the old service covered by finished work of the new one, over all of them. It answers "can we cut over?" with a list of what still stands in the way.
2. **Who else uses the old service.** Other projects, and the consumers inside the project, that name it: falcone-workflow names Knative in its documents too. Each needs its own change, and a migration that forgets them breaks them.
3. **A retirement that can be proven.** At the end the repository is searched for every name of the old service: code, charts, documents, CI, dashboards, alerts. The count is shown and has to reach zero, or each remaining place has to be accepted by you. The removals are written as Issues.
4. **The tests that carry over.** The tests that hold the old service to its contract are listed, and running them against the new one is written as work. A capability counts as covered only when its tests pass there.
5. **The documentation follows.** Parts about the old service are marked as being replaced, counted apart in Coverage, and proposed for rewriting or removal at cut-over.
6. **One place to see it.** A card for each replacement on the project's Dashboard and on the table of all projects: the stage, the readiness number, what is held, what of the migration is open and done, what waits for you. A line in the daily digest when something changes.
7. **Taking it back.** If the decision is reversed, what was closed for it is opened again, what was rewritten is put back, and the marks come off, in one batch.
8. **Not only connected projects.** A service can also be replaced by another service of the same project. The same list and the same process serve that; it is the last phase.

## Phases

Each starts at your word. Each is useful by itself, and nothing in S0 or S1 asks a model.

| Phase | What | Done when |
| --- | --- | --- |
| S0 | **The list, and saying it.** The services of a project, proposed from its repository and confirmed by you. On a connection: which services the connected project replaces, how much, and the stage. At once and without a model: what the replacement touches, counted and listed by what is stated (records, parts of the documentation, files) | falcone has its list; "falcone-serverless replaces Knative" can be said on the connection; its page shows what that touches, with numbers that lead to the records |
| S1 | **The guard.** What states that it is about the old service is marked. Marked work is held in queues, triggers and flows; Organize and Coverage write nothing for it; an arriving Issue that names it is flagged. The stages, and what each allows. No model | A marked Issue cannot be started without your word, and no run creates work for the old service |
| S2 | **Sorting.** A run, at your word, puts each touched record into one of the six, by two models with the passage that shows it. What both agree on is listed as done where it changes nothing (a tag, "in passing"); everything else waits under "Needs you". Records already tied to the new project are tagged | Every touched record of falcone has its place or waits for you; the records of the migration carry the tag |
| S3 | **Carrying it out.** Batches you approve: closing what is superseded (Issues on GitHub as not planned, with the comment; Epics and User Stories here), rewriting with the text before and after, proposing in the new project what belongs there, and the labels on GitHub. All of it can be taken back | The Epic for Knative and Fission and the work under it are closed or rewritten by your approval, and falcone's open work no longer builds the old service |
| S4 | **The migration plan.** What the old service does; what of the new project covers each capability, with the readiness number; what is missing, written as Epics, User Stories and Issues by the careful review; the skeleton of every migration. Who else uses the old service | The replacement's page shows the capabilities with what covers each, and the missing work exists as records, none of them twice |
| S5 | **Following it.** The card and the table, the digest, the chat. Arrivals sorted within Settings without asking where both models agree and nothing is closed. The tests that carry over. The documentation marked and counted apart | The Dashboard says where each replacement stands and what stands in the way of the cut-over |
| S6 | **Cut-over and retirement.** What still waits on the old service is proposed for closing. The search that proves nothing names it any more, with the removals as Issues. Taking a replacement back. A service replaced inside one project | Knative leaves falcone's list with the search at zero or every remaining place accepted by you |

**What it costs.** S0, S1 and S6's search ask no model. S2 asks two models about the touched records only: for falcone a few hundred records, in the order of what the connection's own plan was estimated at ($0.61 for its judge on 1,227 records). S4 writes records, which is the dearest kind of run here; its plan says its estimate before it starts. All of it counts toward the project's monthly limit for reviews.

## S0 as built (28 November 2026)

Built the day it was planned, at the administrator's word to go through the queue.

**The services of a project** (Connections page of the project, "Services of this project"; `services.py`; `GET` and `POST /api/dashboard/projects/{name}/services`).

- A service has a name, whether the project builds it or runs on it, the words that name it, and the folders it lives in. All of it is the administrator's to add, change and take off.
- **What is proposed**, without a model, from what the platform has read of the project:
  - one of 38 services many projects run on (Knative, Keycloak, PostgreSQL, Kafka and so on), when three or more parts of the documentation, or three or more records, name it;
  - a component for each folder directly under `apps`, `services`, `packages`, `charts` or `cmd`, from the files whose code was summarised.
- A proposal is not on the list until it is added. One that is refused is not proposed again. **Replaced on 29 November**: the list is read from the files that deploy the project, see "The list is read from the deployment, not typed".
- **A name is found as a word of its own, in any case.** "knative" is found in "on KNATIVE." and not in "knativex"; "kn service" is found as "kn-service" too.

**Saying that a connected project replaces a service** (a connection's page, "Services this connection replaces"; `POST …/connections/{key}/replacements`).

- Which service of either project, replaced by the other; all of it or the capabilities named; optionally by which service of the connected project; the stage; optionally the day of the cut-over.
- A service is replaced once at a time. The statement is written into the connection's record, shown on the service on both projects' lists, and can be changed and withdrawn. Withdrawn, it is kept as the record that it was said.
- **Saying it changes no record.** The tests check that the Epic, the User Story and the Issue that name the service are as they were.

**What it touches**, counted at once and without a model, each number opening the records it counts:

| Group | What is in it |
| --- | --- |
| Epics, User Stories that name it | Of the project that has the service |
| Open Issues that name it | Without the bugs |
| Open bugs that name it | Apart, as a bug stands apart from the plan |
| Closed Issues that name it | |
| Open Issues already tied to the replacing project | By an approved link of the connection, whether or not they name the service |
| Records of the replacing project that name it | Its open Epics, User Stories and Issues: the migration as planned there so far |
| Parts of the documentation that name it | Of each project |
| Files of the code that name it | By their path, by what their summary says, or because they lie in a folder the service lives in |

Each record says where the name stands (its title, its text, its folder, a link) with the words around it.

**What is not in S0, and why.**

- **A stage holds nothing yet.** That was S1, built the same day: see below.
- **The files are those the platform has summaries of.** It keeps no copy of a repository. A project whose code was never summarised has no files listed and no components proposed; its records and documentation are read all the same. The search of the whole repository that proves a retirement is S6.
- **Counted by the word, not by the meaning.** A record about the old service that never names it is not found, and one that names it in passing is. Sorting those is S2, with two models.
- **Nothing is said on live.** Putting Knative on falcone's list and saying that falcone-serverless replaces it is the administrator's statement (principle 1).

## The list is read from the deployment, not typed (29 November 2026)

The administrator, the day after S0 to S6 went on live: adding services by hand is not the process. What a project has installed is to be read from the files that deploy it; for falcone those are its charts. Where nothing is found the list stays empty, with the adding by hand. Falcone and its charts are the example, not the rule for every project.

**What is read** (`service_detect.py`, `service_reading.py`; `POST /api/dashboard/projects/{name}/services/read`). No model is asked.

| Kind of file | What it says is installed |
| --- | --- |
| **Helm**: every `Chart.yaml` that is not vendored inside another chart | Each entry of its `dependencies`, under the name it is given there (its alias), with whether the chart's own `values.yaml` turns it on, where that says. And the chart itself, as something the project deploys, unless it has three dependencies or more: such a chart installs services and is none |
| **Compose**: `docker-compose*.yml`, `compose*.yml` | Each service that has an image, by the image's name |
| **Kustomize**: `kustomization.yaml` | Each chart it pulls in (`helmCharts`) |

Files under folders of tests, examples, spikes, documentation and chart templates are not read: what a test environment starts is not what the project runs on.

**Where the files are is not assumed.** The project's own repository is read first. Beside it, a repository of the same owner named after it for its deployment (`-charts`, `-chart`, `-helm`, `-deploy`, `-deployment`, `-infra`, `-gitops`, `-k8s`, `-manifests`) that the GitHub App can read and that is no project of its own. Or the repository you name for its deployment, on the same card. For falcone that finds `gntik-ai/falcone-charts` by itself; for musematic its own repository and `gntik-ai/musematic-deploy`.

**What a found name is called.** One of the services many projects run on (a list of 44, each with the words that name it) where the name stands for it: it is one of its words; or it is once the project's own name is taken off (`falcone-knative` is Knative); or its first word is and one more follows (`postgresqlVector` is PostgreSQL). A longer name that only holds such a word is something of its own: `mongo-cdc-bridge` is not MongoDB. Anything else is called by its own name without the project's in front (`musematic-ui` and `ui` are one), and counts as something the project builds; a known service counts as something it runs on. Two entries that are the same service are one, with both places.

**The list keeps itself.**

- What is found goes on the list, with what says so: the repository, the file, how it is installed, its version. Nothing has to be added.
- It is read again every day, the first time as soon as the platform is up, and at your press.
- **A service you take off stays off**, also when the next reading finds it again.
- **A service a later reading no longer finds leaves the list**: the list is what the files say. Unless a replacement was ever said of it: that one is kept and marked "no longer in the files that deploy it", because it is the one being replaced.
- **What you say a service is stays** (builds or runs on, the words that find it), whatever a later reading would say.
- **A service you add yourself stays**, marked as added by you.
- Where the reading fails (GitHub does not answer, or the App cannot read the repository you named), the card says why and the list stays as it was.

**The names in the documentation** that S0 proposed are no longer the way onto the list. They are shown below it, folded, as "names in the documentation and the plan, and in no file that deploys the project", for the case that a service is installed by something the platform cannot read.

**Tried on the real charts** (a clone of `gntik-ai/falcone-charts`, 29 November): 23 files read, 11 charts, 19 services. Ten the project runs on: APISIX, DocumentDB, External Secrets (as `eso`), FerretDB, Kafka, Keycloak, **Knative** (the chart `falcone-knative`), PostgreSQL (twice in the umbrella chart, once on the list), SeaweedFS and Vault (as `openbao`). Nine it builds: `control-plane`, `control-plane-executor`, `web-console`, `workflow-worker`, `observability`, `realtime-gateway`, `workspace-docs-service`, `mongo-cdc-bridge` and `pg-cdc-bridge`. falcone's own repository holds no chart, only Compose files of tests and spikes, which are not read.

**Read on live (29 November 2026).** Deployed with migration 0106. Within two minutes the platform had read every project by itself; nothing was pressed.

| Project | Read from | On its list |
| --- | --- | --- |
| falcone | `gntik-ai/falcone` (no file that deploys it) and `gntik-ai/falcone-charts`, found by its name: 23 files | 19 services: APISIX, DocumentDB, External Secrets, FerretDB, Kafka, Keycloak, **Knative**, PostgreSQL, SeaweedFS and Vault that it runs on; nine that it builds |
| musematic | `gntik-ai/musematic`, 40 files; `gntik-ai/musematic-deploy` holds none | 22: ClamAV, ClickHouse, Jaeger, Kafka, Loki, MinIO, Neo4j, OpenSearch, OpenTelemetry, PostgreSQL, Prometheus, Promtail, Qdrant, Redis and Vault; seven that it builds |
| falcone-serverless, falcone-workflow, llmwiki, gntik-ui | Their own repositories | Empty: no chart, no Compose file, no Kustomize file. The card says so and offers the adding by hand |

On falcone's connection to falcone-serverless, all 19 can now be said to be replaced; Knative is one of them, with the chart that installs it (`charts/falcone-knative/Chart.yaml`, version 1.22.1).

Two things the reading on live showed, both small: `documentdb`, `ferretdb`, `clamav` and `promtail` keep the lower-case names of the first reading, because a service's name is not changed once it is on the list; and the GitHub App can also read `gntik-ai/falcone-iam`, `-logs`, `-rdbms`, `-s3` and `-secrets`, which are not read as falcone's deployment because their names say nothing of the kind. If they are what replaces Keycloak, the logs, PostgreSQL, SeaweedFS and Vault, each becomes a project and a connection like falcone-serverless.

**What it does not read, and why.**

- **Kubernetes manifests and the templates of a chart.** They say what objects exist, not which service they are; reading them would name every Deployment a service. A service installed only by raw manifests is added by hand.
- **Whether a service is turned on in an environment.** The chart's default values are read, not the values of staging or production. "Off unless turned on" is said where the default says so.
- **Terraform, Ansible, operators' own custom resources.** Not asked for and not needed for the projects here; the list of kinds is where another would be added.

## S1 as built (28 November 2026)

No model is asked. Decision 1 is taken as recommended: "planned" holds nothing, the hold starts at "migrating".

**What counts as work on the old service.** A record whose **title** names the service, or one you say is. A record that names it only in its **text** is nobody's until you say: it is not held, and it waits under "Needs you". An item that names a file in a folder the service lives in counts like a title: that is how a finding of Audit code, Code clean or Discover enhancements about the old service's files is caught.

**What you can say of one record** (the replacement's lists, a button on every record; `POST …/replacements/{key}/marks`): work on the old service; needed until it is retired; not about it; let this one through. Pressing the mark again takes it off. Your word counts before what the title says.

**What each stage holds.**

| Stage | Work on the old service | Bugs of it | "Needed until it is retired" |
| --- | --- | --- | --- |
| Planned | Goes on | Go on | Goes on |
| Migrating | Held | Go on | Goes on |
| Frozen | Held | Only of the severities you name (critical and high unless you say otherwise) | Held |
| Cut over, retired | Held | Held | Held |

"Let this one through" starts a single record at any stage.

**Where it is held.** In the one place an item is started (`SandboxRuns.start_item`), so that it holds for the page, a queue, a trigger and the supervisor alike. The refusal says which service, by which project, at which stage, and where to let it through.

- **A queue** goes on past a held Issue: the entry is skipped with the reason, also in an Epic's execution plan, so that the rest does not wait behind it.
- **A trigger** on arriving items does not count a held Issue against its day, and says "1 arrived and is held, as work on a service that is being replaced."
- **Organize** writes no Issue for a User Story, and no User Story for an Epic, that is work on the old service.
- **Coverage** asks nothing about, and writes nothing for, a part of the documentation that names the service. Those parts are counted apart, as "about a service that is being replaced", and leave the number of what is uncovered. "Not about it" on a part puts it back.
- **Needs you** has one row per replacement: how many open Issues name the service only in their text and have no word of yours. It leads to the connection's page.

**The lists say how each record stands**: held, goes on, or waits for your word, with the reason, next to the buttons.

**What is not in S1, and why.**

- **An arriving Issue is not asked "which of the six".** The six are S2's, with two models, at your word. In S1 an arrival that names the service in its title is held at once, and one that names it in its text is counted in the row under "Needs you".
- **Findings are held when they become items, not marked as findings.** A finding that names no file of the service's folders and does not name the service in its title is not caught. S2 sorts by meaning.
- **A queue's list still shows a held Issue as waiting until the queue reaches it.** It is skipped then, with the reason. Leaving held Issues out when a queue is drawn up belongs with the card of S5.
- **Nothing is written to GitHub**: no label, no comment. That is S3, by approved batch.

## S2 as built (28 November 2026)

Decision 5 is taken as recommended: two models that agree may place a record only where that changes nothing in substance.

**The run** (a replacement's block on the connection's page, "What each record is to Knative"; `service_sort.py`; `GET` and `POST …/replacements/{key}/sorting…`). Started by you and by nothing else. It asks about each **open Epic, User Story, Issue and bug** of the project that has the service which names the service and has no word of yours. One model answers with a passage of the record, copied word for word; a second model of another maker answers the same question without seeing the first. They are the models of Reviews, Settings; a run needs both, counts toward the project's monthly limit, and says what it is likely to cost before it starts.

**The six places, and what each is kept as.**

| The models say | Kept on the record as | What follows now (S1) | What S3 will propose |
| --- | --- | --- | --- |
| Work on the old service | Work on the old service | Held from "migrating" on | Closing as superseded |
| Needed until it is retired | Needed until it is retired | Goes on while migrating | Nothing |
| A capability, worded by the service | A capability, worded by the service, with the capability in a few words | Held as it is worded | Rewriting for the capability |
| Part of the migration | Part of the migration | Goes on, also when its title names the service | The label of the new service |
| Names it in passing | Names it in passing | Nothing: not about it | Nothing |
| The text does not say | Nothing | Waits for you | |

**What is kept without asking.** Only "part of the migration" and "names it in passing", and only where both models said it at once (not after one was told what the other chose) and both passages are in the record. It holds nothing and closes nothing, it is listed under "placed by two models that agreed" with the passage and the reason, and you change it on the record like any other.

**What waits for you.** Every other answer: where the two differ (both are shown, and nothing is chosen beforehand), and where they agree on a place that holds or will close work. Of each you take the place, choose another, or set the answer aside. "Take the N both models agree on" takes in one step those on which both agreed at once with a passage that is in the record; it is your approval of them together. One row under "Needs you" counts them and leads to the connection's page.

**Tied by a link, without a model.** An open Issue that an approved link of the connection ties to a record of the replacing project is the migration: it is shown as such, it is not asked about, and it is not held although its title may name the service. Your word on the record counts first.

**It stays right.** An answer is about the record's title and text and about the replacement as it is said: when either changes, the next run asks again. A place you take back leaves the answer waiting for your word again. Who said each place is kept (you, or two models), by migration 0102.

**Read on a throwaway database** with two fixture models, in the console: six records asked about, five agreed, two placed without asking, four waiting, one of them differing; taking one, then three together, left none.

**What is not in S2, and why.**

- **The parts of the documentation are not sorted.** S1 counts them apart by the name. Whether a part is rewritten or removed is proposed at the cut-over (S5, S6).
- **Closed records are not asked about**: there is nothing to do with them.
- **The records of the replacing project are not sorted.** They are that project's plan of the migration; they are listed, and S4 reads them when it works out what covers each capability.
- **Nothing is closed, rewritten, labelled or sent to GitHub.** A place is a statement about a record. Acting on it is S3, by batches you approve.
- **No run starts by itself.** Sorting what arrives, within Settings, is S5.
- **Nothing was run on live.** Saying that falcone-serverless replaces Knative, and pressing "Sort", are yours.

## S3 as built (28 November 2026)

Decisions 2, 3, 4 and 6 are taken as recommended.

**From what each record was said to be follows what is done with it** (a replacement's block "Carrying it out"; `service_carry.py`; `…/replacements/{key}/carrying`). Nothing is done while a replacement is only planned, and nothing without your approval of the lines you see: an approval is refused when what would be done changed since it was shown.

| Batch | What it does | Taken back |
| --- | --- | --- |
| **Closing what is superseded** | Every open record marked "work on the old service". The Issues first, then the User Stories, then the Epics. An Issue on GitHub is closed as not planned, by the platform, with a comment that says which project replaces the service and how to reopen it. An Epic or a User Story is closed here | Opened again, on GitHub too where the closing had reached it; a closing that was still waiting is not sent |
| **The labels on GitHub** | `replaced: knative` on the open Issues held for the old service (work on it, or worded by it); `service: falcone-serverless` on those that are the migration, by your word, by two models, or by an approved link. A label the repository lacks is made | The label comes off |
| **Rewriting for the capability** | For every record marked "a capability, worded by the service": at your word a model writes its title and text again for the capability. The platform refuses what still names the service. You see each before and after and approve; the text is changed here, and on GitHub where it is an Issue there. The record is then no longer about the service, and its mark comes off | The text as it was, here and on GitHub, and the proposal waits again |
| ... or proposed in the new project | Chosen for a rewritten User Story or Issue: it is proposed in the replacing project, where it waits for that project's own approval like every new record, and closed here with a pointer to it | Opened again here. The proposal over there stays, and the line says so |

**What is left alone, and says why.**

- **A record with open work under it that is not itself work on the old service.** Closing an Epic would close its User Stories and their Issues; none of that is done for you. The line says how many records stand in the way, before you approve and again in the batch if they still do.
- **A bug of the old service**, whatever it is marked: it is kept until the cut-over (decision 6, S6).
- **A line you leave out**, and a proposal whose record changed since it was written.

**The model that rewrites** is the one Reviews, Settings names to write, or else the one that answers. One model writes; the check is the platform's (the service is not named any more) and yours (before and after). A run counts toward the project's monthly limit.

**One row under "Needs you"** for each replacement that is migrating: how many records wait to be closed and how many rewrites to be looked at.

**Read on a throwaway database**, in the console: two records to close, one of them an Epic left because five open records stand under it; two labels; one rewrite, shown before and after, that the model placed in the replacing project.

**What is not in S3, and why.**

- **A User Story or an Epic is not moved together with what is under it.** Its Issues are dealt with first, one by one; a batch that moves a whole subtree to another project could not be read line by line.
- **An Epic is rewritten where it is.** A new Epic in the replacing project is yours to make, or S4's to propose.
- **What both models agree on is not carried out by itself**: closing and rewriting always wait for you (26 November).
- **Nothing was carried out on live.**

## S4 as built (28 November 2026)

A replacement's block "The migration plan" (`service_plan.py`; `…/replacements/{key}/plan`).

**What the old service does** is a list of capabilities, and the list is yours.

- You add a capability in your own words.
- At your word **a model lists** what the texts show: it reads the parts of the documentation that name the service (up to 60,000 characters of them) and the titles of the open Epics and User Stories that name it, and gives each capability a name that does not name the service, a sentence, and a passage copied from those texts. **What no text shows is left out by the platform**, and what is on the list already is not listed twice. What a model lists waits for you to keep or drop.

**What covers each capability.** At your word two models of different makers are asked, each without seeing the other, about each capability you keep. Each is shown the eight records of the replacing project that share the most words with it (its Epics, User Stories and Issues, open or finished), and answers covered, partly or none, with the record and a passage of it. An answer is about the capability and the records it was shown with: a new record over there, and the next run asks again.

**The readiness number**: of the capabilities you keep, how many are covered by **finished** work of the replacing project, both models agreeing. Beside it: how many by work that is planned, how many by nothing, how many not known yet (not asked, or the models differ: both answers are shown).

**What nothing covers is proposed, once.** For a capability both models found no record for, which is the search for a twin, a User Story is proposed in the replacing project: its name, its sentence, why it is needed, and the passage. It arrives there like every new record and waits for that project's own approval; nothing goes to GitHub. The capability then counts as planned and is not proposed again.

**The work every migration has**, six steps you can each propose as a User Story in the project that has to do it, or set aside for this migration: moving the data and the configuration (in the replacing project); running both side by side; the cut-over and the way back; changing everything that calls the old service; rewriting the documentation; and the retirement (in the project that has the service).

**Who else names the old service**: every other project whose documentation or open plan names it, with how many parts and records. Each needs its own change.

**Read on a throwaway database**, in the console: two capabilities, one covered by finished work (50%), one by nothing and proposed; the six steps, one set aside.

**What is not in S4, and why.**

- **A step is proposed as one User Story, not as an Epic with its Issues.** A new Epic waits for you (27 November), and the Issues under a step depend on the service; they are written by Organize once the User Story is approved.
- **The capabilities are not compared by meaning** with the records of the replacing project: the eight candidates are found by shared words, then read by two models. A record that covers a capability in quite other words can be missed, and shows as "covered by nothing": look before you propose.
- **The tests that carry over** are S5.
- **Nothing was run on live.**

## S5 as built (28 November 2026)

No model is asked for any of it, but the sorting of arrivals where you turn that on.

- **One place to see it.** A card "Services being replaced" on the project's Dashboard, and the same on the page of all projects for every replacement that stands: who replaces what, the stage, the day of the cut-over, how many capabilities are covered by finished work, how many things wait for you, and **what is in the way of the cut-over**, line by line: records nobody said anything of, answers of the sorting that wait, work on the old service that is still open, records still worded by it, capabilities covered by nothing or only by work that is not finished, steps of the migration neither proposed nor set aside, and the other projects that name the service. It leads to the connection's page. The project that replaces sees a line that it does, and where it is followed (`service_follow.py`; `GET /api/dashboard/projects/{name}/replacements` and `GET /api/dashboard/replacements`).
- **The daily digest**, and so the chat, says what changed of a replacement in the last day: a new stage, a withdrawal, and what was carried out by your approval. Nothing where nothing changed.
- **Arrivals.** Sorting what names a service that is being replaced is one of the checks Reviews, Settings can start by itself, as records arrive or once a night ("Replaced services: sorting what names them"; off unless you turn it on). It is the run of S2 and keeps its rule: only "part of the migration" and "names it in passing", where two models agree at once, are kept without asking; nothing is closed. An arriving Issue that names the service in its title is held from the first moment, by S1.
- **The tests that carry over.** The files of the code that name the service and are tests, by where they lie or how they are named, are counted and listed on the card. Running them against the replacement is a seventh step of every migration, proposed in the replacing project like the others.
- **The documentation** about the service is counted apart in Coverage since S1, and no record is written for it.

**What is not in S5, and why.**

- **"A capability counts as covered only when its tests pass there" is not checked by the platform.** It does not know which test holds which capability, and it does not run another project's tests against a service. The tests are listed and the step is written; whether they pass is read where the work is done.
- **The documentation about the service is not proposed for rewriting part by part.** The step "Rewrite the documentation" of the plan covers it as work; S6 searches the repository for what is left.
- **No message of its own in the chat**: what changed is in the daily digest. A replacement moves in days, not minutes.

## S6 as built (28 November 2026)

A replacement's block "Cut-over and retirement" (`service_retire.py`; `…/replacements/{key}/retirement` and `…/take-back`).

**Past the cut-over, what still waited on the old service is proposed for closing**, in the batch of S3 and by the same approval: besides what is marked work on the old service, what was "needed until it is retired", and what names the service in its title without a word of yours. Each line says which of these it is, and the comment on GitHub says it too.

**The proof of a retirement is a search of the repository.**

- At your press the default branch is searched for every word that names the service, by GitHub's code search, once for each word. No model is asked, and no copy of the repository is kept.
- The page shows every file found, with the words it holds; how many are accepted as they are; how many are left.
- **A place can be accepted as it is**: a changelog, a migration note, a test of the redaction of the old name. Accepting is taken back by the same button.
- **The removals are proposed as Issues**, one for each folder that still names the service, in the project that has it, each listing its files and done when a search of the folder finds nothing. Each folder is proposed once.
- **The service is retired** only when the last search is not older than a day, read all there was to read, and found nothing that is not accepted. Changing the stage to "retired" by hand is refused and says where to go. Retired, the service leaves the project's list, work on it stays held, and **its open bugs are proposed for closing** as not going to be fixed, with that reason (decision 6).

**Taking a replacement back**, in one step: every batch that was carried out for it is taken back, the newest first (what was closed is opened again, on GitHub too; labels come off; texts are put back); what was said of each record comes off; nothing is held any more; and the statement is withdrawn, kept as the record that it was said. What could not be put back is listed. What was proposed in the other project stays there. A retired service is not taken back from here: what was removed from a repository is not put back by the platform.

**On the card** of S5, a replacement that is cut over says what its retirement still waits for.

**What is left out of S6, and why.**

- **A service replaced by another service of the same project.** The plan put it last, as an extension nobody asked for. A statement of replacement belongs to a connection between two projects, and the lists, the guard, the labels, the proposals in "the other project" and the card all read it from there; letting it stand without a connection touches every phase built here. It is not built, and nothing pretends it is. Until a case comes up: a replacement inside one project can be followed by putting the new service in a project of its own and connecting it, which is what falcone-serverless is.
- **GitHub's code search reads the default branch and files under 384 KB**, and at most three hundred files for a word. Where there are more, the page says so and the service cannot be retired until fewer are left. It finds a word inside a longer one too ("knativex"): such a place is accepted as it is.
- **Dashboards and alerts that are not in the repository** are not searched.
- **Nothing was searched or retired on live.**

## Read on live (28 November 2026)

S0 to S2 were deployed together, with migrations 0100 to 0102. Read, and nothing pressed:

| Project | On its list | Proposed, the most named first |
| --- | --- | --- |
| falcone | Nothing yet | 20: PostgreSQL (389 parts of the documentation, 207 records), Temporal (226, 153), Keycloak (265, 110), **Knative (214, 84)**, MongoDB, Vault, Kafka, SeaweedFS, APISIX, Harbor, Prometheus, MinIO, Grafana, Argo CD, and six components from its folders |
| falcone-serverless | Nothing yet | 13: Wasmtime (56, 58), Temporal, SeaweedFS, Vault, Knative (28, 16), Kafka, PostgreSQL, Keycloak, OpenTelemetry, APISIX, NATS, Fission, OpenFaaS |
| falcone-workflow | Nothing yet | 2: Temporal and PostgreSQL, from its records |
| musematic, llmwiki, gntik-ui | Nothing yet | None: the platform has read no documentation parts of them that name a known service three times |

The lists answer in under half a second. The connection of falcone and falcone-serverless shows "Nothing is said to be replaced" and offers no service, because neither list has one yet. Coverage counts no part apart, and "Needs you" has no row of a replacement.

**What is yours to do**, in this order, on falcone's Connections page: add Knative to "Services of this project" (it is the fourth proposal); on the connection to falcone-serverless say that it replaces Knative, as "planned" first; look at what that touches; press "Sort"; and move the replacement to "migrating" when the work on Knative is to stop.

**S3 to S6 on live, the same day.** Deployed with migrations 0103 to 0105. Read, and nothing pressed: every project answers "no replacement" in under a second; the page of all projects and falcone's Dashboard show no card, which is right while nothing is said to be replaced; "Replaced services: sorting what names them" is among the checks Reviews, Settings can start by itself, and is off; the Connections page still shows falcone's twenty proposals and no service on its list. No page answered with an error.

Nothing of S2 to S6 can be read with real records before the first step is taken, and that step is yours: put Knative on falcone's list and say on the connection that falcone-serverless replaces it.

## Decisions needed

None blocks S0. These are taken as recommended unless you say otherwise:

| # | Question | Recommended |
| --- | --- | --- |
| 1 | Is work on the old service held as soon as a replacement is said, or only from the stage "migrating"? | From "migrating". "Planned" shows what it would touch and holds nothing, so that you can look before anything stops |
| 2 | Is a superseded Issue closed, or kept open with a label? | Closed as not planned, with the comment. An open issue invites work |
| 3 | Where is a rewritten record kept: in falcone, or moved to the new project? | Where the work is done. If falcone-serverless has to build it, it is proposed there and closed in falcone with a pointer |
| 4 | Are the labels written to GitHub? | Yes, in the approved batch: `replaced: knative` on what is held, `service: falcone-serverless` on the migration. They are what someone sees who works from GitHub |
| 5 | May the sorting be applied without asking where both models agree? | Only what changes nothing in substance: the tag and "in passing". Closing and rewriting always wait for you (26 November) |
| 6 | Bugs of the old service | Kept until cut-over, fixed by severity, closed at retirement as not going to be fixed, with the reason |

## Not proposed

- **The platform deciding that something is replaced.** It can show that two projects do the same thing; saying which goes is yours.
- **Deleting records.** Superseded work is closed, with its reason. It stays readable.
- **Changing code.** Removing the old service from the repository is written as Issues and done by the flows that deliver issues, not by this process.
