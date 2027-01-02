# Deployment

Engineering Control is deployed to the cluster by Argo CD from this directory.

| Path | What it is |
| --- | --- |
| `base/` | Kustomize manifests for the platform: namespace, PostgreSQL (CloudNativePG), bootstrap Jobs, console, launcher, the sandboxes' proxy, the supervisor's tools, the gateway, the chat channel |
| `sandboxes/` | The namespace the sandboxes run in: its rules, its quota, what may act in it |
| `monitoring/` | For a cluster with the Prometheus operator: what reads the platform's numbers, and the alert rules |
| `registry/` | A one-template Helm chart that creates the image pull Secret from parameters held in Argo CD |
| `argocd/` | The Argo CD project and applications, as applied |

## What is deployed

| Wave | Resource | Purpose |
| --- | --- | --- |
| −2, −1 | Namespace, settings, service accounts, role, network policies | Everything the rest needs |
| 0 | The PostgreSQL cluster; Job `bootstrap-secrets` | The platform's database; the Secret with the console's session key and the key of the sandboxes' grants, generated in the cluster |
| 1 | Job `migrate-database` | `alembic upgrade head` |
| 2 | Job `bootstrap-admin-password` | First console password, stored in the Secret `engineering-control-admin` |
| 3 | Console, launcher, the sandboxes' proxy, the supervisor's tools, the gateway, the chat channel | The platform's six processes |
| 5 | Certificate and Ingress for `ade.musematic.ai` | The console over HTTPS; the only route from outside the cluster |

The six processes, and what each is for:

| Process | What it does | Holds |
| --- | --- | --- |
| Console (`engineering-dashboard`) | The pages and their API; keeps the backlogs in step with GitHub | The session key, the GitHub App's key, an identity that may write sign-ins into the sandbox namespace |
| Launcher (`engineering-launcher`) | Drives every run: starts each step as a pod in the sandbox namespace, reads what it did, decides what comes next by the run's flow | The GitHub App's key, the grant key, an identity that may act on pods in the sandbox namespace |
| Proxy (`engineering-egress`) | The sandboxes' only way out: opens tunnels to named hosts | The grant key |
| Tools (`engineering-tools`) | What the supervisor may read and do, called from the sandbox of its turn | The GitHub App's key |
| Gateway (`engineering-gateway`) | Sends on to Anthropic or OpenAI what the client of an agent asks, when the step is paid by an API key | The key that opens API keys, the grant key |
| Chat (`engineering-chat`) | The administrator's way in from Telegram | The bot's token |

A run's state is the run's record in the database, and nothing else holds a copy of it:
the launcher writes it, the console and the chat channel read it. There is no workflow
engine beside the launcher and nothing to reconcile.

## Who reaches what

Only the console is reachable from outside. The ingress controller runs on a node's own
network, so a network policy lets the cluster's nodes, by address, reach the console's HTTP
port; no pod outside the namespace can. Every other port and every other pod accepts
connections from its own namespace only, with three exceptions that `base/network-policy.yaml`
spells out: a sandbox whose step may reach out reaches the proxy, the sandbox of a
turn of the supervisor reaches the tools, and the sandbox of a step that is paid by an
API key reaches the gateway. A sandbox reaches nothing of the cluster itself, unless its
project was given a namespace to work in: then it reaches the cluster's API and nothing
else ("A namespace of the cluster for a project", below). The node addresses are listed in
`base/network-policy.yaml` and, for the sign-in counter, in `base/configuration.yaml`; both
change if a node is added or renumbered.

## The platform's node

The platform's own pods, the bootstrap Jobs included, run on one node and share it with no
other workload: `node-controller`, chosen by the administrator. (The sandboxes' proxy is the
exception, below.) They ask for the label `engineering-control/platform=true` and are the
only ones that tolerate the taint of the same name. The administrator sets both, before a version with this rule is synchronised:
without a node that carries the label, every pod of the platform waits.

```bash
kubectl label node node-controller engineering-control/platform=true
kubectl taint node node-controller engineering-control/platform=true:NoSchedule
```

What tolerates every taint, such as the agents that collect logs and metrics from each
node, runs there as well.

The sandboxes' proxy (`base/egress.yaml`) does not follow this rule: it stays on a node near
the sandboxes, so that their traffic takes no detour and leaves from the same address as
before.

The database follows the rule too, and its data is on that node's disk. To move it, a second
copy has to be built on the other node and made the primary first: under a changed rule alone
it would wait for a disk it cannot reach.

## The sandbox node

Runs execute code the platform does not control, so sandboxes get a node to themselves:
`aibot`, chosen by the administrator. Every pod of the platform and both databases refuse
that node, by its name and by the label `engineering-control/sandbox`; the name can be
dropped from the rule once the node carries the label. The label and, when nothing else
needs the node any more, the taint are set by the administrator:

```bash
kubectl label node aibot engineering-control/sandbox=true
kubectl taint node aibot engineering-control/sandbox=true:NoSchedule
```

The taint keeps every other workload off the node. Pods already there keep running until
they restart; one with data on the node's disk cannot come back afterwards, so move it first.

A node that joins the cluster again as a new node comes back without the label and the
taint. Runs then wait with "Waiting for a place on the sandbox node" and the scheduler's
words "didn't match Pod's node affinity/selector"; the platform adds that this is the
sandbox node being away or having lost its label. Set both again with the two commands
above.

To have the node bring both along whenever it joins, tell its k3s agent, on the node
itself, and restart it. The agent applies them when the node registers:

```bash
sudo tee -a /etc/rancher/k3s/config.yaml <<'CONFIG'
node-label:
  - engineering-control/sandbox=true
node-taint:
  - engineering-control/sandbox=true:NoSchedule
CONFIG
sudo systemctl restart k3s-agent
```

### Where the sandbox node keeps its volumes

Each run's workspace and each account's home is a volume of the cluster's local storage,
which on k3s is a folder under `/var/lib/rancher/k3s/storage` on the node, so on its root
disk. A run's workspace reaches 13 GB and more, and the cluster ends pods and refuses new
ones once the root disk is nearly full ("The node was low on resource:
ephemeral-storage", then "untolerated taint" for pods that wait). On `aibot` the large
disk is mounted on `/home`, so the folder lives there and is bound back to its old path.
Nothing in the cluster changes: the storage class, the volumes and their paths stay as
they are.

Done on the node itself, with no run working (cordon first, and check that `/home` is
not mounted `noexec`, since runs execute what they build in their workspace):

```bash
findmnt -no OPTIONS /home
kubectl cordon aibot
sudo mkdir -p /home/k3s-storage
sudo rsync -aHAX --numeric-ids /var/lib/rancher/k3s/storage/ /home/k3s-storage/
sudo mv /var/lib/rancher/k3s/storage /var/lib/rancher/k3s/storage.old
sudo mkdir /var/lib/rancher/k3s/storage
echo '/home/k3s-storage /var/lib/rancher/k3s/storage none bind 0 0' | sudo tee -a /etc/fstab
sudo mount /var/lib/rancher/k3s/storage
df -h /var/lib/rancher/k3s/storage
kubectl uncordon aibot
```

`df` has to name the large disk. A pod that was running with a volume from that folder
still holds the old one: restart it, and delete `storage.old` only afterwards. The
node's condition `DiskPressure` goes back to `False` a few minutes after the disk has
room (`kubectl describe node aibot`).

Images and each step's `/tmp` stay on the root disk, and so does whatever else the
machine keeps there: on `aibot` most of the root disk was Docker's own cache under
`/var`, which the cluster neither uses nor cleans. A volume the platform lets go is
deleted from the node by a helper pod of the storage provisioner, and a node under disk
pressure does not take that pod: folders named
`pvc-..._engineering-control-sandboxes_run-...` that no volume in the namespace answers
to (`kubectl -n engineering-control-sandboxes get pvc`) are leftovers of such hours and
can be removed by hand.

## The GitHub App

The platform acts on GitHub through the organisation's GitHub App "Engineering Control". Its
app id, client id and installation id are settings in `base/configuration.yaml`. Its private
key and client secret are in the Secret `engineering-control-github-app`, which the
administrator creates and which is not in this repository:

```bash
kubectl -n engineering-control create secret generic engineering-control-github-app --from-file=private-key.pem=/path/to/key.pem --from-literal=client-secret='...'
```

The app needs these permissions on the repositories: Contents (read and write), Pull
requests (read and write), Issues (read and write for approved workspace publication and closure), Metadata (read), and, for the tasks
that wait for GitHub's checks and merge, Checks (read) and Commit statuses (read). A
permission added later has to be accepted for the organisation before it counts
(GitHub → the organisation's Settings → GitHub Apps → Engineering Control → Review
request). Every token the platform asks for names only what that one action needs and is
revoked when the action ends.

A pull request the platform opened is merged by the platform, once every check of
GitHub's on it is green; the checks are read again right before the merge. Nobody should
merge one by hand. The platform cannot stop that: GitHub does, where the branch requires
status checks (the repository's Settings, Branches or Rules). The card "Without asking
you" of a project reads the branch's protection and rulesets (Contents and Metadata,
read) and says whether a merge by hand is stopped there.

The console, the launcher and the supervisor's tools mount it, and only the private key.
With it the console lists the repositories the app is installed on and reads their open
issues for the backlog, using a token limited to reading metadata and issues; the launcher
checks a repository out for a run and publishes a change the administrator agreed to. It reads the issues of every project every
fifteen minutes (`ENGINEERING_BACKLOG_SYNC_MINUTES`; zero leaves it to the Sync button).

## Estimated project cost

Project Home estimates daily EUR cost for measured sandbox steps, repository analysis and planning. It uses the recorded account or client USD estimate when available, including a subscription client’s reported usage equivalent, and otherwise applies the account's per-million-token model rates to measured input, output and cached tokens. Earlier imports retained only a daily token total. When the last recorded provider and model have an unambiguous tariff, their estimate assumes half input and half output tokens. Days with incomplete pricing identify the unpriced tokens.

The console refreshes the European Central Bank's USD-per-EUR reference rates every six hours. Each UTC day uses the latest published rate on or before that date. The console keeps the last successful rates in memory and ships dated references for offline startup. For dates preceding all available references it uses the earliest available one. The daily figures table shows the exchange rate and its observation date. [ECB reference series](https://data.ecb.europa.eu/data/datasets/EXR/EXR.D.USD.EUR.SP00.A)

## Finalized project billing

The statistics API also provides separately recorded finalized EUR totals attributed to a single project. An operator can ingest a normalized JSON Lines export from the billing feed inside the console pod.

```bash
kubectl -n engineering-control exec -i deploy/engineering-control-console -- \
  engineering-ctl billing import-finalized < finalized-project-days.jsonl
```

Each line has the fields below.

| Field | Value |
| --- | --- |
| `project` | Existing project identifier, such as `falcone` |
| `day` | UTC billing date in YYYY-MM-DD format |
| `currency`, `status`, `basis` | `EUR`, `finalized`, `project_day_total` |
| `amount` | Source total as a decimal string, up to six fractional places. A confirmed zero or a credit is valid. |
| `source`, `reference` | Feed name and a unique stable upstream reference for the project-day |
| `revision` | Positive integer. A correction uses the same reference and a higher revision. |

The transaction validates the complete export. Replaying the same records leaves totals unchanged. Missing billing records produce a null billed amount in the API. Each recorded charge includes its source and reference.

## Rules the manifests keep

`tests/test_deploy_manifests.py` fails if a pod could run as root, write its root
filesystem, keep a capability, or hold a cluster identity it does not need; if the image is
not pinned to a commit; or if a Secret value is committed. `tests/test_health.py` fails if
a process with a loop could stand still without being restarted, or if an alert rule is
written on a number the platform does not say.

## Releasing a version

CI builds the image for every commit, boots it, and pushes it tagged with the commit.
Deploying is changing `newTag` in `base/kustomization.yaml` to that commit and synchronising
the application.

## Replacing a database

The processes read the database address and password once, when the pod starts. If a
PostgreSQL cluster is deleted and created again, its password changes: wait until the old
cluster is gone before synchronising (otherwise the synchronisation fails with "is missing,
it might have been deleted"), then restart the deployments so they read the new password.
The console's first password stays the same: the Job applies the one already stored in the
Secret `engineering-control-admin` to the new, empty database.

## Backups of the database

The database is one copy on one disk. `deploy/backup` keeps a dump of every night at another
place, and proves once a week that the newest one can be restored:

| CronJob | When (UTC) | What it does |
| --- | --- | --- |
| `engineering-control-backup` | Every day, 02:30 | Dumps the database, reads the dump back in full and compares its tables with the database's. Only then the dump gets its name and older ones are deleted |
| `engineering-control-restore-test` | Sundays, 04:30 | Restores the newest dump into an empty PostgreSQL inside its own pod and counts the rows of every table again. Fails if that dump is older than 36 hours |

- **Where.** On the disk of the node `kind`, at another site than the database. A dump is
  about 520 MB; the 14 newest and the first of each of the last 6 months stay, about 10 GB.
- **What can be lost.** What was written since the last night. Losing less takes the
  database's own log, archived continuously to an object store: not set up.
- **What a dump holds.** Everything the database does, not encrypted a second time. The files
  can be read by their owner only, and by whoever is root on that node.
- **What it does not hold.** Any Secret of the cluster. The API keys kept in the database are
  encrypted with a key from `engineering-control-secrets`, and the accounts' sign-ins are
  Secrets of the sandbox namespace: if the cluster is lost too, the keys have to be entered
  again and the accounts signed in again.

It is not part of `base`, and synchronising the platform does not touch it. Set it up once:

```bash
kubectl apply -k deploy/backup
kubectl -n engineering-control create job --from=cronjob/engineering-control-backup backup-first
kubectl -n engineering-control logs -f job/backup-first
```

The first run creates the volume. The cluster's class deletes a volume's files together with
its claim, so tell it to keep these:

```bash
PV=$(kubectl -n engineering-control get pvc engineering-control-backups -o jsonpath='{.spec.volumeName}')
kubectl patch pv "$PV" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
```

Then prove it once by hand, instead of waiting for Sunday:

```bash
kubectl -n engineering-control create job --from=cronjob/engineering-control-restore-test restore-first
kubectl -n engineering-control logs -f job/restore-first
```

**Whether it still works.** Nobody is told by itself unless the cluster's alerts are sent
somewhere: `deploy/monitoring/backup-rules.yaml` raises one when the last good dump is older
than 36 hours or the last good restore test older than 8 days. To look by hand:

```bash
kubectl -n engineering-control get cronjob,job
```

### Restoring a backup

This replaces what the database holds with the dump's contents. Start the pod that sees the
dumps, and choose one:

```bash
kubectl apply -f deploy/backup/reader.yaml
kubectl -n engineering-control wait --for=condition=Ready pod/backup-reader --timeout=5m
kubectl -n engineering-control exec backup-reader -- ls -l /backups
```

Stop the services, restore, and start them again. `restore.sh` checks the dump first, refuses
while a service is still connected, and replaces everything in one transaction: if it fails, or
the connection breaks, the database stays as it was.

```bash
kubectl -n engineering-control scale deployment --all --replicas=0
kubectl -n engineering-control exec backup-reader -- bash -c "$(cat deploy/backup/restore.sh)" restore NAME_OF_THE_DUMP
```

Only when it says "restored":

```bash
kubectl -n engineering-control scale deployment --all --replicas=1
kubectl -n engineering-control delete pod backup-reader
```

If the dump is from an older version of the platform, synchronise instead of scaling up: the
Job `migrate-database` brings the database up to date before the services start.

If the database itself is gone, let the operator create a new, empty one first ("Replacing a
database"), then restore the same way.

## The first password

After the first synchronisation the initial console password is in the Secret
`engineering-control-admin`, key `initial-password`, in the `engineering-control` namespace:

```bash
kubectl -n engineering-control get secret engineering-control-admin -o jsonpath='{.data.initial-password}' | base64 -d
```

## The sandbox namespace and the accounts

`deploy/sandboxes` is a second Argo CD application (`deploy/argocd/sandboxes-application.yaml`)
for the namespace `engineering-control-sandboxes`. The cluster refuses any pod there that is
not unprivileged in every respect (pod security level "restricted"), and a network policy
denies all traffic in and out until a rule allows it. Nothing runs there by manifest: the
platform starts one sandbox per run.

A subscription account is a record in the database and a Secret in that namespace, named
`account-<id>`. The administrator signs an account in on their own computer with the
provider's client and pastes the result in the console (Accounts → Sign in):

| Subscription | Client | What is pasted | How a sandbox uses it |
| --- | --- | --- | --- |
| Claude | Claude Code | the token `claude setup-token` prints | as `CLAUDE_CODE_OAUTH_TOKEN` |
| ChatGPT | Codex | the content of `~/.codex/auth.json` after `codex login` | as the sign-in file of the account's Codex home, which Codex renews in place |

Anything that looks like an API key is refused for a subscription account. The console's
pod has an identity of its
own for this one purpose (`engineering-control-console`, a token valid for an hour, mounted
explicitly). In the sandbox namespace it may create, replace and delete Secrets; it cannot
read one back or list them, and in its own namespace it may do nothing. What was pasted
goes from the browser to the console to the cluster and is not written to the database or
to the activity record.

### Accounts with an API key

Beside the two subscriptions, a model can be asked over a provider's API, paid by use.
An account of this kind holds one API key (Accounts → Add account → a kind marked "API
key" → Enter key):

| Provider | Address the key is used at |
| --- | --- |
| Anthropic API | `api.anthropic.com` |
| OpenAI API | `api.openai.com` |
| OpenRouter | `openrouter.ai` |
| Google Gemini API | `generativelanguage.googleapis.com` |
| DeepSeek | `api.deepseek.com` |
| Qwen | `dashscope-intl.aliyuncs.com` (international) or `dashscope.aliyuncs.com` (China) |
| GLM | `api.z.ai` (international) or `open.bigmodel.cn` (China) |
| Kimi | `api.moonshot.ai` (international) or `api.moonshot.cn` (China) |

The address is chosen from that list and never typed, so a key is sent nowhere else. A
key works at the address it was made for.

The console refreshes model catalogs from active API accounts on startup and daily.
Choose **Refresh models** in a project's analysis wizard to check immediately. This
reads the providers' model lists and preserves the current import stage and selection.

Google's is the Gemini API of Google AI Studio (a key from aistudio.google.com → API
keys), asked at the address where it accepts the same kind of request as OpenAI. Vertex
AI, which signs in with a Google Cloud account and not with a key, is not supported. The
list of models a Google key reaches also holds models that do not answer questions
(embeddings, images); a task names one that does, without the `models/` Google writes
before a name.

Where the key is kept differs from a subscription's sign-in, because no sandbox may ever
hold it:

- The key is sealed (AES-GCM) with one of the platform's own generated secrets
  (`model-keys.key` in the Secret `engineering-control-secrets`, made by the bootstrap
  job) and stored in the account's record in the database. A copy of the database alone
  opens nothing, and a key sealed for one account does not open in another's record.
- The console seals a key when it is entered. The launcher opens it for the moment a
  model is asked. Neither writes it to a log, the activity record or a run.
- No pod of the sandbox namespace is given it. An agent in a sandbox works with a
  subscription, or, where its task says so, is paid by a key it never sees ("An agent
  paid by an API key", below).

When a key is entered the provider is asked at once which models the key reaches. That
costs nothing and shows whether the key is accepted; "Ask for its models" does it again.
An account whose key the provider refuses says "New key needed" and waits in the inbox.

**What the models cost** is kept with the account: per model, US dollars per million
tokens read, written and, if the provider prices it apart, read again from its cache. A
call on a model with a price shows what it cost; without one it is counted in tokens
only.

OpenRouter supplies token and per-request tariffs through its Models API. Its native Decisions endpoint and its chat endpoint have separate capabilities. OpenAI Decisions has an endpoint-specific tariff. For the other integrations the prices are read from two
lists that are kept in public: models.dev, which tells a provider's addresses apart (Qwen
costs something else at its Chinese address than at the international one), and, for a
model the first does not have, LiteLLM's list on GitHub. **Refresh on the Accounts page
reads them**, and puts the list price in for every model an account's key reaches that
a list has one for. The page then says how many models are priced and how many prices
are new or changed. Pressed again within ten minutes, what was read is used again.

- These are list prices. A price that depends on the size of the prompt, on a region or
  on a contract is not in the lists: the first price of the model is taken.
- **A price you write is yours** (Change → What its models cost). One you change or add
  there is kept as it is and never replaced by Refresh; delete its line to have the list
  price again. A line you leave as the list had it stays the list's and is kept up to
  date.
- A model neither list knows keeps what it had, and the page says how many those are.
- If neither list can be read, the page says so and the prices stay as they were. The
  console reads `models.dev` and `raw.githubusercontent.com`; nothing is sent to them.
- The discount of a batch and what a provider charges more for keeping a token in its
  cache are not prices of the list: the platform applies them itself.

### An agent paid by an API key

An agent works in a sandbox through its client: Claude Code or Codex. By default the
client is signed in to a subscription. Every task an agent works in has the setting
**Paid by**, with two choices:

- **The subscription** (the default): as before.
- **An API key, through the gateway**: the same client, the same sandbox, the same
  prompt, but what it asks its provider is paid by the token, by an account with an API
  key. Anthropic's key pays for Claude, OpenAI's for ChatGPT, and no other pairing
  exists: neither client is supported by its maker with another company's models.

So the subscription and the key stand side by side, per task: the agent that implements
may be paid by a key while the one that reviews stays on its subscription, and a flow can
be tried both ways in the lab.

The key never enters the sandbox. What happens instead:

1. The launcher gives the step an account with a key of the right company, as it would
   give it a subscription: ready, not paused, not over its limit of sandboxes. With none
   free the step waits and says what it waits for.
2. The sandbox gets no sign-in and no volume of an account. Its client is told the
   address of the gateway (`base/gateway.yaml`) and given a **grant**: a signed line that
   names that account and that step. Claude Code takes them as `ANTHROPIC_BASE_URL` and
   `ANTHROPIC_AUTH_TOKEN`; Codex as a provider of its own configuration whose key is read
   from the environment.
3. For every request the gateway checks the grant's signature, that the step is running
   and that the account is the step's, opens the sealed key, and sends the request on to
   `api.anthropic.com` or `api.openai.com` with the key in place of the grant. The answer
   goes back as it comes, streamed, with the provider's own status and headers. No other
   address can be reached through it, whatever the request says.
4. When the step ends the grant is worth nothing, whatever time is left on it (four
   hours at most). A grant for one step opens nothing for another.

A sandbox can reach the gateway only if its step is paid by a key (the label
`engineering-control/gateway: client`, and the two network policies named `gateway` and
`gateway-client`), and each request still needs the grant. The gateway writes nothing to
the database and logs no header and no body: one line per request with the provider and
the status.

What such a step used is shown with the account's name. Its cost is what Claude Code
itself works out for the conversation, at Anthropic's prices; for Codex, which says no
cost, it is the tokens at the prices written on the account, when the task names its
model and the account has a price for it. A step on a subscription shows tokens only, as
before.

Three things to know:

- **Limits.** A key has its own limits at the provider (requests and tokens a minute).
  The client waits and tries again as the provider tells it; if it gives up, the step
  fails like any other and the account is marked as limited for a while.
- **A key that is refused.** The account says "New key needed" and waits in the inbox,
  as when a model is asked directly.
- **Without the gateway.** An installation with no `ENGINEERING_GATEWAY_URL` fails such
  a step at once and says so, instead of leaving it waiting.

```bash
kubectl -n engineering-control logs deploy/engineering-control-gateway --tail=50
```

`gateway_refused` with status 401 is a grant that is not valid or whose step has ended;
403 is a grant used for the other provider; `gateway_unreachable` is the provider not
answering.

## The start page

The console opens on **Dashboard**. From top to bottom it shows:

- **Resolved issues**, day by day: the items of the backlog that were done on each day.
  An item counts on the day it was done, whoever did it: a run that merged its pull
  request, GitHub, where its issue was closed, or you, marking it as done. An item that
  is opened again does not count any more. The day is kept with the item
  (`backlog_items.done_at`, migration 0047); an item that was done before that migration
  is dated by when it was last changed.
- **Spend**, day by day: what the calls over an API cost, in US dollars at the prices
  written on the accounts, on the day each step ended. Work done on a subscription has
  no price of its own and adds nothing; neither does a model whose price is not written
  on its account.
- **Runs under way**, on the left: the runs that have not ended, the newest first:
  waiting to start, running, or waiting for you. The supervisor's turns are not runs.
- **Queues**, on the right: the queues that are under way first, then the ones that
  finished last.

The period is the last 30 days, or the last 14 or 7: never more than a month. A day is a
day where you are: the console tells the platform how far its clock is from UTC. Pointing
at a day says its number, and so do the arrow keys once a chart has the focus; **Show as
table** gives the same days as a table. The page reads again every half minute.

`GET /api/dashboard/start?days=30&minutes=60` is what it reads: `minutes` is how far
ahead of UTC the days are counted.

## Runs and the launcher

A run is work done in sandboxes: a sequence of steps, each step one pod of the sandbox
image in the sandbox namespace. The launcher (`engineering-control-launcher`, one replica)
is the only part of the platform that starts pods. Every few seconds it looks at each run
that is not finished and does what its current step needs next: lease an account and start
the pod, look at how the pod is doing, or read its result. Everything it knows is in the
database and in the cluster, so restarting it loses nothing.

What a sandbox is (`src/engineering_control/sandbox/pods.py`):

- user 10002, read-only root filesystem, no capabilities, no privilege escalation, the
  default seccomp profile: what the namespace's "restricted" level demands, and the cluster
  refuses anything less;
- no identity towards the cluster (no token is mounted) and no list of its services;
- only on the node labelled `engineering-control/sandbox=true`, whose taint it alone
  tolerates;
- an hour's deadline at most per step, a memory and a processor limit;
- mounted into it: an empty home and `/tmp`, the run's workspace, and for a step that works
  with a subscription the Secret of the one account leased to it. A ChatGPT account also
  gets a small volume of its own, where Codex keeps the sign-in it renews;
- the network: a step labelled `engineering-control/egress: internet` may open connections
  to the platform's proxy and to nothing else (see "The sandboxes' way out" below). A step
  without the label reaches nothing.

The launcher's identity (`engineering-control-launcher`) may, in the sandbox namespace
only, create, read and delete pods, read what they printed, and create and delete volume
claims. It cannot read a Secret: a sandbox gets its account's sign-in because the pod names
the Secret, not because the launcher has seen it.

A run's volume is deleted when the run ends, with one exception: the volume of a run of
work that failed is kept, so that the run can be taken up again where it failed. It is kept
for 72 hours (`ENGINEERING_SANDBOX_FAILED_VOLUME_HOURS`, 0 to 168; 0 keeps none), and at
most eight are kept at a time (`ENGINEERING_SANDBOX_FAILED_VOLUMES`, 0 to 20): first the
runs that opened no pull request, whose work is nowhere else, then the newest.
The launcher looks once a minute and deletes what is past either. With the defaults that is
at most 80 GiB of the quota's 400 beyond what running runs hold. The launcher cannot list
volume claims, so what is kept is written in the table `kept_volumes`; a claim whose row
was lost (a database restored from an older copy) is not found by it and is deleted by
hand: `kubectl -n <sandbox namespace> get pvc -l engineering-control/run`.

At most five steps run at the same time, over all runs
(`ENGINEERING_SANDBOX_PARALLEL_STEPS`); a step beyond that waits and says so. Behind that
number the namespace has a quota (`deploy/sandboxes/quota.yaml`): seven pods, 38 GiB of memory
and 24 processors in limits, for a node of 12 processors, 30 GiB and 440 GiB of disk: five of
the largest steps (4 processors, 7680 MiB) fit, and the node shares its processors out among
them. The memory limits together are above what the node has, because steps were measured to
use far less (the numbers are in that file); when steps are ended for memory below their own
limit, go back to four steps and 30 GiB, or add a node. A run that was put in front, under Calls, gets the next free sandbox as well, before
older runs.

An account is leased to a step for as long as the step runs; the number of running steps
per account never exceeds the account's "sandboxes at once". The first kind of run is
trying an account (Accounts → Try it): one sandbox asks the account's client a trivial
question, and the account becomes ready, limited until a time, or in need of a new sign-in.

The sandbox image a run uses is pinned in `base/kustomization.yaml` by a patch, to the same
commit as the control plane's image; `deploy/registry` puts the pull Secret into both
namespaces.

## The sandboxes' way out

A sandbox has no name server and no route to any address but one: the proxy
`engineering-control-egress` in the control plane's namespace (`base/egress.yaml`,
`src/engineering_control/sandbox/egress.py`). The launcher looks the proxy's service up and
sets `HTTPS_PROXY` in every step that may reach out; the clients, git and the package
managers all honour it.

The proxy does one thing: asked for `CONNECT host:443`, it opens a tunnel when the host is
on its list and the name resolves to a public address, and refuses otherwise. Plain HTTP,
any other port, an address instead of a name, a host that is not listed, and a listed name
that points into the cluster or a private network are all refused. It does not read what
goes through a tunnel: that is TLS between the sandbox and the host, and the proxy holds no
key and no sign-in. Network policy backs it on both sides: only sandboxes with the label
reach the proxy, and the proxy itself reaches name resolution and public HTTPS only.

The cluster's network rules learn of a new pod a moment after it has started, and until
then the proxy refuses it. So every step first waits until it can reach the proxy
(`sandbox-step`, up to a minute) and says in its output when it had to; a step that
checks a repository out in its first milliseconds would otherwise fail with "Couldn't
connect to server".

The list is the setting `ENGINEERING_SANDBOX_EGRESS_HOSTS` (a JSON list; a leading `*.`
names every host under a domain). Its default, in `src/engineering_control/config.py`,
holds the two subscriptions' hosts (`api.anthropic.com`; `chatgpt.com`, `auth.openai.com`,
`api.openai.com`), GitHub's hosts for checking out, and the npm, PyPI, crates.io,
Go module, Maven Central (`repo1.maven.org`) and NuGet (`api.nuget.org`) registries, with
`builds.dotnet.microsoft.com` for the .NET SDK itself. It also holds the two hosts
Playwright fetches its browsers from
(`cdn.playwright.dev`, `playwright.download.prss.microsoft.com`), for the step that adds
a project's browser to a run ("Add to the sandbox"), and `static.rust-lang.org`, where
the same step fetches rustup and the Rust toolchain for a project written in Rust. `get.helm.sh` is where the same step fetches Helm, for a project whose charts are rendered and linted with it; the archive is checked against its release's sum. For Go that is three hosts: the module proxy, the checksum database,
and `storage.googleapis.com`, where the module proxy sends a request for a large module
(without it `go mod download` fails with "Proxy Authentication Required" on such a
module, as `musematic`'s did). It is a host anything can be stored on, like GitHub's;
taking it off the list is taking Go projects with large modules out. When a project
needs another host, the proxy's log says which:

    kubectl -n engineering-control logs deploy/engineering-control-egress | grep egress_refused

Add the host by setting `ENGINEERING_SANDBOX_EGRESS_HOSTS` in `base/configuration.yaml` to
the whole list, and release.

One kind of host is never on the list: where a project's own application runs, which a
step that looks at the application in a browser has to reach. The launcher gives such a
step a grant for the hosts the project names, good for the step's time and signed with a key that only
the launcher and the proxy hold (`egress-grant.key` of the service Secret, which the
bootstrap job generates). The browser presents the grant with its tunnel request; the
proxy checks the signature, the host and the time, and knows nothing of projects. The
address has to be https and resolve to a public address like any other: a grant does not
open a way into the cluster. Without the key no grant is given or honoured.

### A namespace of the cluster for a project

Tests that need a cluster (a pod started, an account and its role installed, a service of
another product called) cannot run in a sandbox that reaches nothing of the cluster. A
project can therefore be given one namespace to work in. Three things have to say so, and
each alone gives nothing:

1. `sandboxes/cluster-access.yaml` holds, for the namespace, an account of the sandboxes'
   namespace (`namespace-<name>`), a binding in the namespace that says what the account may
   do there, and the rule that lets a sandbox with the label
   `engineering-control/cluster: api` reach the cluster's API. `argocd/project.yaml` lists
   the namespace as a destination, since the binding is deployed there.
2. `ENGINEERING_SANDBOX_CLUSTER_NAMESPACES` in `base/configuration.yaml` (a JSON list)
   offers the namespace to the console.
3. The administrator chooses it on the project's page, under "What its runs are given",
   and confirms with the password.

From the next step on, the sandbox of every step of the project's runs that works on the
run's volume is that account: the cluster mounts its token, and the step finds a sign-in
at `KUBECONFIG` (`/home/agent/kubeconfig`) that names the API by address, the cluster's
certificate and the token's file, with the namespace as the one it works in. kubectl is
added to the run (`dl.k8s.io` is on the proxy's list for that). A turn of the supervisor
and a run's workbench are never given it.

Today one namespace is offered: `in-falcone-staging`, where Falcone's staging is installed,
for falcone-serverless and falcone-workflow. The account is bound to the cluster's role
`admin` there. That is everything in that namespace and nothing outside it, and it means
that what runs in those sandboxes, agents included, can read the namespace's Secrets and
change what is installed there. To see what the account may do, and to take it away:

    kubectl auth can-i --list -n in-falcone-staging \
      --as system:serviceaccount:engineering-control-sandboxes:namespace-in-falcone-staging
    kubectl -n in-falcone-staging delete rolebinding engineering-control-sandboxes

Taking the namespace away on the project's page holds from the next step; removing the
binding from `sandboxes/cluster-access.yaml` and releasing takes the right away for good.
What the runs left behind carries a label of their own; the projects' tests clean up after
themselves, and after a step that was killed something can be left:

    kubectl -n in-falcone-staging get all,cm,secret,sa,role,rolebinding -l falcone.test/run

The API's address is written twice in the network rule: as the service (`10.43.0.1:443`)
and as what stands behind it (`100.64.0.1:6443`). If the control plane is renumbered, the
second changes (`kubectl -n default get endpoints kubernetes`).

## The supervisor

Open **Supervisor** directly below **Dashboard** for the current project's conversation.
The action targets control which projects that conversation can change. **Check reviews**
reads saved runs, proposals, decisions and evidence, including queued or paused reviews.
You can include all projects in this view. Reading history and polling for review blockers
do not start a review or call a model. The top bar and messaging channel retain the
general conversation.

Under **Global Settings → Supervisor**, the administrator chooses the subscription,
model, reasoning effort, instructions, skills and tool permissions. Each saved definition
is versioned. Workflow proposals show their changes before approval. An assigned
**Supervisor advice** review flow can use a standard model, a reranker, or a native
decision model for issue selection and classification. Specialist requests require
confirmation and identical requests reuse the saved result.

Which model answers, and how hard it reasons before it does, is chosen by provider: in
the supervisor's panel ("Model and reasoning", in force from the next answer and without
the password, because it changes nothing of what the supervisor may do) or on the
Supervisor page with the rest of the definition. The models offered are the ones the
clients pinned in the sandbox image take (`supervisor/definition.py`, `MODELS`): the
families of Claude, and the catalogue built into the Codex client with the reasoning
levels each model has. Another name can be written on the Supervisor page. The choice is
handed to the client as it takes it (`--model` and `--effort` for Claude, `-m` and
`model_reasoning_effort` for Codex); nothing chosen leaves both to the client. Every
choice is a version of the definition, so the record says when the supervisor was on
which model. When the pinned clients are replaced, the list is brought in step with them.

A message is answered by a turn: a run of kind `supervisor_turn` with one step, in a
sandbox like any other, on a subscription account (the first provider named in the
definition, the other when that one is limited or signed out; optionally an account kept
for the supervisor alone). The sandbox holds the provider's client and nothing to work on.
One turn runs at a time; messages that arrive meanwhile are answered together by the next.

What the supervisor can do is decided by the platform, not by its prompt. Its client is
given one tool server: `engineering-control-tools` (`base/tools.yaml`,
`src/engineering_control/supervisor/`), reached directly from the turn's sandbox and from
nothing else outside the control plane. Each call carries a token the launcher issued for
that turn; the platform keeps only its digest, and the token opens nothing once the turn's
sandbox has ended. For every call the service checks, in this order:

- the tool is switched on in the definition the turn runs with;
- what it names exists: a section of the item's own project, an item that is still open;
- whether it has to wait for the administrator: because the definition says so for that
  tool, because the supervisor said it is not sure of a section, because it would change a
  section the administrator chose, or because the supervisor reached its limit of actions
  without asking (40 a turn, 200 an hour).

What waits is in the inbox and in the panel, with Accept and Reject; what was decided is
said in the conversation, so the supervisor reads it on its next turn. Every call is
recorded with its arguments, its reason and what became of it (Supervisor → Record).

The supervisor reads projects, sections with their routing brief, the backlog, queues,
runs, accounts and the inbox; proposes backlog items and queues; routes items to sections;
and starts work on an item, a queue, an audit or a search for enhancements when asked. It
never publishes, approves or touches a sign-in: there is no tool for those.

### Trouble with the work

The platform notices trouble by itself, without a model (`supervisor/operations.py`, on
the launcher's passes): a run of work that failed, a run whose next step has waited more
than 20 minutes for an account or a sandbox, a queue that paused itself after two
failures. Each is an incident, once. For the open incidents the platform asks the
supervisor in a turn of its own, up to five at a time, not while a turn is under way or a
message of the administrator waits, and not more often within an hour than the definition
allows (six by default). The supervisor reads what happened and acts through tools the
platform checks:

| Tool | At once | Waits for the administrator |
| --- | --- | --- |
| Try a failed run again | The cause passes by itself and the supervisor is sure | It is not sure; the work already ran three times within a day; the run failed for a reason trying again does not remove (the implementer could not do it, the reviewer stopped it, protected files, a credential) |
| Stop a run | The run has made no change yet | The run has implemented something, or its change waits to be published: that work would be discarded |
| Skip an item, with the reason recorded on it | The supervisor is sure | It is not sure |
| Return a failed item to its queue | Once per item | After that |
| Try a delivery again with more rounds of correction | The run failed because its three rounds ran out, the supervisor is sure the rounds were converging, and the run had not had the ceiling of five yet | It is not sure; the work already ran three times within a day |
| Pause a project | Three or more runs of the project failed within a day and the supervisor is sure the cause is in the project | Fewer failures, or it is not sure |
| Start or resume a queue, start an item, an audit or a search | Never by default | Always, unless the definition says otherwise |

Five rounds of correction are the most a run has. Only the administrator gives one run more, on
its page under "Change this run", "Rounds beyond the ceiling of five": one to three, for that run
alone, once it has all five. The supervisor cannot. Every round is reviewed, tested and scanned
like any other.

It closes each incident with its diagnosis and its confidence (Supervisor → Trouble). An
incident whose action waits is closed when the administrator has decided. A turn that ends
without an answer is tried once more; after that the incident is the administrator's, in
the inbox. Liveness stays the launcher's: a sandbox that does not start in ten minutes or
runs past its limit is ended whatever the supervisor does. Switching "The supervisor looks
at trouble by itself" off leaves incidents in the inbox and uses no subscription.

A paused project starts nothing: no item, no audit, no search, and its queues wait
without skipping anything; what runs, runs to its end. The administrator pauses and
resumes a project on its page. The supervisor can pause one and never resume it: a
project it paused is in the inbox until the administrator resumes it.

Not built, of the study's section 12.3: learned rules and drafted fixes to prompts and
flows, which need the editable flows of the later phases, and filing a bug against the
platform itself.

## The chat channel

`engineering-control-chat` (`base/chat.yaml`, `src/engineering_control/chat/`) is the
administrator's way to the platform from Telegram. It asks Telegram for what was written
to the bot (long polling), so nothing outside the cluster calls the platform and no route
is opened for it. It answers one account, in a private chat with the bot, and ignores
everyone else without a reply.

Create the bot's token once (the bot is made with Telegram's BotFather; the administrator's
numeric user id is `ENGINEERING_TELEGRAM_ADMINISTRATOR_ID` in `base/configuration.yaml`):

    kubectl -n engineering-control create secret generic engineering-control-telegram \
      --from-literal=bot-token='<the token>'

Without the Secret the process stays up and waits. What the channel carries:

- commands the platform answers itself: `/status`, `/inbox`, `/runs`, `/queues`, `/digest`,
  `/help`;
- anything else written to the bot is a message to the supervisor, in the same
  conversation as the console's panel; its reply comes back to the chat;
- news, each told once: a change that is ready (with a link: publishing needs the
  password and is done in the console), a run that failed, a queue that finished, paused
  or was proposed, an account that needs a new sign-in, and what the supervisor proposed
  and waits for an answer, with Accept and Reject buttons;
- once a day after `ENGINEERING_CHAT_DIGEST_HOUR` (UTC), the digest of the last day: the
  runs started and how they ended, what the supervisor did, what waits.

It reports from the moment it first ran; nothing older is sent.

## Queues and budgets

A queue is items of one project in the order they are to be worked on (Queues; made from
the backlog by selecting items, or proposed by the supervisor with its reasons). It is a
draft until the administrator starts it. The launcher then moves it forward on every pass:
it follows the runs of the items under way and starts the next, as many at the same time as
the queue allows (one to four). An item whose change waits for a decision counts as done
for the queue: approvals collect in the inbox while the queue goes on. An item that cannot
be started (no section, a section without a flow) is skipped with the reason. After two
items in a row failed, the queue pauses itself and says so in the inbox. A queue can be
paused, reordered (drag and drop, or the arrows) and extended while it runs.

Budgets (on the same page) say how much the platform starts by itself: for the whole
platform and for each project, how many runs of work at the same time and how many within
a day; for each account, how many steps within a day. They hold back a queue's next item
and work the supervisor starts. A run the administrator starts from the backlog is their
own decision and is not held back, except that an account past its budget is given to no
step at all. Budgets per component and per risk class follow when items carry those.

The supervisor reads queues, proposes one (always as a draft), reorders a draft it proposed,
and pauses a running queue with its reason. Starting or resuming a queue, and reordering a
queue the administrator made or one under way, wait for the administrator's answer unless
the definition says otherwise.

## Delivering an issue

Backlog → an issue whose section runs the flow "Deliver issue" → Deliver. The run works on
a checkout in a volume of its own (`run-<id>`, deleted when the run ends or waits):

| Step | Sandbox | What happens |
| --- | --- | --- |
| Clone the repository | network, no account | The repository at the project's default branch (or the branch the task names), cloned with a token for that repository's contents only, read-only, revoked when the step ends and never written into the checkout |
| Install the project | network, no account, no token | The project's install commands, in order; the first that fails ends the run |
| Run the tests | no network, no account | The project's test commands once, every one of them, to know what already fails before anything is changed |
| Implement | network, one account | An agent of one subscription (ChatGPT first, Claude when no ChatGPT account is free) changes the code. The platform commits |
| Review | network, an account of the other subscription | Passes the change, asks for changes (back to Implement, three rounds at most) or stops the run |
| Run the tests (again) | no network, no account | The same test commands, compared with before the change: a command that passed before and fails now sends the work back; one that failed before as well does not hold the change back |
| Scan for secrets | no network, no account | What the change added, for anything that looks like a credential; a finding ends the run |
| Collect the change | no network, no account | The change file by file, with its diff, handed back to the platform |

Then the run waits (Inbox, and the run's page): the administrator reads the change and,
with the password, publishes it or discards it. Publishing is done by the launcher through
GitHub's API with a token for that repository (contents and pull requests, revoked
afterwards): one commit on a new branch `engineering-control/issue-<number>-<run>`, and a
pull request. No sandbox ever holds a token that can write, nothing a sandbox produced is
executed by the platform, and no existing branch is moved. The flow "Deliver issue" as it
is shipped merges nothing; a flow merges only when it has the two tasks described under
"Waiting for GitHub's checks and merging". A change that
touches `.github/`, `.claude/`, `.codex/`, `.mcp.json`, `CLAUDE.md` or `AGENTS.md` is refused.

The first three steps, the tests after the change, the scan and Collect the change are
commands and nothing else: no agent, no model and no subscription takes part in them, and the same input
gives the same result. The issue's text reaches the agents marked as material from
outside, with the rule not to follow instructions in it that go beyond the repository.

### What is installed and how a project is tested

The commands that install a project and that run its tests are the project's. They are
shown and changed on the project's page ("Installing and testing"), with the password,
and are run from the next run on; runs under way keep theirs. Until the administrator
writes them there they are the ones of the platform's own file for the project
(`config/projects/<project>.yaml`, block `toolchain`), used when the sandbox image has
the tools it names; "Use the platform's own again" goes back to that file. Writing no
command is a choice too: nothing is installed, or no tests are run, and then only the
scan for secrets guards a change.

"Try them now" on the same card starts a run that clones the repository, installs the
project and runs its tests once, exactly as the next run of any flow would, and ends
there. No agent and no account take part in it, so it uses nothing of a subscription;
it is how commands are checked after they were changed, or before a project's first
delivery. What it follows is not a flow of the library: nothing is assigned to it and
nothing can change it. The run says which commands pass and which fail; one that fails
to install fails the run.

A command is one line, split into words the way a shell splits them and run without a
shell, in the repository's folder: `pnpm install --frozen-lockfile`. A folder in
brackets before it runs it in that folder of the repository: `[web] npm test`. A pipe
or `&&` needs a shell, which is asked for by name: `bash -c "npm run lint && npm test"`.
At most twelve commands of 600 characters each; a command has 30 minutes and a step an
hour.

Three tasks run them, each a step of its own:

- **Clone the repository** takes a branch. Empty, it is the project's default branch;
  named, that branch is cloned and is the one a pull request of the run is opened
  against. A branch that is not there ends the run at the clone.
- **Install the project** runs the project's install commands, or the ones written in
  the task, with the package registries in reach and without the clone's token.
- **Run the tests** runs the project's test commands, or the ones written in the task,
  without network (the sandbox's own loopback works, so tests that start a local server
  run). It is one task for both places a flow has it. Before any agent has changed the
  code it records what passes and what already fails, and ends with `passed` or
  `failed`; both usually lead on, since what matters is what a change breaks. After a
  change it runs the same commands under the same conditions and compares, command by
  command, with what was recorded:

  | Ends with | When |
  | --- | --- |
  | `passed` | Every command passes |
  | `failed` | Something fails that failed before the change as well, or the tests were not run before the change, so there is nothing to compare with |
  | `regression` | A command that passed before the change fails now; its output is given to the task the outcome leads to |

  When the task names its own commands, they are the run's test commands from then on:
  the agents are told of them and a later Run the tests runs them. `failed` does not
  hold a change back in the platform's own delivery, as before; a flow that wants every
  test green before anything is published leads `failed` somewhere else, or nowhere,
  which ends the run.
- **Scan for secrets** scans what the change added for anything that looks like a
  credential, a token or a key. It has one outcome; a finding, or a scan that could not
  run, ends the run.

Run the tests and Scan for secrets took the place of the single task "Test and scan",
which is kept for the flows that have it and is no longer offered.

What tests leave in the checkout is thrown away, by Run the tests and by Test and scan
alike: the files that were not there before the tests and that the repository does not
ignore, and changes to files that were unchanged before them. Without that, a cache or a
report a test wrote would be committed with the next change an agent makes. What was
there before the tests stays, ignored or not: installed dependencies, a virtual
environment. A project should still install outside its checkout what its repository
does not ignore (`../.cache/…` is on the run's volume), as `llmwiki` does with its
Python environment.

The platform's own files name, for each project, what its repository's CI runs and a
sandbox can: `falcone-workflow` and `gntik-ui` (pnpm), `falcone` (pnpm; its tests read
the charts repository, which the installation fetches beside the checkout at the commit
the repository's own CI names), `llmwiki` (pnpm, and Python 3.12 for its worker),
`musematic` (uv with Python 3.12, pnpm, Go), `falcone-serverless` (Rust and Go: not
runnable until the image has Rust). Two things the original ran for `musematic` are not
among its commands: the vulnerability scan, whose database comes from a container
registry a sandbox may not reach, and the regeneration of its OpenAPI file, which
writes a file and judges nothing.

A task's own commands are for a flow that is one project's; a flow shared by several
projects leaves them empty and each project's own are run. The earlier single task
"Check out and install" did all three in one sandbox with the network open, so a test
that needed the network passed there and failed in Test and scan. It is kept for the
flows that have it, runs as before, and is no longer offered in the designer's list.

A subscription that refuses (a limit, a sign-in that is no longer accepted) is recorded on
the account, and the step is given to another account, three times at most.

### Waiting for GitHub's checks and merging

Two tasks of the platform's own, in the group GitHub, for a flow that should go on after
the pull request. Neither uses an agent, a sandbox or a subscription: the launcher asks
GitHub. The shipped flows do not have them; they are added in the designer after Open
the pull request.

| Task | What it does | Settings | Outcomes |
| --- | --- | --- | --- |
| Wait for GitHub's checks | Reads what GitHub's workflows (check runs) and other services (commit statuses) say of the commit the pull request was opened with, every thirty seconds, until all have ended | How long to wait, 5 to 180 minutes (30); whether a pull request on which nothing runs counts as passed (no) | `passed`: every check ended well, skipped or neutral. `failed`: one ended badly, they did not finish in time, or nothing ran and that does not count |
| Merge the pull request | Merges it, naming the commit the checks passed, so a pull request that changed since is refused by GitHub | Squash (default), merge commit or rebase | `ok` |

While the checks run the run stays "running" with what it waits for ("3 of 5 done"), holds
no sandbox and no account, and counts against no queue of agents. Checks that fail end the
run as failed and leave the pull request open; with no way drawn from `failed` that is
where it ends. A merge GitHub refuses (a protected branch that wants a review, a conflict)
ends the run as failed with GitHub's own words; the pull request stays open and can be
merged by hand.

The decision before the pull request says what it decides: in a flow that goes on to
merge, the run's page reads "Publish and merge" and names the branch the change is merged
into once GitHub's checks pass. There is one decision, not two.

If the app may not read checks, the run waits for the administrator after the pull
request is open and says which permission is missing. Once it is granted, "Look at the
checks again" goes on from there; nothing is published twice. "Stop here" ends the run
and leaves the pull request.

### The workbench, and looking at code without an agent

A step in a sandbox of its own takes seconds to start. The tasks that find, read and
run something small are many, so a run that has them gets one sandbox that stays: its
workbench. Four tasks, in the group Code, are carried out there:

| Task | What it does | Outcomes |
| --- | --- | --- |
| Find the files | Finds the files the run is about on a map of the code, with why each is there | `found`, `none` |
| Read the files | Reads the files found (or the ones it names) for the tasks that follow | `ok` |
| Run a command | Runs the commands it names, or the project's test commands, and says whether they passed | `passed`, `failed` |
| Run the related tests | Finds the tests that cover what the run changed and runs only those | `passed`, `failed`, `none` |

No agent and no model takes part in any of them: each is a program with the same answer
for the same input.

**The map of the code** is read from the code itself and kept on the run's volume; only
files that changed are read again. For every tracked file it holds what the file
defines and which files of the repository it imports, and from that who imports a file
and which tests cover it. Python is read with Python's own parser. JavaScript,
TypeScript and Go are read by their import and declaration lines: that is exact for
imports and names, and knows nothing of which function calls which. On the two large
repositories the first map takes 3 seconds (falcone, 3,164 files of code) and 9 seconds
(musematic, 4,668); after that, a fraction of a second.

**Find the files** scores files against the words of the run's item, of what an earlier
task found and of what failed. A word in a file's path or in a name it defines counts
most, a word in its text less, and a word that is in a fifth of the code counts for
nothing. The best files are joined by what they import, what imports them and the tests
that cover them, and by what changed together with them.

**What changes together** is read from the repository's history. Clone the repository
looks at the branch's last commits (300, the task's setting History; 0 reads none) and
keeps the names of the files each one changed, not their content: the history is fetched
beside the checkout without the files, read up to the commit the checkout is at, and
removed again, so the checkout stays one commit deep. A file that changed in the same
commits as one of the best files, at least twice and in a quarter of that file's commits,
is added with the reason ("it changed together with … in 3 of 5 commits"). That finds
what the code does not say belongs together: a schema and the code that reads it, a
translation and its page. A commit that changed more than 30 files counts for nothing.
In the evaluation lab nothing later than the commit a case works at is read. A history
that cannot be read stops nothing; the clone says so, and the run goes by the code alone.

**Read the files** hands the files to the tasks after it; a model that is asked
afterwards is given them. A file longer than allowed is read from its start and says so.
A file outside the repository, or one named like a secret (`.env`, `*.pem`, `*.key` and
the like), is never read.

**Run a command** is a quick look while the work goes on, without the network. It does
not stand in for Run the tests, which a change has to pass before it is published.

**Run the related tests** is the quick look of a change: seconds where the whole suite
takes minutes. What was changed is what differs from the commit the run started at,
committed or not (or the files the task names). The tests are found on the map of the
code, the surest first:

1. a test that was changed itself;
2. a test that imports a changed file;
3. a test named after one (`price.test.ts`, `test_price.py`, `price_test.go` for
   `price.*`), in the same language, the nearest first;
4. for Go, the tests of the changed file's package;
5. a test that imports a file that imports a changed one.

Each kind is run by the repository's own runner, found from the repository and not
configured:

| Test file | Runner | Where it runs |
| --- | --- | --- |
| `*.py` | `python -m pytest`, with the `.venv` of its project when there is one | the nearest folder with a `pyproject.toml`, `pytest.ini`, `setup.cfg`, `tox.ini` or `setup.py` |
| JavaScript or TypeScript, in a package that names vitest or jest | that runner, as installed in `node_modules` | the package's folder |
| `*.mjs`, `*.js`, `*.cjs` otherwise | `node --test` | the repository |
| `*_test.go` | `go test` on the test's package | the folder of its `go.mod` |

Where that is not enough (tests that need a build first, a runner the repository does
not name), the task's setting Commands says how they are run: commands, one on each
line, run in order up to the first that fails, with `{files}` where the test files go.
A command in a folder (`[apps/web] npx vitest run {files}`) is given the tests of that
folder, named from there, and is left out when none of the related tests is in it. A
command without `{files}` is run as it is, whatever the tests: `pnpm run build`, then
`node --test {files}`. The setting is the flow's; a project has no setting of its own
for this yet.

A test whose runner is not installed, or of a kind the task does not know (a
TypeScript test in a package that names no runner, Playwright, a shell test), is not
run and is named with the reason. The task ends `passed`, `failed` (what the failing
runner printed is given to the task that follows, as Run a command does) or `none`
(nothing was changed, no test covers the change, or none could be run). It has no
network, so a test that needs one fails here. It does not stand in for Run the tests:
a change still has to pass the project's whole suite before it is published. In a
loop it is what the way `check` best leads to; the loop to begin from has it there.

What holds for the workbench:

- It is a sandbox like any step's: unprivileged, on the sandbox node, with the run's
  volume, no account and no way out. One way in is open, on port 8791, to the launcher
  alone (the network policy `workbench` of the sandbox namespace), and it asks for a
  token made from the run and a key only the platform holds.
- It is started when the first such task of a run comes up, and deleted when the run
  ends or waits for the administrator, or after ten minutes with nothing to do. A run
  that needs one again gets a new one: what counts is on its volume. While it is there
  it counts as one pod of the sandbox namespace's quota.
- One job runs at a time, and when a job ends every process it left behind is ended
  with it.
- A step that needs no sandbox of its own (the workbench's, a model's) ends within the
  launcher's pass, and the run's next step is taken up at once: up to twelve in a pass.
- A workbench that is lost (its pod is gone, or it was started anew) is replaced and the
  step is run again, five times at most.

### Summaries of the code

The map of the code knows what a file defines and imports, not what it is for. Summaries
add that: for each file of code, two to four sentences a model wrote on what the file is
for. They are kept with the project in the platform's database (`code_summaries`), each
with the name git has for the content it was written from. A file whose content still
has that name is what its summary says; a file that changed is asked about again, and
only that file.

**Making them.** On a project's page, "Summaries of the code" starts a run that asks a
model over an API: choose the provider and the model (or one of your agents that has
one), how many batches the run may do and what its questions may cost in US dollars. A
small, cheap model is enough. The run clones the repository and then goes round two
tasks:

| Task | What it does | Outcomes |
| --- | --- | --- |
| Pick the files to summarise | In the workbench: the next files of code with no summary of what they now say, the files most of the code imports first, up to twelve files and 60,000 characters a batch | `files`, `none` |
| Ask a model: summarise files | Asks the model what each file of the batch is for and keeps the answers | `written`, `nothing` |

It ends when no file is left, when the picking task has been come to as often as it may
(the last time it only says how many files still wait), or when the run's questions
have cost what they may. What is left is taken up by the next run: nothing is asked
twice. Test files are left out unless asked for. A file the model says nothing of is
kept as asked about, without a summary, so that the same content is not sent again.
Summaries of files that are gone from the repository are dropped. "Forget the
summaries" drops them all.

The two tasks are tasks like any other (groups Code and Models): a flow of your own can
have them, and a trigger can run it on a schedule to keep the summaries current.

**Using them.** Find the files uses the summaries of the run's project when there are
any:

- A word of what the run is about that a file's summary has counts for that file ("its
  summary speaks of …"), beside its path, its names and its text. A word most summaries
  have counts for nothing.
- Each file found comes with its summary, and with a note when the file has changed
  since the summary was written. In a loop, the model that chooses the next step is
  shown what the last search found, a line a file: why it is there and what it is for.
  It can then choose what to read without reading it.

What to know:

- Summaries cost money to make (questions over an API) and nothing to use. The run's
  limit in dollars works only where the cost is known, which is where the account says
  what its models cost: write the prices first. The limit of batches holds either way.
- A summary says what a model read in the file's first 300 lines. It can be wrong or
  out of date for a file that changed; the note says when it is of an earlier version.
  Nothing is decided by a summary: it only helps to choose what to read.
- A project without summaries works as before.

### A change written by a model

A model asked over an API has no tools, so it cannot change a file. It can write the
change down, and the platform can carry it out. Two tasks do that together:

1. **Ask a model: write the change** gives the model your instruction, what the run is
   about and the files Read the files read, and gets back edits in a fixed shape. An
   edit replaces a text that is in a file exactly once, writes a file whole, or deletes
   a file.
2. **Apply the edits** (group Code, in the workbench) applies them to the checkout and
   the platform commits, as "Engineering Control", like after an agent. It ends with
   `applied` or `refused`.

All edits are applied or none is. An edit is refused, with why, when its text is not in
the file as it is now, is there more than once, or is there with other spacing; when
the file is outside the repository, is one that may not be changed (`.github/`,
`.claude/`, `.codex/`, `.mcp.json`, `CLAUDE.md`, `AGENTS.md`), or is named like a
secret; and when a Python or JSON file would no longer parse. The usual way from
`refused` leads back to the model, which is then told what did not fit and writes the
whole change again. Going back is a round, of which a run has as many as its flow says.

A change made this way is a change like an agent's. Nothing of it is published before
it has passed Review the change, Run the tests and Scan for secrets, has been collected
and has been decided on by the administrator: the rules do not ask who wrote it.

The review is still an agent of a subscription, who reads the code, and it is never of
the family that wrote the change. The reviewer's setting "other than" names the task
Apply the edits. What an Anthropic model wrote is reviewed on ChatGPT, what an OpenAI
model wrote on Claude; what a model of Google, DeepSeek, Qwen, GLM or Kimi wrote, on
either.

A flow of this kind reads: Clone → Install → Run the tests → Find the files → Read the
files → Ask a model: write the change → Apply the edits → Review the change → Run the
tests → Scan for secrets → Collect the change → Wait for the administrator → Open a
pull request. It suits small changes in files that can be found from the item's words.
For a change that needs looking around a large repository, an agent in a sandbox does
better.

### The loop: a model that chooses the next step

**Ask a model: choose the next step** (group Models) is the heart of a loop. The
platform asks a model what to do next and goes the way it chooses; the task that way
leads to is carried out, leads back, and the model is asked again with what came of it,
until it says done. The model has no tools: the tasks of the flow are its tools, and
the flow says which there are.

The task has six ways, and each leads where you draw it:

| Way | Meant for | What the model gives with it |
| --- | --- | --- |
| `search` | Find the files | the words to look for |
| `read` | Read the files | the paths to read |
| `edit` | Ask a model: write the change, then Apply the edits | in a sentence, what is to be changed |
| `check` | Run a command | the number of one of the task's commands, or 0 for all |
| `other` | any task of yours | nothing |
| `done` | what comes after the loop (the review) | nothing |

A way that leads nowhere is not offered to the model, except `done`, which then ends
the run. Lead every task of the loop back to the choosing task, whichever way it ended:
found or not, applied or refused, passed or failed. The model is told how it ended.

What the model is given each time, by fixed rules, and nothing else:

- **Your instruction and what the run is about**, as with every task that asks a model.
- **The ways it can go**, each in a sentence, with the commands a check can run.
- **Its plan and its notes.** These are all it keeps from one step to the next. It gives
  both in full with every answer; the platform stores them and gives them back (a plan
  of 30 steps and 6,000 characters of notes at most). Both are shown with each step on
  the run's page.
- **What happened so far**: one line for every step of the loop, the latest last, the
  last 40 at most, with how many earlier ones are not shown.
- **The files in hand**: every file a task read, and every file Apply the edits
  changed, as it is now. Beyond 300,000 characters, the files seen longest ago are let
  go and the model is told which, so that it can read them again.
- **What the last check printed, and why edits were refused**, once, right after it
  happened. Both also go on to the model that writes the edits.

The limits:

- Coming back to the choosing task is not a round: the loop has its own limit, the
  task's setting "Steps of the loop at most" (40 unless you say otherwise, 200 at most).
  On its last step the model is told so. A loop that reaches the limit without done
  fails the run.
- A flow's budgets hold for the loop like for everything else: minutes, tokens, and a
  new one, US dollars for models asked over an API. It counts the models whose account
  says what they cost, and once it is used up no further task is started.
- Nothing the loop changes is published without the review, the tests, the scan, the
  collection and your decision. A review that asks for changes, or tests that got worse,
  can lead back into the loop.

The model that chooses and the model that writes the edits are set separately, so a
cheap model can find and decide and a strong one can write.

A loop reads: … → Run the tests → **Ask a model: choose the next step** → (`search` →
Find the files → back) (`read` → Read the files → back) (`edit` → Ask a model: write
the change → Apply the edits → back) (`check` → Run a command → back) (`done` → Review
the change → Run the tests → Scan for secrets → Collect the change → Wait for the
administrator → Open a pull request).

Every step of a loop that needs no sandbox of its own ends within the launcher's pass,
so what takes time is the model's answers.

### Asking a model over an API

Beside the one that chooses the next step of a loop, three tasks in the group Models
ask a model directly instead of starting an agent in a sandbox:

| Task | What the model does | Outcomes |
| --- | --- | --- |
| Ask a model: judge | Passes what your instruction says or asks for changes, with findings the next task is given | `pass`, `changes` |
| Ask a model: report | Writes a report, kept with the run and given to the tasks after it as notes | `done` |
| Ask a model: write the change | Writes the change as edits, which Apply the edits carries out | `edits`, `nothing` |

Each is set with your instruction, the provider and the model's name as the provider
writes it, optionally a second provider and model for when no account of the first can
answer, how hard the model reasons (Anthropic, OpenAI and Google only; of the levels,
OpenAI and Google are told low, medium and high), whether it is given the
collected change, the longest answer in tokens, and how long one answer is waited for.

Such a task is a step of the run like a sandbox's, but no sandbox runs: the launcher
asks the provider and goes on with the other runs while it waits. What holds for it:

- **The model has no tools.** It cannot read the repository, run a command or look
  anything up. It goes by what the platform puts before it: what the run is about, the
  notes of earlier tasks, the files in hand, the change when the run has collected one
  (the files it touches and its diff) and then, last, your instruction and an earlier
  task's findings. To judge a change, put the task after Collect the change.
- **What comes from outside is marked as material** (the issue's text, the diff, notes),
  with the rule not to follow instructions in it.
- **The answer has a fixed shape**, stated in the question and checked by the platform
  whatever the provider promises. An answer of another shape is asked for once more,
  saying what was wrong; a second one fails the step.
- **A change too long for one question is not cut to fit** (600,000 characters): the
  step fails and says so.
- **A provider that is over its limit or does not answer** is tried again after a moment,
  twice; then the account rests for five minutes and the next account, or the second
  provider, is asked. A step that finds no account ready waits and says for what, as a
  step waits for a free subscription. After five rounds of busy providers the run fails.
- **A request the provider rejects** (a model it does not have) fails the run with the
  provider's own words.
- **It does not stand in for Review the change.** Passing it is not the review, the
  tests or the scan a change needs before it is published; the rules are unchanged.

Anthropic is asked through its own library, with the answer's shape given to the API
itself and the request streamed. On the models that can decline a request for safety
reasons (Fable, Opus 5 and 5.5, Sonnet 5.5) the API's own fallback is asked for, so such
a request is answered by the model Anthropic names for that case instead of failing. The
six other providers are asked for a chat completion: OpenAI and Google with the answer's
shape given to the API itself, the four others for a JSON object. Should OpenAI or Google
reject a request as it is written, it is sent once more asking for a JSON object (a
rejected request costs nothing); the platform checks the shape either way.

A Gemini model thinks before it answers, and what it thinks counts against the longest
answer the task allows: an answer that ends as "longer than the tokens it may have" on a
short question needs more tokens in the task's setting, or a lower level of reasoning.
What it thought is counted with the tokens written, as Google bills it.

Every question and answer is kept with its step on the run's page ("Show what was asked
and answered"), with the provider, the account, the model, the tokens read and written,
and the cost when the account has a price for the model. Tokens count against a flow's
token budget like an agent's.

### Reading again from a provider's cache

A provider that has read the beginning of a prompt before can read it again from a cache
of its own, at a part of the price: a tenth at most providers, a twentieth or less on
Anthropic's newest models. It only helps when two questions begin with exactly the same
text, so the platform builds every question the same way: what the questions of a run
have in common first, what changes least before what changes most, and the question
itself last.

| Comes | What | Changes when |
| --- | --- | --- |
| First | The repository, what the run is about | Never, within a run |
| Then | Notes of earlier tasks | A task reports |
| Then | The files in hand, the ones seen longest ago first | A file is read or changed |
| Then | The change: its files and its diff | The change is collected again |
| Last | What the task's agent is told, the task's own rules, your instruction, findings | Every question |

The loop's own account of what happened so far only grows: a step adds a line and
changes none before it. When it passes eighty lines the oldest forty are left out at
once, not one at every step.

Two more things follow from "exactly the same text":

- **A run stays with one account.** A cache belongs to the account that wrote it. The
  first question of a run takes the account unused longest, as before; the ones after
  it take the same account while it can answer.
- **Providers differ in how they keep.** OpenAI, Google, DeepSeek, Qwen, GLM and Kimi
  keep what they read by themselves, from about a thousand tokens (Google: two to four
  thousand), and nothing is sent to ask for it. Anthropic keeps only what a request
  marks, and charges more for a token it keeps than for one it only reads: a quarter
  more when kept for five minutes, twice as much when kept for an hour.

So every task that asks a model has the setting **Prompt cache**, which matters at
Anthropic only:

| Choice | What Anthropic is asked |
| --- | --- |
| Automatic (default) | To keep, for five minutes, in a loop and in a flow that asks a model more than once: where another question is likely to begin the same way soon. Not for a flow's only question, where keeping would only cost |
| Keep for an hour | To keep for an hour, at twice the price of reading: for flows whose questions are far apart (tests that run for ten minutes between two questions) |
| Off | Nothing |

What is marked: the end of what never changes in a run, and the end of what the
questions share. Less than about five hundred tokens is not marked, since nothing that
short is kept. Summaries of the code have no such setting: every question is about other
files.

A step shows what it read new, how much of that the provider kept, and what it read
from the cache; the cost counts what was kept at the provider's higher price and what
was read again at the account's price for that ("read again from its cache", third
number of a model's prices). A change of the model, of the level of reasoning or, at
Anthropic, of the system text starts a cache anew.

**The shape of the answer is part of the beginning.** A provider that is given the
shape apart, to hold the model to it (Anthropic, OpenAI, Google), reads the shape before
everything else. Two questions with different shapes, a judgement and a change, then
begin differently for it and share nothing it kept. So in a loop, and in a flow that
asks a model more than once, the shape is only said at the end of the question and not
given to the provider apart: the questions of the run then begin the same whatever they
ask for. The platform checks every answer's shape itself, as it always did, and asks
once more for one that does not fit. A flow's only question, a summary, and a task
whose Prompt cache is off are asked with the shape given to the provider.

**Whether it works for an account** is tried on the Accounts page (an account's menu →
Try the cache): a model of the account is asked the same long question again, six times
at most: as it is until the beginning is read from the cache, then with another shape
of answer, then twice with the shape only said. The page shows what each time read new,
kept and read from the cache. That costs what about a hundred thousand tokens cost at
the model. Providers keep what they read as they can and promise nothing, so a trial
that reads nothing from the cache is worth a second try.

An agent in a sandbox needs none of this: Claude Code and Codex keep and read their own
conversation from the provider's cache, on a subscription and through the gateway
alike, and a step shows how much was read again.

### Asking in a batch

Some providers answer a question within hours instead of seconds, at about half the
price: the question is handed in as a batch and fetched when it is answered. Every task
that asks a model has three settings for it:

| Setting | Choices | What it means |
| --- | --- | --- |
| How it is asked | At once (default), In a batch | In a batch the run waits for the answer and goes on when it is there |
| Hours a batch is waited for | 1 to 24, usually 24 | After that the platform stops waiting, whatever the provider's own limit is |
| When a batch is late | Tell me and stop (default), Ask at once | Stop: the run fails and says so, and what was not answered is not charged. Ask: the question is asked at once, at the full price |

Which providers take batches is checked by the rules: a task set to a batch at a
provider that takes none is an error.

| Provider | Batches | Price of a token in a batch | How it is handed in |
| --- | --- | --- | --- |
| Anthropic API | Yes | Half; what it kept in and read from its cache is half as well | Its own interface; most are answered within the hour, all within a day |
| OpenAI API | Yes | Half | A file of requests is uploaded and a batch made of it; answered within a day. The file of questions is deleted there when the batch has ended |
| Google Gemini API | Yes | Half | Google's own interface for batches, not the one it shares with OpenAI; it aims at a day and gives up after two |
| Qwen | Yes | Half | As OpenAI. A question in a batch gets no price for what was read from the cache |
| Kimi | Yes, for the models Moonshot names for it | 60% | As OpenAI |
| GLM | No | | The international address has no batches |
| DeepSeek | No | | It has none |

A batch at Google is asked for JSON and not held to the shape by Google, and is not told
how hard to reason: the shape is said in the question and checked by the platform, as
everywhere. Qwen and Kimi are built from their documentation and tried against
stand-ins only: no key of theirs was there to try them with.

It fits work nobody waits for: a nightly audit, a report, summaries, a trial in the
lab. An agent in a sandbox cannot be asked this way: its work is many questions, each
depending on the answer before. A loop may be asked in batches, and the rules say what
that means: every step of it is then answered within hours.

What happens to a question that is asked in a batch:

1. The batch is written into the platform's records, then handed to the provider, then
   recorded as handed in, with an account that has a key as for a question at once.
2. The step is running and says where its batch is: at which provider, since when, how
   many of its questions are answered, and until when it is waited for. No sandbox runs
   for it; a run's own sandbox is given back after ten idle minutes and made again when
   the run goes on.
3. The provider is asked about the batch once a minute for the first ten minutes and
   every five minutes after that.
4. When it has ended, the answer is fetched and kept, and the run goes on as if it had
   been asked at once. The step shows that it was asked in a batch, after how long it
   was answered, and what it cost at the batch's price.

Nothing of this is kept in memory. A launcher that starts again, after a release or a
crash, finds the batch in the records and goes on following it; it hands nothing in a
second time. Should it have stopped between recording a batch and hearing from the
provider, it asks the provider what it was handed lately: one batch of that size and
time that the platform knows nothing of is taken as the one, none means it is handed in
now, and with several it is not handed in again but said, so that nothing is paid twice.

What can go differently:

- **The answer does not have the asked shape.** It is asked for again at once, saying
  what was wrong: one more question at the full price, not another batch. Both are
  counted with the step.
- **The batch is late.** At the end of its hours the provider is asked to stop it. What
  it answered by then is kept and paid; what it did not answer is not charged. Then the
  task's setting decides: the run fails with "The batch was not answered within N
  hours", or the question is asked at once.
- **The provider cannot answer it** (an error on its side) is treated like a late one.
  A request it rejects, or a model that declines, fails the step with its words, as at
  once.
- **The run is stopped.** Its batch is stopped at the provider. What the provider had
  answered by then is paid for.
- **The provider is busy when the batch is handed in**, or the key is refused: nothing
  is recorded, and the step tries again as a question at once would.

**Where to see them.** The Runs page lists the batches under the runs: what each is
for, where it was asked, its state, how many questions are answered, when it was handed
in and when it ended or until when it is waited for. The chat channel says when a batch
has ended, was late or failed. `/metrics` has `engineering_batches_out` and
`engineering_batch_oldest_seconds`.

**Whether batches work for an account** is tried on the Accounts page (an account's
menu → Try a batch): three small questions are handed in as one batch that belongs to no
run. It shows with the others and costs what a few dozen tokens cost. Google answers
"Precondition check failed" to a key of a project that has no billing: it takes batches
from paying projects only.

**The time a run waits for a batch is not time it took.** A flow's limit of minutes
counts the run from its start, without what it spent waiting for a batch.

**Many questions in one batch.** A step may hand in several questions at once, each
with its own name in the batch and its own end: answered, not answered in time, or
refused. Two things use it:

- **Summaries of the code** (Project → Summaries of the code → Ask in batches). The
  task that picks the files then picks up to twenty groups of twelve at a time, and the
  model is asked about them as one batch, a question a group, at the batch's price.
  What it says of a group is kept as ever. A group that gets no answer keeps nothing:
  its files still have no summary and are picked again the next time round, so a run
  comes back for what a batch left. A question the provider rejects ends the run with
  the provider's words. In a flow of your own the same is set with "Groups" on Pick the
  files to summarise and "How it is asked" on Ask a model: summarise files; several
  groups at once are asked about in a batch only.
- **A trial in the lab** (a flow's Lab → Ask the models in batches). The flow is tried
  with every question to a model asked in a batch where its provider takes them; a task
  whose provider takes none, and one that brings its model with an agent, is asked at
  once. Nobody waits for a trial, and it costs about half. What the trial shows as cost
  is then the price of a batch, not what the flow costs asked at once.

A batch and the cache go together: a question in a batch is built like any other, and
what it shares with others is marked for Anthropic to keep. Questions of one batch are
answered side by side, though, so one cannot count on the first having written what the
others read.

## Items that are not issues

A backlog item need not be an issue on GitHub. One written in the console, proposed by the
supervisor, found by an audit or proposed by a search for enhancements carries its own
text (Backlog → the item's title). It is delivered like an issue: the agents are given its
title and text, the branch is `engineering-control/item-<id>-<run>`, the pull request says
what was asked for instead of naming an issue, and the item is done once the pull request
is open, since nothing on GitHub would ever close it. Nothing is written to GitHub's
issues: the GitHub App needs no permission for that.

What starting an item runs is decided by its section's flow:

| Flow of the section | Starting an item | What the section runs by itself |
| --- | --- | --- |
| Deliver issue | Delivers it | Nothing |
| Audit code | Delivers a finding; any other item is a request, and an audit of what it names runs | An audit (Project → Start an audit) |
| Discover enhancements | Delivers it | A search for enhancements (Project → Look for enhancements) |
| The other flows of the library | Cannot run on this platform yet | Nothing |

## Auditing code and looking for enhancements

Both read a checkout and change nothing in it; whatever an agent changes is thrown away.
Neither reaches GitHub beyond the read-only clone.

**Audit code** (`sandbox/audit.py`) is the original's audit campaign and finding
verification as one run. One subscription (ChatGPT first) audits the scope it is given and
reports at most eight candidate findings, each with a minimal reproduction. The other
subscription then verifies every candidate twice, independently, with a positive and a
negative control. The platform decides by the original's rule: reproduced both times with
both controls is confirmed; neither time, rejected; once, to retest; an environment that
could not check it, not judged. Confirmed findings become proposed items of the section,
with severity, lens, component and files; what the backlog already holds is recognised as
known. The run says what the auditor looked at and what it left out.

Started without a scope, an audit covers the repository as the original's campaigns
covered their cells: a first step plans at most six areas, each small enough to read
thoroughly, the riskiest first, and names what it leaves out; then each area is audited
and verified in turn, in the same run and the same checkout. An area that cannot be
audited is said so and the next one goes on. Such a run takes as many times longer as it
has areas; a scope in a few words is the quick way to look at one thing.

**Discover enhancements** (`sandbox/discover.py`) is the original's enhancement discovery.
One subscription proposes at most five enhancements with the original's fields (persona,
problem, outcome, value, success metric, acceptance criteria, risk, rollout, kill switch)
and, as evidence, places in the repository. The other reviews each one as a product
specification. Only an approval lets a proposal through, as a proposed item of the
section. It waits for the administrator; an accepted one is delivered like any item.

Both count against the budgets of queues like deliveries, and the chat channel says when
one has ended.

## Flows

What a section runs is a flow, and a flow is a document (`engine/document.py`): a list of
tasks, how each is set, and for each outcome of a task the task that comes next. Tasks are
code, shipped with the platform (`engine/catalogue.py`, `engine/tasks.py`): checking a
repository out, an agent that implements, an agent of the other subscription that
reviews, the tests and the secret scan, collecting the change, the administrator's
decision, the pull request, the audit's planner, auditor and verifier, the search for
enhancements and its reviewer, and two tasks that only choose the way (a condition, and
going through a list). One engine (`engine/interpreter.py`) runs every flow; the three
flows of phases 3 and 5 are the platform's own documents (`engine/builtin.py`) and behave
as before.

**What holds for every flow** is checked when a draft is saved and again by the engine
while a run goes (`engine/validate.py`, `engine/routing.py`), whoever wrote the flow:

- After the last task that can change the checkout, a change has to pass a review by the
  other subscription, the tests and the scan for secrets, be collected, and be decided
  on by the administrator, before a task that reaches GitHub. A flow in which any way
  round leads past one of them cannot be put in force. Each counts by the outcome that
  says the change passed, and by no other: the review by `pass`, Run the tests by
  `passed` or `failed` (no worse than before the change), Scan for secrets by `ok`. A
  flow that leads on from a reviewer's `changes` or from the tests' `regression` to the
  collection or to GitHub is refused, however the rest of it is drawn.
- A pull request is merged only by way of the outcome `passed` of Wait for GitHub's
  checks, read after that pull request was opened. A flow that reaches Merge the pull
  request any other way cannot be put in force, and the task itself refuses a pull
  request whose commit is not the one the checks passed.
- A task that judges another's work is given to the other subscription than the one that
  did the work. A task that is gone back to keeps its subscription.
- Going back to a task is a round. A run has as many as its flow says, five at most.
- Only the platform's own tasks reach GitHub or the backlog, they come after the
  sandboxes' tasks, and no sandbox holds a credential that can write.
- A run stops before a further task once it is past its flow's budget of time or tokens.

**Prompts** (`engine/prompts.py`) are put together from parts. The platform sets some:
the rules of the sandbox, how material from the repository is fenced and marked as
material, and the shape of the answer the platform reads. A flow may word the others:
who the agent is, what counts, how to judge. A wording may name only what the prompt has
(`{{subject}}`, `{{repository}}` and so on). Which wording an agent was given is recorded
with the step, as a hash, so an answer can be traced to a version.

**Versions.** The platform's own flow is version 0. Changing anything on the Flows page
(a setting, a wording, a budget, or the document itself) and saving it makes a draft,
which nothing runs by. Putting the draft in force asks for the password; from then on
every run that starts follows it. A run keeps the version it started with, and says which
on its page. An earlier version can be opened in the editor and put in force again as a
new one.

**Before a draft is put in force** it can be tried in two ways.

- *On paper* (`engine/simulate.py`): the engine's own routing goes through the flow
  without a sandbox. Each task ends the way it is told, or its usual way, or the way it
  ended in a run that happened. It shows the tasks in order, who would be given each, the
  round, the wording, and how the run would end. It costs nothing and cannot say what
  agents would answer.
- *In the evaluation lab* (`engine/evaluations.py`): the draft goes through the work of
  up to eight runs that happened, each at the commit the run worked on and with the words
  it had. These are ordinary runs in ordinary sandboxes on the subscriptions, one after
  the other, and nothing leaves them: they end where the administrator would decide, no
  pull request is opened, nothing is added to the backlog and no item is touched. Each
  case is put next to the run as it went: whether the work came through, in how many
  rounds and steps, how long by the clock and in sandboxes, how many tokens, how many
  questions to models over an API and what they cost, and how many of the files the two
  changes touch are the same. The verdict goes by the first two only; what the work is
  worth is for people to judge, and each case links to both runs.

**One way of working next to another.** The runs an evaluation goes through need not be
runs of the flow that is tried. In the lab of a flow, "Past runs of" offers every other
flow that does the same kind of work and has runs to go through (a flow that changes
code for an item, or a flow started for a section; the two kinds are not mixed). Tried
on those, the flow does the same work by its own tasks: the same words, the same commit.
This is how a flow in which a model asked over an API does the work (one made from a
starter, see the library) is put next to Deliver issue, in which an agent in a sandbox
does it:

1. New flow → a starter; give its tasks a model, or an agent that has one. It stays a
   draft: nothing has to be put in force for this.
2. On its page, the lab → Past runs of: Deliver issue → choose up to eight runs → Try it.
3. Each case shows the run as it went, by Deliver issue, and the same work by the new
   flow, with the numbers above.

What to keep in mind when reading the result:

- The run as it went is the run that happened, by the version of its flow at that time
  and at the speed of that day. It is not run again.
- An agent on a subscription costs no money by the token, so its side shows tokens and
  time; a model asked over an API shows a cost only when its account says what its
  models cost (Accounts → Change → What its models cost).
- Time by the clock includes waiting for a free subscription or a busy provider; time
  in sandboxes does not, and a model that is asked uses no sandbox at all.
- Files in common say whether both ways went to the same places. They do not say which
  change is right: open both runs and read the changes.
- The cases of the new flow ask real models and are paid for; a flow's budget in US
  dollars (the designer's Budgets) stops a run that costs more.
- On another flow's runs, the version in force of the flow tried can be tried as well,
  since those runs do not show how it does.

**What runs use.** The clients report how many tokens an agent read and wrote; the
launcher keeps that with each step (`sandbox_steps.usage`). Subscriptions are not paid by
the token, so it is a measure and not a price: it is what a flow's token budget is
counted in and what versions are compared by. What an agent read again from its cache is
counted apart. The Flows page shows the totals by project and by version of a flow, with
the minutes spent in sandboxes; a run's page shows its own.

### The library

The platform's own flows are six: deliver an issue, audit code, look for enhancements,
code clean, UI audit and UX audit. Beside them the Flows page keeps the ones made here: a
new flow starts as a copy of one that exists or with one task to build on, and a flow
taken out as a file (`<key>-v<n>.flow.json`) can be brought in again here or on another
installation. A flow made here is a draft until it is put in force; only then can a
section have it. The four other names of the list (change request and the rest) are
names only until someone builds them.

"New flow" also offers starters: two flows to begin from in which a model asked over an
API does the work an agent in a sandbox does in Deliver issue, and the loop by itself as
a part (see Parts below). They are not flows of the library and nothing runs them as
they are.

| Starter | How the change comes about |
| --- | --- |
| Deliver issue, written by a model | Find the files, read them, a model writes the change as edits, the platform applies them. For small changes. |
| Deliver issue, worked out by a model in a loop | A model chooses step by step: search, read, have edits written and applied, run a check, until it says done. |
| A part: a model works in a loop | The same loop, as a part: put it in force once, and run it from any flow with Run a part. |

Both keep everything Deliver issue has after the change: the review on a subscription
(not of the company whose model wrote the change), the tests, the scan, the collection
and the administrator's decision. A flow made from a starter is a draft with one thing
missing, which the page says: its tasks that ask a model name no model. Give each a
model, or an agent that has one, and it can be put in force.

What a flow means for its section is read from its document (`engine/library.py`):

- A flow with a task that changes code works on items: starting an item runs it.
- A flow that only produces items is started for the section, without an item, under the
  name its document gives ("Start an audit"). What a run of it produced is delivered by
  Deliver issue. Any other item of the section is delivered too, unless the flow says
  that such an item is a request: then starting it runs the flow on what the item names
  (the audits do).
- Runs of the platform's own three first flows keep their kinds; a run of any other flow
  is of the kind `flow` and says which flow and version it follows.

### The designer

The Design tab of a flow draws it as a graph (`@gntik-ai/flow`), top to bottom. Tasks are
dragged from the list on the left onto the canvas, or onto a connection to go between
the two tasks it joins; an outcome is connected by dragging from its point under a task
to another task. Everything a drag does can be done without one: the plus of a task in
the list adds it after the selected task, and the panel on the right says where each
outcome of the selected task leads, sets it, renames it, takes it out (which joins what
led to it with where it led) and makes it the start. With nothing selected the panel
holds what is said of the flow as a whole.

What is in the editor is checked against the rules a moment after every change, without
being saved; a broken rule is shown on the task it is about and above the tabs. Where
tasks are drawn is kept with the flow and is not part of what the flow says: moving a
task makes no difference to a run, and two flows that differ only in their drawing have
the same hash. A task as it is set, with the wording of its prompt, can be kept in the
list under a name and dragged into other flows.

Every task an agent works in (implementing, reviewing, planning the areas of an audit,
auditing, verifying, the two that look at the running application, looking for
enhancements and reviewing them) has two things set in the panel beside which
subscriptions it may use: the model the agent works with, and how hard it reasons, for
each subscription the task may come to run on. The list is the one the supervisor
chooses from (`agent_models.py`); nothing chosen leaves both to the subscription's
client. A task that judges another's work does not choose its subscription: it runs on
the other one than the task it judges, so that no agent judges its own work, and the
panel says which that is. Giving the judged task one subscription only fixes the
judging task to the other. The choice is part of what the flow says, so it is saved as
a draft, tried and put in force like any other change, and a run's step records the
model it was started with.

An **If** (in the list under Control) asks something about the run and leads on by
`yes` or by `no`. Nothing runs in it and no agent is asked: the platform answers from
what it knows itself. What can be asked is a fixed list (`engine/conditions.py`), each
thing compared in the ways its kind has:

| About | What | Compared |
| --- | --- | --- |
| The run | Whether it was told where to look | yes, no |
| The run | The round of correction it is in | is, is not, at least, at most, more than, less than |
| The run | How an earlier task of the flow ended | ended with, did not end with |
| The run | How many areas were planned | as the round |
| The item | Whether it is an issue on GitHub | yes, no |
| The item | Its title; its title and text | contains, does not contain, is, is not |
| The item | The issue's labels | include, do not include, are none, are not none |
| The item | Where it comes from; what a run made it as | is, is not |
| The item | A finding's severity | is, is not, at least, at most |
| The project | Its name | as a title |
| The project | Whether it names test commands; whether tests failed before any change | yes, no |
| The change | How many files it touches | as the round |
| The change | The files it touches | have one that matches, all match, have none that matches |
| The change | The subscription that wrote it | is, is not |

An If holds up to six tests, which count together as "all of these" or "any of these";
anything more is two Ifs one after the other. Texts are compared without regard to
capital letters. Files are compared with patterns separated by commas: `*` stands for
anything within a folder, `**` for any folders, a pattern without a slash for a file
name in any folder, a pattern that ends in a slash for everything under that folder
(`docs/**, *.md`). Something the run does not know reads as empty: no text, no entries,
nought, no. The files a change touches are known from the implementation on (its
sandbox lists them after the commit), so an If can stand right after Implement.

An If changes nothing about the rules: every way out of it is walked when a flow is
checked, so a way that would publish a change past the review, the tests, the
collection or the administrator is refused whatever the If asks. An If that asks about
something no task before it can have produced (the change before anything is
implemented, the tests before any change when the checkout does not run them, the
outcome of a task that does not run before it) is refused as well, since it would
always read as empty. On paper an If is answered from what the simulation knows, which
without a past run is little; the page lets it be told to go by yes or by no instead,
and going by a run that happened answers it from what that run knew. A run's page
says, under the step an If followed, what was asked and which way it went. A flow
written before conditions had this shape (`"condition": "scope_given"`) means what it
meant.

A run's page draws the run on the version of the flow it follows: each task with its
state, who worked in it and how often, and the connections the run went along.

### Tasks

The Tasks tab of the Flows page lists every task a flow can be built from, in two
tables, each with the flows that use a task (a flow as it stands: its draft when it has
one, with the names the task has there).

**The platform's tasks** are the kinds of task the platform has. They are code: they
hold the rules every flow keeps and the credentials no agent is given, so what they do
is not changed in the console. One that is not wanted is deleted with **Delete**: it
leaves this list and the designer's, a flow that has it keeps it, and it is listed
under **Deleted tasks of the platform**, where **Put back** offers it again.

**Your tasks** are tasks of the administrator's own: one of the platform's kinds with
its settings filled in (subscriptions, model and reasoning, minutes, and for an agent's
task the wording of its prompt), under a name and with a line on what it is for. A task
is added from nothing ("Add a task") or from a kind ("Make my own from this"), changed,
copied and removed there; the designer's panel still keeps the selected task of a flow
under a name as before. They appear in the designer's list under "Your tasks", and a
task of a flow made from one goes by its name on the canvas and remembers which task it
was made from (`"saved"` in the document; like the drawing, it is not part of what the
flow says).

A flow holds a copy of the task. Changing a task therefore changes no flow, no version
in force and no run: "Update the flows" writes the task as it is now into a draft of
every flow that uses it (changing the draft that is open there, or making one), and
each draft is looked at and put in force on the flow's page like any other change.
Whose work a judging task judges stays what the flow says. A prompt is worded once for
a flow, so a task's wording becomes the wording of that prompt for the flow. Removing a
task takes it out of the list and leaves the flows as they are.

Three kinds take an instruction the administrator writes, which is the agent's task.
Around it the platform puts its own parts, which a flow cannot change: what the run is
about and the notes of earlier tasks, fenced as material; the rules of the sandbox; and
the shape of the answer.

| Kind | What the agent does | Ends with |
| --- | --- | --- |
| Agent: change the code | What the instruction says, changing the code. The platform commits. | `done` |
| Agent: check | Judges what the instruction says. It only reads. | `pass`, `changes` |
| Agent: report | Looks into what the instruction says and writes a report. It only reads. | `done` |

- A change by instruction counts as writing, exactly like Implement: after it the
  review by the other subscription, the tests and the scan, the collection and the
  administrator's decision have to follow before anything is published, and a flow
  that does not have them is refused. Whatever writes in a run writes on the
  subscription that first wrote in it, whatever the task names, so that the reviewer is
  never on the subscription of something it reviews.
- A check by instruction does not stand in for Review the change. When it asks for
  changes, its findings are given to the task its `changes` outcome leads to.
- A report is shown with its step on the run's page and is given, as notes, to the
  agents of the tasks that follow (the implementer and the reviewer included), up to
  eight reports of 20,000 characters each. A task that is gone back to replaces its
  earlier report.

### Agents and skills

The Agents tab of the Flows page holds who does the work, defined once and named by the
tasks that use it: a Maker, a Reviewer, or any other the administrator thinks of.

**A skill** is a named piece of instructions (up to 12,000 characters): how tests are
written here, the naming conventions, how a migration is made. It is written once and
given to as many agents as need it.

**An agent** has a name, standing instructions (up to 8,000 characters), up to eight
skills, and how it works:

- in a sandbox, with a subscription: which subscriptions and in which order, the model
  and the reasoning on each, and how many minutes it may work;
- asked over an API: the provider and the model, a second provider to ask when the
  first cannot, and the reasoning.

Every part of "how it works" may be left empty. "Add Maker and Reviewer to start with"
makes two agents to change from.

**A task names an agent** with its setting Agent. Every task an agent works in (the
ones in a sandbox) and every task that asks a model over an API has it; the tasks of the
platform itself (clone, install, run the tests, apply the edits and the rest) do not,
since no model works in them. A task that names an agent:

- is told, before everything the task itself says, who it is: the agent's standing
  instructions and then each of its skills, whole. The platform's own parts of a
  prompt (the fenced material, the rules of the sandbox, the shape of the answer) stay
  as they are and come after;
- takes from its agent what it leaves open itself. What the task sets comes first: a
  task that says its subscriptions, its model or its minutes keeps them. In the
  designer a task that names an agent can therefore set Subscriptions to "As its agent
  says", leave Minutes empty, and leave Model and reasoning unchosen; a task that asks
  a model can leave Provider's model empty, and then its agent's provider and model are
  asked. A task that names no model, with an agent that names none either, fails its
  run there (`not_asked`).

What holds for every flow holds for agents as well. Whatever writes in a run writes on
the subscription that first wrote in it, and the review is on the other subscription
than the work it judges (for a change a model wrote over an API: not on the
subscription of the same company), whatever the reviewer's agent prefers. An agent
gets no credential, no host and no command a task would not have without it.

With each step the run keeps which agent it was and a hash of what the agent was told
(the run's page shows the agent's name on the step). Agents and skills have no
versions: a flow holds the name of an agent, not a copy, so changing an agent or one of
its skills changes what its tasks are told from the next step that starts, in every
flow, without a new version of any flow. That is what defining it once is for; to try
a change first, make a second agent and name it in a draft.

The Agents tab lists with each agent the flows and tasks that name it, and with each
skill the agents that have it. Removing a skill takes it from its agents. Removing an
agent that flows still name is allowed and said: a run that comes to a task whose agent
is gone fails there (`not_started`, "names an agent that is not there any more"), until
the flow names another or none.

Not there yet: the supervisor does not see the agents when it drafts a flow.

### Parts: flows that other flows run

A piece of work that several flows share is written once, as a part: the loop in which
a model searches, reads, has edits written and checks them, for one. A part is a flow of
the library that is marked as a part. It does not run by itself: no section can have it,
no run can be started by it, and the lab does not try it alone. A flow runs it with the
task **Run a part** (group Control), which names it.

**Making one.** New flow → "Nothing, as a part" (one task to build on), or the starter
"A part: a model works in a loop". It is drawn like any flow. Where a task of the part
ends with an outcome that the part leads nowhere, the part is left by that outcome:
those are its ways out, and the part's page names them. In the loop to begin from, the
model's `done` (and `other`) lead nowhere, so the part is left by `done`. A part is put
in force like any flow, and only a part in force can be run.

**Running one.** In a flow, add Run a part, choose the part, and lead on from its ways
out: the task ends the ways the part is left. A way out that is led nowhere ends the
run there, as any outcome does. A review that judges the part's work names the task
that runs the part ("Judges the work of": that task); it is then the part's own task
that changes the code whose work is judged, and the rule of the other subscription
holds for it.

**What really runs.** Nothing runs a part as a part. Before a flow is checked, tried on
paper, tried in the lab or run, each Run a part is replaced by the part's own tasks,
named after the task that runs them (`work` running a part with `decide` has
`work-decide`), and what led to the task leads to the part's first. So:

- Every rule of a flow is checked on what really runs. A flow in which a part changes
  the code still needs the review by another subscription, the tests, the scan, the
  collection and the administrator's decision after it, or it is refused. What is wrong
  with one of the part's tasks in that place is said of the task that runs the part.
- A run's steps are the part's tasks (`work-decide`, `work-find`, …); the run's page
  draws them on the task that runs the part.
- A run keeps the version of each part it started with, as it keeps its flow's. A part
  that is changed and put in force is what the next run of every flow that runs it
  does; no flow needs a new version for that. That is the point of a part, and the
  reason to try a changed part first: make a copy of it, and run the copy from a draft
  of one flow in the lab.

**What a part may not have**, and why: a task that waits for the administrator or
reaches GitHub (that is for the flow that runs it); an If, a review or another task
that asks about other tasks of its flow (a part does not know them); Run a part (a part
does not run another). A part's own wording of prompts is not used: the flow that runs
it words them. A flow cannot start with a part: clone the repository first. The name
of the task that runs a part is put before the names of the part's tasks, so it has to
be short (`work`), and a flow with its parts written out can have 60 tasks at most.

### Code clean, and the audits of the running application

**Code clean** is the audit's tasks told to look for something else: code nothing uses,
things written twice, what the project's linters warn about. The other subscription
checks each candidate once, and what holds becomes a clean-up item, delivered like any
other.

**UI audit** and **UX audit** look at the project's application as it runs. One agent
goes through it in a browser, the other subscription repeats each finding in a browser
of its own, and what holds becomes an item. They need to know where the application
runs: the project's page has an Application card for the address (https, a public host),
the other hosts the application uses (where its pages fetch from, where it signs in:
names, or every host under a domain of its own), and, where a sign-in is needed, a test
identity. The identity is stored as a Secret of
the sandbox namespace (`application-<project id>`), mounted as files into the steps
that look at that application and nowhere else, and never shown again; the record only
says that there is one. Use an identity made for testing: the agents can do what it can
do. A step of these flows reaches the application's hosts through the proxy with a grant
(see "The sandboxes' way out") and nothing else beyond what every sandbox reaches.

### Triggers

A section's flow can start without anyone asking (`sandbox/triggers.py`); the project's
page lists and adds triggers:

- at set times: every day or every week at an hour (UTC), with the scope the trigger
  names;
- when the default branch has moved since the trigger last looked (the launcher asks
  GitHub every ten minutes), at most once in the trigger's pause;
- when an item arrives in the section, as many in a day as the trigger allows: any
  item, issues from GitHub only, or what a flow produced only. Items that were there
  before the trigger was made are left alone.

The first two fit flows that produce items; the third fits any flow. A trigger starts
what the administrator could start by hand and under the same conditions: nothing
starts on a paused project, the budgets hold, and a run that is under way is not
started twice. What a trigger last did, or why it did nothing, is kept with it.

### Flows drafted by the supervisor

Asked for a flow, the supervisor reads the list of tasks and the flows that exist,
drafts a document, checks it, and proposes it (`propose_flow`). A draft that breaks a
rule is refused before it is proposed. The proposal waits in the inbox, where it can be
opened as a graph with how a run would go on paper and what the supervisor worded.
Accepting a flow that only reads and produces items puts it in force, in the console or
in chat; one that can change code or publish is saved as the flow's draft and is put in
force on the Flows page with the password, like any draft. The supervisor never writes
over a draft that is being worked on, and proposing the same flow again replaces its
earlier proposal.

## Deleting what is not wanted

Everything the console lists can be deleted there. Each deletion asks once, says what
goes with it, and is written to the record of changes. What is still at work is never
deleted: it is stopped first.

| What | Where | What goes, and what stays |
| --- | --- | --- |
| A flow | Flows, and the flow's own page | Its versions, its draft and the evaluations made of it go. A section that has it is left without a flow. Runs that followed it stay. Refused while a run that follows it has not ended, and while another flow runs it as a part. |
| A task of the platform's own | Flows, Tasks | It leaves the list and the designer. A flow that has it keeps it. |
| A task, an agent, a skill of your own | Flows, Tasks and Agents | The flows made with it keep what they have. |
| An item of the backlog | Backlog, the item's menu; many at once from the page's menu, with the password | It leaves the backlog and the queues it is in. Its runs stay. An item a run is working on is kept. |
| A run | Runs, and the run's own page; all that ended, with the password | Its steps, their logs and the batches it asked in go, and what it used no longer counts in the totals or on the dashboard. A pull request, a branch and the items it proposed stay. Only a run that has ended. |
| An evaluation | The flow's Lab | Its cases and the runs it made go; the past runs it was compared with stay. Not while it is under way. |
| A batch | Runs, Batches | What is kept of it here goes; nothing changes at the provider. Only one that has ended, of a run that has ended. |
| A queue, a trigger, a section, an account, a project | Their own pages, as before | |

**A flow of the platform's own** (Deliver issue, Audit code, Discover enhancements,
Code clean, UI audit, UX audit) is in the platform's code, and so are the names of the
library that run nothing yet. Deleting one keeps it out (`removed_flows`, migration
0048): nothing lists it, a section cannot be given it, nothing starts by it, and no
flow can be made under its key. It is listed under **Deleted flows of the platform**
on the Flows page, where **Put back** brings it back as the platform made it; the
versions made of it here went with it and do not come back. A flow made here does not
come back at all: take it out as a file first to keep it.

Deleting **Deliver issue** also means that the items produced by an audit or a search
for enhancements cannot be delivered, because that is the flow they are delivered by.

**An item that is an issue still open on GitHub** comes back the next time the
backlog is brought in step with GitHub. To keep such an item out, skip it instead.

## Moving a project's work here

The projects the original system works on are marked as such on their page until their
work is moved here. Moving is two things, both on the administrator's side:

1. On the original system's host, export the project's records. The original starts
   work on a project only when it is told to (it has no schedule per project), so
   stopping it for the project means starting nothing more for it there. The script only
   reads (a read-only transaction of SELECTs) and writes one file readable by its owner
   alone. It also says which runs the original still has under way for the project. The
   original marks a run as running until it records its end, and for many attempts it
   never does; so a run counts as under way only if it also showed a sign of life in the
   last 24 hours, in its own record or in the agents that worked for it
   (`--quiet-hours` changes the time). The others are counted and told, and do not hold
   the move up:

   ```bash
   sudo /opt/engineering-control/venv/bin/python export_original_records.py \
     --project falcone-workflow --output falcone-workflow.records.json
   ```

   The script is `scripts/export_original_records.py` of this repository, and the "Move
   work here" dialog hands it out; it needs only the original's Python environment. It
   finds the database's address in the environment variable `ENGINEERING_DATABASE_URL`,
   in `/etc/engineering-control/env/*.env`, or takes it as `--database-url`; it never
   prints it.

2. On the project's page: Move work here, choose the file, read what it would bring over,
   confirm with the password. A file written while the original still had runs under way
   is held back, so that nothing is moved in the middle of a run, unless the
   administrator says those runs are stuck or can be ignored.

From a terminal that has `kubectl` for the cluster, as the original's controller host has,
the same is three commands and no browser:

```bash
kubectl -n engineering-control exec deploy/engineering-control-console -- \
  engineering-ctl records script > export_original_records.py
sudo /opt/engineering-control/venv/bin/python export_original_records.py \
  --project falcone-workflow --output falcone-workflow.records.json
sudo cat falcone-workflow.records.json | kubectl -n engineering-control exec -i \
  deploy/engineering-control-console -- engineering-ctl records bring-over falcone-workflow
```

`engineering-ctl records preview <project>` says what a file would bring over without
storing anything; `--even-if-running` moves the work although the original still ran
something; `engineering-ctl records status` says which projects have been moved;
`engineering-ctl records move-without-records <project>` moves a project and keeps
nothing of the original's.

What is brought over (`dashboard/bring_over.py`):

- The records as they are, into the tables of the same names this platform has from the
  original: campaigns, coverage cells, findings and their verifications, published issues,
  change sets, approvals, enhancements, backlog campaigns and the latest record of each
  issue. Nothing is recomputed, so an approval stays bound to the digest it was given for.
- Open work, as backlog items: a finding that was confirmed and neither published nor
  delivered becomes a proposed item in Code audit; an enhancement that waited for approval
  a proposed item in Enhancement, an approved one an accepted item.
- Marks on the issues the original knew: what it had done about each, and the pull request
  it had open, shown on the item so that the same work is not started twice.

The same file can be applied again; nothing is doubled. A project with nothing worth
keeping can be moved without a file. The original system is not touched by any of this.

### All the remaining projects in one pass

On the original's controller host, with `kubectl` for the cluster. Each project is
exported and brought over in turn; one the original still works on is held back and the
others go on. Nothing is started on the original for a project once it is moved.

```bash
kubectl -n engineering-control exec deploy/engineering-control-console -- \
  engineering-ctl records script > export_original_records.py
for project in falcone musematic llmwiki gntik-ui falcone-serverless; do
  sudo /opt/engineering-control/venv/bin/python export_original_records.py \
    --project "$project" --output "$project.records.json" &&
  sudo cat "$project.records.json" | kubectl -n engineering-control exec -i \
    deploy/engineering-control-console -- engineering-ctl records bring-over "$project"
done
kubectl -n engineering-control exec deploy/engineering-control-console -- \
  engineering-ctl records status
```

The last command lists every project with `"here": true` once its work is on this
platform. The files hold the projects' records (findings, approvals, issue texts): remove
them from the host when the status says what it should.

### Retiring the original's hosts

When `records status` says `"here": true` for every project, the original has nothing left
to do. Retiring it is done on its two hosts, by the administrator; this platform is not
involved and nothing here depends on those hosts. In this order:

1. On both hosts, stop and disable the original's units, so that nothing starts again
   after a restart:

   ```bash
   sudo systemctl disable --now 'engineering-*.service' 'engineering-*.timer' 'engineering-*.path'
   ```

   On the controller host this includes `engineering-infrastructure.service`, which stops
   the original's PostgreSQL and Temporal containers and keeps their data.

2. Keep a copy of the original's database before anything is removed. It is the only
   place that has what was not brought over (finished campaigns, transcripts, the record
   of what was done):

   ```bash
   sudo systemctl start engineering-infrastructure.service
   sudo docker exec engineering-postgresql sh -c 'pg_dumpall --username "$POSTGRES_USER"' \
     | gzip > engineering-control-original.sql.gz
   sudo systemctl stop engineering-infrastructure.service
   ```

   Keep the evidence directory (`/srv/engineering/evidence`) with it for as long as the
   records might be asked for.

3. The Hermes gateway on the controller host talked to the original's API. With the API
   stopped its engineering commands answer nothing; switch its engineering plugin off, or
   retire the gateway, as suits what else it is used for. The platform's own chat channel
   (`engineering-control-chat`) has taken its place.

4. Credentials that only the original used can be withdrawn: the GitHub tokens of its
   service identities, the subscription sign-ins on the worker host (the platform has its
   own, stored in the cluster), and the DNS or tunnel entries that pointed at the hosts.
   `ade.musematic.ai` already points at the cluster and stays.

5. What remains on the hosts (`/opt/engineering-control`, `/etc/engineering-control`,
   `/var/lib/engineering-control`, `/srv/engineering`) can be deleted once the copy of
   step 2 is somewhere safe. Until then the original can be started again exactly as it
   was, by enabling its units.

The original repository is not changed by any of this and keeps the original's code.

## Watching the platform

Every process says how it is doing on one more port (8799, `ENGINEERING_HEALTH_PORT`),
for the cluster alone: the port is in no Service and behind no route
(`src/engineering_control/health.py`).

- `/healthz` answers 200 while every loop the process has named turned within its time,
  and 503 with the names of the ones that did not. The launcher's pass over the work and
  the chat channel's two loops are watched this way, and the kubelet restarts a process
  whose loop stands. The console, the proxy, the tools and the gateway are probed on
  their own ports.
- `/metrics` gives the same and what the process counts, in the text format Prometheus
  reads. The launcher adds the state of the work, read from the records at that moment
  (`platform_metrics.py`): runs by state, how long the oldest queued run has waited, runs
  ended in the last hour, steps running, accounts by state, troubles not closed, queues,
  open items, backlogs that could not be synced, and whether the database answers.

To look by hand:

```bash
kubectl -n engineering-control port-forward deploy/engineering-control-launcher 8799 &
curl -s localhost:8799/metrics | grep -v '^#'
```

The pods carry the annotations `prometheus.io/scrape`, `prometheus.io/port` and
`prometheus.io/path`, which a Prometheus set up to follow annotations reads without more.
For a cluster with the Prometheus operator, `deploy/monitoring` has a PodMonitor, the
alert rules, and the network policy that lets the monitoring namespace reach the health
port. It is not part of `base`, because a cluster without the operator's kinds could not
take it. Set the namespace Prometheus runs in in `monitoring/network-policy.yaml`, then:

```bash
kubectl apply -k deploy/monitoring
```

Without any of that the platform still tells what matters where the administrator
already looks: a run that failed, an account that needs a sign-in, a queue that paused
and what the supervisor proposes are in the Inbox and are told in the chat channel once
each (see "The chat channel" and "Trouble with the work").

## When something is wrong

Each alert rule in `deploy/monitoring/rules.yaml` names one of the sections below. The
commands assume `kubectl` for the cluster; `<process>` is one of `console`, `launcher`,
`egress`, `tools`, `gateway`, `chat`.

### A process is down or restarts

```bash
kubectl -n engineering-control get pods
kubectl -n engineering-control describe pod -l app.kubernetes.io/component=<process>
kubectl -n engineering-control logs deploy/engineering-control-<process> --tail=100
kubectl -n engineering-control logs deploy/engineering-control-<process> --previous --tail=100
```

- `ImagePullBackOff`: the pull Secret is missing or its token has ended. See "Pulling the
  image".
- Restarted by its liveness probe, with `stalled: pass` (launcher) or `stalled: updates`
  or `news` (chat) in the events: a loop stood still. The restart is the remedy; if it
  repeats, the log before the restart (`--previous`) says what it was waiting for, most
  often the cluster's API or the database.
- A process that exits at start with a `ValidationError` names the setting it could not
  read: `base/configuration.yaml`, or a Secret that is not mounted.
- Nothing is lost by restarting any of them: `kubectl -n engineering-control rollout
  restart deploy/engineering-control-<process>`. The launcher picks every run up where its
  record says it is; a step whose pod is still there is read, not started again.

### The database does not answer

`engineering_database_up 0`, the console answering 503 on `/health/ready`, or
`launcher_pass_failed` in the launcher's log.

```bash
kubectl -n engineering-control get cluster.postgresql.cnpg.io
kubectl -n engineering-control get pods -l cnpg.io/cluster=engineering-control-postgres
kubectl -n engineering-control logs engineering-control-postgres-1 --tail=50
```

- The pod is not running: the operator (CloudNativePG, in its own namespace) brings it
  back; its events say why it cannot (most often the node or the volume).
- The pod runs and the platform still cannot connect: the password changed because the
  cluster was created again. Restart the six deployments ("Replacing a database").
- Runs under way are not lost while the database is away: the launcher's passes fail and
  go on when it is back, and the sandboxes' pods keep running meanwhile.

### Runs wait and do not start

The Runs page says for each run what it waits for. The usual reasons:

- "Waiting for a place on the sandbox node": the node is full, or it lost its label and
  taint ("The sandbox node"). `kubectl -n engineering-control-sandboxes get pods` shows
  what is running there. When the scheduler's words name an "untolerated taint" and no
  lack of CPU or memory, the node is low on disk, and a step the cluster ended for
  it says `node_low_on_disk` ("Where the sandbox node keeps its volumes").
- No account can be used: every account of the subscription the step needs is limited,
  paused or needs a sign-in. The Accounts page says which, and when a limit ends.
- As many steps as may run at once are running (`ENGINEERING_SANDBOX_PARALLEL_STEPS`), or
  the namespace's quota is reached (`deploy/sandboxes/quota.yaml`).
- The project is paused, a budget is reached, or the run belongs to a queue that is
  paused: the project's page and the Queues page say so ("Queues and budgets").

### Runs fail

A run that fails is told in the Inbox and in chat, and the supervisor looks at it by
itself ("Trouble with the work"): its diagnosis is on the run's page and in the
supervisor's record. To look yourself: the run's page shows every step with what it
printed; a step that never started says what the cluster answered. Several runs failing
at the same step within an hour is rarely the work itself: look at the accounts (a
subscription refusing), at the proxy's log (a host that is not named), and at
`kubectl -n engineering-control-sandboxes get events --sort-by=.lastTimestamp`.

### An account needs a new sign-in

The provider ended the sign-in. On the Accounts page, sign the account in again; the
platform stores the new sign-in in the sandbox namespace and tries it. Runs that waited
for the account go on by themselves. While no account of a subscription is ready, steps
that need it wait; they do not fail.

### A backlog is not in step with GitHub

The project's page says what GitHub answered. The usual reasons: the GitHub App is no
longer installed on the repository (install it again in the organisation's settings),
the repository was renamed or removed, or the App's key was replaced (create the Secret
`engineering-control-github-app` again, "The GitHub App", and restart the console, the
launcher and the tools). "Sync with GitHub" on the Backlog page tries at once.

### A sandbox cannot reach a host

```bash
kubectl -n engineering-control logs deploy/engineering-control-egress --tail=200 | grep egress_refused
```

Each refusal names the host and why. A host a project's work really needs is added to the
list ("The sandboxes' way out"); a project's own application is reached with a grant, by
naming the application and its other hosts on the project's page ("Code clean, and the
audits of the running application"). An agent asking for hosts nobody named is worth a
look at what it was doing: the run's page has its steps.

### The console's password is lost

```bash
kubectl -n engineering-control exec deploy/engineering-control-console -- \
  engineering-ctl dashboard reset-password --output-file /tmp/password
kubectl -n engineering-control exec deploy/engineering-control-console -- cat /tmp/password
kubectl -n engineering-control exec deploy/engineering-control-console -- rm /tmp/password
```

Every session that was signed in ends. Change the password after signing in if the
terminal's history is kept.

### The chat channel is silent

```bash
kubectl -n engineering-control logs deploy/engineering-control-chat --tail=50
```

`chat_not_set_up` says which of the two things it needs is missing: the bot's token (the
Secret `engineering-control-telegram`) or the administrator's account id (a setting).
`chat_transport_error` is Telegram not answering or refusing the token; after replacing
the token, restart the deployment, which reads it at start ("The chat channel").

### Going back to the release before

Every release is a commit of `base/kustomization.yaml` that names an image. Going back is
synchronising the application to the commit before. A migration that the newer release
applied stays applied. The platform's migrations so far only add tables and columns the
older code does not need to fill, so the release before runs on the newer schema; read
the migration (`migrations/versions/`) before going back across one that does more.

## What consolidation left behind

With phase 8 the platform stopped carrying the original's way of working: its workflows,
its command API, Temporal, the notifier and the evidence ingest are gone from the code
and from the cluster. The two objects that held a data volume and were no longer used
(the claim `engineering-control-evidence` and Temporal's PostgreSQL cluster) were removed
on the administrator's word. Three harmless things remain, each needing a command only
the administrator can run:

- The Secret `engineering-control-secrets` still holds the keys the removed processes
  read (`api.token`, `evidence-ingest.token`, the `*-runner.token` keys). Nothing mounts
  them; they go when the Secret is next created anew, or by hand.
- The certificates of the connection to Temporal were removed; the Secrets cert-manager
  made for them (`engineering-control-ca`, `engineering-control-temporal-tls`) stay until
  deleted: `kubectl -n engineering-control delete secret engineering-control-ca
  engineering-control-temporal-tls`.
- Two finished Jobs of Temporal's (`temporal-schema`, `temporal-namespace`) are still
  listed in the namespace. They ran as part of a synchronisation, which is why pruning
  does not take them: `kubectl -n engineering-control delete job temporal-schema
  temporal-namespace`.

The tables the original's records were brought into stay in the database as they are:
they are what "Moving a project's work here" filled, and nothing else writes them.

## The sandbox image

A run works in `images/sandbox`: the two agent clients (Claude Code and Codex), git, a
compiler, Node.js 22 with pnpm, Python (the base image's 3.11, and 3.12 as `python3.12`)
with uv, Go, the scanners (gitleaks, trivy, semgrep,
syft, kubeconform), and a browser for the flows that look at a running application
(the base image's Chromium, driven by the pinned Playwright driver through
`require('sandbox-browser')`, which sets it up for a sandbox). CI builds it, runs `images/sandbox/smoke-test.sh` against it and pushes
it to `ghcr.io/gntik-ai/engineering-control-kubernetes-sandbox`, tagged with its commit.
The launcher starts every step of every run from it.

- **Pinned.** The base image by digest; the Node packages by the integrity hashes of
  `node-tools/package-lock.json`; the Python packages by the hashes of `semgrep.lock`; the
  single binaries by the checksums of `tools.lock`; the Go toolchain by the checksum of
  `toolchains.lock` (the one the Go project publishes with the release); Python 3.12 by
  the digest of the image it is copied from (`PYTHON_IMAGE` in the Dockerfile, on the
  base image's Debian release). To change a version, change it there:
  `npm install --package-lock-only --ignore-scripts` in `node-tools/`,
  `uv pip compile --generate-hashes --python-version 3.11 --python-platform
  x86_64-unknown-linux-gnu` for semgrep, or a new version, checksum and URL in
  `tools.lock`. The smoke test fails when the image and the lock files disagree.
- **Empty of credentials.** No account is built in; a run's subscription sign-in is mounted
  for that run. There is no kubectl, helm, argocd, gh or ssh, and no file with a set-user
  bit. Publishing is the platform's, through the GitHub App.
- **Run as it is tested.** User 10002, read-only root filesystem, no capabilities; the
  workspace, the home directory and `/tmp` are volumes of the run.
- **Nothing fetched while a run works.** Go does not download another toolchain
  (`GOTOOLCHAIN=local`) and uv does not download another Python
  (`UV_PYTHON_DOWNLOADS=never`): a project that asks for a version the image does not
  have fails at its installation and says so. Go's modules and build results, like
  pnpm's store and uv's cache, are kept on the run's volume, so the steps without
  network find them.
- **Not in it yet.** The Rust toolchain that `falcone-serverless` needs; it is added
  when that project is moved here.

`docker run <image>` prints the version of every tool. `sandbox-step` is what a step runs: it
carries out the job the launcher wrote into `SANDBOX_JOB` (commands, in order) and ends
with one line the launcher reads the result from.

## Repository access for Argo CD

The repository is private. Argo CD reads it with a read-only deploy key: the private half is
stored in Argo CD as a credential for this repository only, the public half is added under
the repository's Settings → Deploy keys (without write access).

## Pulling the image

The image is in a private registry package. The application `engineering-control-registry`
creates the pull Secret from two Helm parameters, `username` and `token`, that are set in
Argo CD (application → Details → Parameters) and never stored in this repository. The token
is a GitHub classic token with only the `read:packages` scope. Both service accounts name
that Secret, so every pod uses it.
