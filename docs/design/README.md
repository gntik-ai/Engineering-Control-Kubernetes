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
