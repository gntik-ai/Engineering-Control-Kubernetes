import { useTableOrder } from '../components/table-order';
import {
  Alert,
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  CardTitle,
  EmptyState,
  Field,
  FieldLabel,
  Input,
  Link,
  Page,
  PasswordInput,
  SimpleSelect,
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Textarea,
} from '@gntik-ai/ui';
import { ArrowLeft, Bot, CircleSlash, GitBranch, Trash2 } from '@gntik-ai/icons';
import { useEffect, useState } from 'react';
import {
  apiUrl,
  postJson,
  useResource,
  type FlowCatalogue,
  type Listing,
  type Run,
  type RunAmendment,
  type RunFollowed,
  type RunLine,
  type RunResult,
  type RunStep,
  type RunTask,
} from '../api';
import { Confirm } from '../confirm';
import { knownAs, modelAs } from '../modelChoice';
import { LoadError, ProjectFilter, RefreshButton, Rows, TableFrame, When, mono } from '../parts';
import { BatchesCard } from './Batches';
import { BASE, RouterLink, accountsUrl, navigate, setQuery, useLocation } from '../router';
import { FixAnswers, FixPlan, type FixPlanned, type FixRead, FixWeighed, type FixWeighing } from './FixReading';
import { API_PROVIDER_NAMES } from './FlowParts';
import { minutes, tokens, versionName } from './Flows';
import { RunGraph } from './RunGraph';
import { useSubmit } from './ProjectDialogs';

type Tone = 'neutral' | 'info' | 'success' | 'warning' | 'destructive';

const RUN_STATES: Record<Run['state'], { label: string; tone: Tone }> = {
  queued: { label: 'Queued', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  waiting: { label: 'Waits for you', tone: 'warning' },
  succeeded: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'destructive' },
  cancelled: { label: 'Stopped', tone: 'neutral' },
};

const STEP_STATES: Record<RunStep['state'], { label: string; tone: Tone }> = {
  pending: { label: 'Waiting', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  succeeded: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'destructive' },
  cancelled: { label: 'Stopped', tone: 'neutral' },
  skipped: { label: 'Not run', tone: 'neutral' },
};

const STEP_NAMES: Record<string, string> = {
  check: 'Ask the account',
  prepare: 'Check out the repository',
  install: 'Install the project',
  tests: 'Run the tests',
  implement: 'Implement',
  review: 'Review',
  verify: 'Test the change',
  scan: 'Scan for secrets',
  bundle: 'Collect the change',
  audit: 'Audit',
  plan: 'Plan the areas',
  discover: 'Look for enhancements',
  // The steps of a bug's fix.
  installed: 'What is installed on staging',
  staging: 'Show the bug on staging',
  suspects: 'Where the bug most likely is',
  reproduce: 'Write the bug’s test',
  shown: 'Run the bug’s test: it has to fail',
  fix_plan: 'Plan the fix',
  plan_read: 'Read the plan',
  fix: 'Fix the bug',
  fixed: 'Run the bug’s test: it has to pass',
  weigh: 'Weigh the fix',
  third: 'Read the fix a third time',
  gather: 'Ask the map about past bugs',
};
// In a run that produces items, these steps mean something else than in a delivery.
const PRODUCER_STEP_NAMES: Record<string, string> = { verify: 'Verify the findings', review: 'Review the proposals' };

// A note without a step goes to whichever begins next. Not an empty value: the selector
// shows that as nothing chosen.
const NEXT_STEP = '(next)';

/**
 * What the two answers to a run that waits are called and what each does: publishing a
 * change, publishing and merging it when the flow goes on to merge, or, when GitHub's
 * checks could not be read, looking at them again.
 */
function decisionWords(run: Run) {
  const repository = run.data.repository ?? 'the repository';
  const branch = run.data.base_branch ?? 'the branch it was opened against';
  if (run.outcome === 'checks_unreadable')
    return {
      publish: 'Look at the checks again',
      publishTitle: 'Look at GitHub’s checks again?',
      publishAbout:
        'The pull request is open already. GitHub’s checks on it are read again; nothing else is published. Do this once the GitHub App may read checks.',
      discard: 'Stop here',
      discardTitle: 'Stop the run here?',
      discardAbout: 'The run ends. The pull request stays open on GitHub and nothing is merged.',
    };
  if (run.outcome === 'issue_untold')
    return {
      publish: 'Write it to the issue again',
      publishTitle: 'Write to the issue what staging showed?',
      publishAbout:
        'What staging showed of the fix is written to the bug’s issue as a comment, once. A bug that is gone is closed where it is still open; one that still shows is opened again. Nothing else is published.',
      discard: 'Leave the issue as it is',
      discardTitle: 'Leave the issue as it is?',
      discardAbout: 'The run ends. What staging showed stays with the run and with the bug here; the issue on GitHub is not told.',
    };
  if (run.outcome === 'checks_passed')
    return {
      publish: 'Merge the pull request',
      publishTitle: 'Merge this pull request?',
      publishAbout: `The pull request is merged into ${branch} of ${repository} as it stood when GitHub’s checks were read. The checks are read once more first: what is red by then is not merged, and the run goes back to them. If GitHub refuses, the pull request stays open and the run says why.`,
      discard: 'Leave it open',
      discardTitle: 'Leave the pull request open?',
      discardAbout:
        'The run ends well. The pull request stays open on GitHub and nothing is merged. Nothing follows it from then on: before you merge it there yourself, look at its checks, as GitHub stops a red merge only where the branch requires them.',
    };
  const discard = {
    discard: 'Discard the change',
    discardTitle: 'Discard this change?',
    discardAbout:
      'The change is thrown away and nothing reaches GitHub. The issue stays in the backlog and can be delivered again.',
  };
  if (run.data.merges)
    return {
      ...discard,
      publish: 'Publish and merge',
      publishTitle: 'Publish and merge this change?',
      publishAbout: `A new branch with one commit is created on ${repository} and a pull request is opened for it. Once GitHub’s checks pass on it, the platform merges it into ${branch} without asking again. If the checks fail, the pull request stays open and nothing is merged.`,
    };
  return {
    ...discard,
    publish: 'Publish as pull request',
    publishTitle: 'Publish this change?',
    publishAbout: `A new branch with one commit is created on ${repository} and a pull request is opened for it. GitHub’s checks on it are followed and what is red is repaired; once they are green the run asks you before it merges, as this project is set to. Do not merge it by hand on GitHub.`,
  };
}

export const KINDS: Record<Run['kind'], string> = {
  account_check: 'Trying an account',
  deliver_issue: 'Delivering an item',
  audit_code: 'Auditing code',
  discover_enhancements: 'Looking for enhancements',
  evaluation: 'Trying a version of a flow',
  flow: 'Running a flow',
};

const PROVIDERS: Record<string, string> = { claude: 'Claude', chatgpt: 'ChatGPT', ...API_PROVIDER_NAMES };
/** What a call cost, in US dollars: small sums keep the fractions of a cent. */
const dollars = (amount: number) => '$' + (amount < 1 ? amount.toFixed(4) : amount.toFixed(2));

export function RunState({ run }: { run: Pick<Run, 'state'> }) {
  const shown = RUN_STATES[run.state];
  return (
    <Badge tone={shown.tone} size="sm">
      {shown.label}
    </Badge>
  );
}

/** The states of a run that has ended: only such a run can be deleted. */
const ENDED: Run['state'][] = ['succeeded', 'failed', 'cancelled'];
const ABOUT_DELETING =
  'What it used no longer counts in the totals and on the dashboard. What it left outside the platform stays: a pull request, a branch, the items it proposed.';

const active = (run: Pick<Run, 'state'> | null | undefined) =>
  run?.state === 'queued' || run?.state === 'running';

export function RunsPage() {
  const order = useTableOrder();
  const [busy, setBusy] = useState(false);
  const project = useLocation().query.get('project');
  const runs = useResource<Listing<Run>>(apiUrl('runs', { project }), busy ? 5_000 : 30_000);
  const any = runs.data?.items.some(active) ?? false;
  useEffect(() => setBusy(any), [any]);
  const [removing, setRemoving] = useState<Run | null>(null);
  const [sweeping, setSweeping] = useState(false);
  const [age, setAge] = useState('30');
  const [notice, setNotice] = useState<string | null>(null);
  const ended = runs.data?.items.some((run) => ENDED.includes(run.state)) ?? false;
  return (
    <Page
      title="Runs"
      description="Work done in sandboxes: every run with what it is doing or how it ended."
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <RefreshButton resource={runs} />
          <Button variant="secondary" size="sm" icon={Trash2} disabled={!ended} onClick={() => setSweeping(true)}>
            Delete ended runs
          </Button>
        </div>
      }
    >
      {removing ? (
        <Confirm
          title={`Delete the run ${removing.title}?`}
          about={ABOUT_DELETING}
          action="Delete the run"
          destructive
          run={() => postJson(`runs/${removing.id}/remove`)}
          onClose={() => setRemoving(null)}
          onDone={() => {
            setNotice(`The run ${removing.title} was deleted.`);
            runs.reload();
          }}
        />
      ) : null}
      {sweeping ? (
        <Confirm
          title={project ? `Delete the ended runs of ${project}?` : 'Delete the ended runs of every project?'}
          about={`Every run that has ended, as long ago as you choose, is deleted with its steps and logs. ${ABOUT_DELETING} Runs that are queued, running or waiting for you stay.`}
          action="Delete them"
          destructive
          password
          run={(password) =>
            postJson<{ removed: number }>('runs/remove-ended', {
              current_password: password,
              project,
              days: Number(age),
            })
          }
          onClose={() => setSweeping(false)}
          onDone={(result) => {
            const count = (result as { removed: number }).removed;
            setNotice(count ? `${count.toLocaleString('en')} ${count === 1 ? 'run was' : 'runs were'} deleted.` : 'No run had ended that long ago.');
            runs.reload();
          }}
        >
          <Field>
            <FieldLabel>Which ones</FieldLabel>
            <SimpleSelect
              aria-label="Which ended runs"
              className="w-full"
              items={[
                { value: '0', label: 'All that have ended' },
                { value: '7', label: 'Ended more than 7 days ago' },
                { value: '30', label: 'Ended more than 30 days ago' },
                { value: '90', label: 'Ended more than 90 days ago' },
              ]}
              value={age}
              onValueChange={(next) => setAge(next ?? '30')}
            />
          </Field>
        </Confirm>
      ) : null}
      <div className="grid gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <ProjectFilter value={project} onChange={(value) => setQuery({ project: value })} />
        </div>
        <LoadError resource={runs} />
        {notice ? <Alert tone="success" title={notice} onDismiss={() => setNotice(null)} /> : null}
        {runs.data?.items.length === 0 ? (
          <EmptyState
            icon={Bot}
            title={project ? 'Nothing has run for this project yet' : 'Nothing has run yet'}
            description={<>Try an account in <Link href={accountsUrl(project)}>Global settings → Accounts</Link>, or start an item from the backlog.</>}
          />
        ) : (
          <TableFrame>
            <Table>
              <TableCaption className="sr-only">Runs</TableCaption>
              <TableHeader>
                <TableRow>
                  <TableHead {...order.header('run')}>Run</TableHead>
                  <TableHead {...order.header('project')}>Project</TableHead>
                  <TableHead {...order.header('state')}>State</TableHead>
                  <TableHead {...order.header('outcome')}>What happened</TableHead>
                  <TableHead {...order.header('started')}>Started</TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <Rows resource={runs} columns={6} empty="Nothing has run yet">
                  {(items) =>
                    order.rows(items, {
                  run: r => r.title,
                  project: r => r.project,
                  state: r => r.state,
                  outcome: r => r.detail,
                  started: r => r.started_at ?? r.created_at,
                }).map((run) => (
                      <TableRow key={run.id}>
                        <TableCell className="max-w-md">
                          <Link href={`${BASE}/run?id=${run.id}`} className="font-medium">
                            {run.title}
                          </Link>
                          <div className="text-[12px] text-muted-foreground">{KINDS[run.kind] ?? run.kind}</div>
                        </TableCell>
                        <TableCell className={mono}>{run.project ?? '—'}</TableCell>
                        <TableCell>
                          <RunState run={run} />
                        </TableCell>
                        <TableCell className="max-w-md text-[13px] text-muted-foreground">{run.detail ?? '—'}</TableCell>
                        <TableCell>
                          <When value={run.started_at ?? run.created_at} />
                        </TableCell>
                        <TableCell className="text-right">
                          {ENDED.includes(run.state) ? (
                            <Button
                              variant="ghost"
                              size="sm"
                              icon={Trash2}
                              aria-label={`Delete the run ${run.title}`}
                              onClick={() => setRemoving(run)}
                            />
                          ) : null}
                        </TableCell>
                      </TableRow>
                    ))
                  }
                </Rows>
              </TableBody>
            </Table>
          </TableFrame>
        )}
        <BatchesCard />
      </div>
    </Page>
  );
}

function DecideDialog({
  run,
  decision,
  onOpenChange,
  onDone,
}: {
  run: Run;
  decision: 'publish' | 'discard' | null;
  onOpenChange: (open: boolean) => void;
  onDone: () => void;
}) {
  const [password, setPassword] = useState('');
  const { pending, problem, submit, reset } = useSubmit(
    () => postJson<Run>(`runs/${run.id}/decide`, { decision, current_password: password }),
    () => {
      onDone();
      onOpenChange(false);
    },
  );
  useEffect(() => {
    if (!decision) return;
    setPassword('');
    reset();
    // Only when it opens: the password field and the last error are cleared.
  }, [decision]);
  const publish = decision === 'publish';
  const words = decisionWords(run);
  return (
    <AlertDialog open={decision !== null} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader tone={publish || run.outcome === 'checks_passed' ? undefined : 'destructive'}>
          <AlertDialogTitle>{publish ? words.publishTitle : words.discardTitle}</AlertDialogTitle>
          <AlertDialogDescription>{publish ? words.publishAbout : words.discardAbout}</AlertDialogDescription>
        </AlertDialogHeader>
        {problem ? <Alert tone="destructive" title={problem} /> : null}
        <Field>
          <FieldLabel>Your password, to confirm</FieldLabel>
          <PasswordInput
            name="current_password"
            autoComplete="current-password"
            maxLength={128}
            value={password}
            onValueChange={setPassword}
          />
        </Field>
        <AlertDialogFooter>
          <AlertDialogCancel>Not now</AlertDialogCancel>
          <Button
            variant={publish ? 'primary' : 'destructive'}
            loading={pending}
            disabled={!password}
            onClick={() => void submit()}
          >
            {publish ? words.publish : words.discard}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

interface SuspectsFound {
  files?: { place: number; path: string; why: string[] }[];
  alike?: { number: number | null; title: string; pull: number | null; files: string[]; more_files?: number }[];
}

/** Where the bug most likely is, as a step ranked it: the files, and how bugs like it were fixed. */
function Suspects({ found }: { found: SuspectsFound }) {
  const files = found.files ?? [];
  const alike = found.alike ?? [];
  if (!files.length) return null;
  return (
    <div className="grid gap-2">
      <div>
        <div className="text-[12px] font-medium text-muted-foreground">Where the bug most likely is</div>
        <ol className="mt-1 grid gap-0.5 text-[13px]">
          {files.map((file) => (
            <li key={file.path}>
              <span className="text-muted-foreground">{file.place}. </span>
              <span className="font-mono text-[12px] text-foreground">{file.path}</span>
              {file.why.length ? <span className="text-muted-foreground"> · {file.why.join('; ')}</span> : null}
            </li>
          ))}
        </ol>
      </div>
      {alike.length ? (
        <div>
          <div className="text-[12px] font-medium text-muted-foreground">Bugs like it that were fixed before</div>
          <ul className="mt-1 grid gap-0.5 text-[13px]">
            {alike.map((bug) => (
              <li key={bug.number ?? bug.title}>
                #{bug.number} {bug.title}
                <span className="text-muted-foreground">
                  {' '}
                  · {bug.pull ? `pull request #${bug.pull}` : 'a commit'} ·{' '}
                  <span className="font-mono text-[12px]">{bug.files.join(', ')}</span>
                  {bug.more_files ? ` and ${bug.more_files} more` : ''}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function Step({ step, producer = false }: { step: RunStep; producer?: boolean }) {
  // The output of the step that is running, or that failed, is what one came to see.
  const [open, setOpen] = useState(step.state === 'running' || step.state === 'failed');
  const shown = STEP_STATES[step.state];
  return (
    <Card>
      <CardBody className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className={mono}>{step.position}</span>
          <span className="font-medium">
            {(producer ? PRODUCER_STEP_NAMES[step.name] : undefined) ?? STEP_NAMES[step.name] ?? step.name}
          </span>
          <Badge tone={shown.tone} size="sm">
            {shown.label}
          </Badge>
          {step.provider ? (
            <Badge tone="neutral" size="sm">
              {step.provider
                .split(',')
                .map((name) => PROVIDERS[name] ?? name)
                .join(' or ')}
            </Badge>
          ) : null}
          {step.usage?.provider ? (
            <Badge tone="neutral" size="sm">
              {PROVIDERS[step.usage.provider] ?? step.usage.provider}
              {step.usage.account ? ' · ' + step.usage.account : ''}
            </Badge>
          ) : null}
          {step.input?.prompt?.agent ? (
            <Badge tone="neutral" size="sm" title="The agent this task named: its instructions and skills went with the task">
              Agent: {step.input.prompt.agent}
            </Badge>
          ) : null}
          {step.worked_with ? (
            <Badge tone="neutral" size="sm" title={knownAs(step.worked_with)}>
              {modelAs(undefined, step.worked_with.model, step.worked_with.effort)}
              {step.worked_with.known === 'own' ? ' (the client’s own choice)' : ''}
            </Badge>
          ) : step.input?.model ? (
            <Badge tone="neutral" size="sm">
              {[step.input.model.model, step.input.model.effort ? `${step.input.model.effort} reasoning` : null]
                .filter(Boolean)
                .join(', ')}
            </Badge>
          ) : null}
          <span className="ml-auto flex items-center gap-3 text-[12px] text-muted-foreground">
            {step.input?.round && step.input.round > 1 ? <span>Round {step.input.round}</span> : null}
            {step.usage ? (
              <span title={`${step.usage.input.toLocaleString('en')} read${step.usage.cache_write ? ` (${step.usage.cache_write.toLocaleString('en')} of them kept in the provider's cache)` : ''}, ${step.usage.output.toLocaleString('en')} written, ${step.usage.cached.toLocaleString('en')} read again from cache${step.usage.batch ? ', asked in a batch' : ''}`}>
                {tokens(step.usage.tokens)} tokens
                {step.usage.cost !== undefined ? ', ' + dollars(step.usage.cost) : ''}
              </span>
            ) : null}
            {step.started_at ? <When value={step.started_at} /> : null}
          </span>
        </div>
        {step.detail ? <p className="text-[13px] text-muted-foreground">{step.detail}</p> : null}
        {step.output?.suspects ? <Suspects found={step.output.suspects as SuspectsFound} /> : null}
        {typeof step.output?.cause === 'string' && Array.isArray(step.output?.changes) ? (
          <FixPlan plan={step.output as FixPlanned} />
        ) : null}
        {step.output?.read ? <FixAnswers read={step.output.read as FixRead} /> : null}
        {step.output && ('in_doubt' in step.output || 'unweighed' in step.output) ? (
          <FixWeighed weighed={step.output as FixWeighing} />
        ) : null}
        {typeof step.output?.report === 'string' && step.output.report ? (
          <div>
            <div className="text-[12px] font-medium text-muted-foreground">What it reported</div>
            <pre className="mt-1 max-h-96 overflow-auto rounded-md border border-border bg-muted/40 p-3 text-[13px] leading-relaxed whitespace-pre-wrap break-words">
              {step.output.report}
            </pre>
          </div>
        ) : null}
        {Array.isArray(step.output?.plan) && step.output.plan.length ? (
          <div>
            <div className="text-[12px] font-medium text-muted-foreground">Its plan at this step</div>
            <ul className="mt-1 grid gap-0.5 text-[13px]">
              {(step.output.plan as { step?: string; state?: string }[]).map((entry, index) => (
                <li key={index} className={entry.state === 'done' ? 'text-muted-foreground line-through' : ''}>
                  {entry.state === 'doing' ? '→ ' : ''}
                  {entry.step}
                </li>
              ))}
            </ul>
            {typeof step.output.notes === 'string' && step.output.notes ? (
              <p className="mt-1 text-[12px] text-muted-foreground whitespace-pre-wrap">
                Its notes: {step.output.notes}
              </p>
            ) : null}
          </div>
        ) : null}
        {step.input?.chose?.map((chosen, index) => (
          <p key={index} className="text-[13px] text-muted-foreground">
            Then the flow asked (<span className="font-mono text-[12px]">{chosen.task}</span>): {chosen.asked}?{' '}
            <span className="font-medium text-foreground">{chosen.way === 'yes' ? 'Yes' : 'No'}</span>.
          </p>
        ))}
        {step.log ? (
          <div>
            <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
              {step.usage?.provider
                ? open
                  ? 'Hide what was asked and answered'
                  : 'Show what was asked and answered'
                : open
                  ? 'Hide what it printed'
                  : 'Show what it printed'}
            </Button>
            {open ? (
              <pre
                tabIndex={0}
                aria-label={`Output of step ${step.position}`}
                className="mt-2 max-h-96 overflow-auto rounded-md border border-border bg-background p-3 font-mono text-[12px] leading-relaxed whitespace-pre-wrap break-words"
              >
                {step.log.replace(/\n?::sandbox-(result|artifact)::\S*/g, '').trimEnd()}
              </pre>
            ) : null}
          </div>
        ) : null}
      </CardBody>
    </Card>
  );
}

const FILE_STATUS: Record<string, { label: string; tone: Tone }> = {
  A: { label: 'Added', tone: 'success' },
  M: { label: 'Changed', tone: 'info' },
  D: { label: 'Deleted', tone: 'destructive' },
  T: { label: 'Changed', tone: 'info' },
};

function Change({ change }: { change: NonNullable<Run['data']['change']> }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>The change</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3">
        <p className="text-[13px] text-muted-foreground">{change.summary}</p>
        <ul className="grid gap-1">
          {change.files.map((file) => (
            <li key={file.path} className="flex items-center gap-2">
              <Badge tone={FILE_STATUS[file.status]?.tone ?? 'neutral'} size="sm">
                {FILE_STATUS[file.status]?.label ?? file.status}
              </Badge>
              <span className="font-mono text-[12px]">{file.path}</span>
            </li>
          ))}
        </ul>
        <pre
          tabIndex={0}
          aria-label="The change as a diff"
          className="max-h-[32rem] overflow-auto rounded-md border border-border bg-background p-3 font-mono text-[12px] leading-relaxed"
        >
          {change.diff}
        </pre>
        {change.diff_complete ? null : (
          <p className="text-[12px] text-muted-foreground">
            The diff is longer than is shown here. The pull request shows all of it.
          </p>
        )}
      </CardBody>
    </Card>
  );
}

const DISPOSITIONS: Record<string, { label: string; tone: Tone }> = {
  CONFIRMED: { label: 'Confirmed', tone: 'success' },
  REJECTED: { label: 'Not reproduced', tone: 'neutral' },
  FLAKY: { label: 'Reproduced once only', tone: 'warning' },
  BLOCKED: { label: 'Not judged', tone: 'warning' },
  DUPLICATE: { label: 'Already known', tone: 'neutral' },
  APPROVE: { label: 'Approved in review', tone: 'success' },
  REQUEST_CHANGES: { label: 'Would need changes', tone: 'warning' },
  NOT_REVIEWED: { label: 'Not reviewed', tone: 'warning' },
};

function Names({ title, values }: { title: string; values: string[] | undefined }) {
  if (!values?.length) return null;
  return (
    <div>
      <p className="text-[12px] font-medium text-muted-foreground">{title}</p>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-[13px]">
        {values.map((value, index) => (
          <li key={index}>{value}</li>
        ))}
      </ul>
    </div>
  );
}

/** What an audit or a search for enhancements ended with: each candidate and what became of it. */
function Produced({ run, result }: { run: Run; result: RunResult }) {
  const entries = result.findings ?? result.proposals ?? [];
  // What the run produced says what kind of run it was, whatever its flow is called.
  const audit = result.findings !== undefined;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{audit ? 'Findings' : 'Proposals'}</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-4">
        {result.summary ? <p className="text-[13px] text-muted-foreground">{result.summary}</p> : null}
        {entries.length ? (
          <ul className="grid gap-3">
            {entries.map((entry) => (
              <li key={entry.number} className="grid gap-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={DISPOSITIONS[entry.disposition]?.tone ?? 'neutral'} size="sm">
                    {DISPOSITIONS[entry.disposition]?.label ?? entry.disposition}
                  </Badge>
                  <span className="text-[13px] font-medium">{entry.title}</span>
                  {entry.severity ? (
                    <Badge tone="neutral" size="sm">
                      {entry.severity}
                    </Badge>
                  ) : null}
                  {entry.risk ? (
                    <Badge tone="neutral" size="sm">
                      Risk {entry.risk}
                    </Badge>
                  ) : null}
                  {entry.area ? <span className="text-[12px] text-muted-foreground">in {entry.area}</span> : null}
                  {entry.item_id && run.project ? (
                    <Link href={`${BASE}/backlog?project=${run.project}&item=${entry.item_id}`}>Open the item</Link>
                  ) : null}
                </div>
                {entry.duplicate_of ? (
                  <p className="text-[12px] text-muted-foreground">Same as: {entry.duplicate_of}</p>
                ) : null}
                {entry.notes
                  .filter((note) => note)
                  .map((note, index) => (
                    <p key={index} className="text-[12px] text-muted-foreground">
                      {note}
                    </p>
                  ))}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-[13px]">{audit ? 'The audit reported no finding.' : 'The search proposed nothing.'}</p>
        )}
        {result.areas?.length ? (
          <div>
            <p className="text-[12px] font-medium text-muted-foreground">Areas, the riskiest first</p>
            <ul className="mt-1 grid gap-2">
              {result.areas.map((area) => (
                <li key={area.name} className="text-[13px]">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{area.name}</span>
                    <Badge tone={area.blocked ? 'warning' : area.confirmed ? 'success' : 'neutral'} size="sm">
                      {area.blocked
                        ? 'Could not be audited'
                        : area.candidates
                          ? `${area.confirmed} of ${area.candidates} confirmed`
                          : 'Nothing found'}
                    </Badge>
                    <span className="font-mono text-[12px] text-muted-foreground">{area.paths.join(' ')}</span>
                  </div>
                  {area.summary ? <p className="text-[12px] text-muted-foreground">{area.summary}</p> : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <Names title="Looked at" values={result.covered} />
        <Names title="Not looked at" values={result.not_covered} />
        <Names title="Questions for you" values={result.open_questions} />
      </CardBody>
    </Card>
  );
}

/** Where a run stands in the line of calls to models, and its turn said from its own page. */
function LinePlace({ id, line, running, reload }: { id: string; line: RunLine; running: boolean; reload: () => void }) {
  const [pending, setPending] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  if (!running && !line.mark && line.calls.length === 0) return null;
  const say = (action: 'front' | 'hold' | 'release') => {
    setPending(action);
    setProblem(null);
    postJson(`calls/runs/${id}/${action}`)
      .then(reload)
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be changed.'))
      .finally(() => setPending(null));
  };
  const some = (count: number, one: string, many: string) => `${count.toLocaleString('en')} ${count === 1 ? one : many}`;
  const said: string[] = [];
  if (line.out) said.push(`${some(line.out, 'call is', 'calls are')} out`);
  if (line.waiting) {
    const waits = some(line.waiting, 'call waits', 'calls wait');
    if (line.why === 'emptied') said.push(`${waits} while the line is being emptied`);
    else if (line.why === 'held') said.push(`${waits}: the run is held`);
    else if (line.in_front === null) said.push(`${waits} for an account`);
    else
      said.push(
        `${waits}, ` +
          (line.in_front === 0 ? 'next to be sent' : `${some(line.in_front, 'call goes', 'calls go')} before`) +
          (line.about_seconds
            ? `, about ${line.about_seconds < 120 ? Math.round(line.about_seconds) + ' s' : Math.round(line.about_seconds / 60) + ' min'}`
            : ''),
      );
  }
  return (
    <section className="grid gap-2 rounded-lg border border-border p-3" id="run-line">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-foreground">In the line of calls</h2>
        {line.mark === 'front' ? (
          <Badge tone="info" size="sm">
            In front
          </Badge>
        ) : line.mark === 'held' ? (
          <Badge tone="warning" size="sm">
            Held
          </Badge>
        ) : null}
        <span className="text-[13px] text-muted-foreground">
          {said.length ? said.join('; ') + '.' : 'No call of this run is out and none waits.'}{' '}
          {line.mark === 'held' ? 'It sends nothing until it is let go; what it has out still comes back.' : ''}
        </span>
        <span className="ms-auto inline-flex flex-wrap gap-1.5">
          {line.mark ? (
            <Button size="sm" variant="secondary" loading={pending === 'release'} disabled={pending !== null} onClick={() => say('release')}>
              {line.mark === 'held' ? 'Let it go' : 'Back to its turn'}
            </Button>
          ) : null}
          {line.mark !== 'front' ? (
            <Button size="sm" variant="secondary" loading={pending === 'front'} disabled={pending !== null} onClick={() => say('front')}>
              Put in front
            </Button>
          ) : null}
          {line.mark !== 'held' ? (
            <Button size="sm" variant="secondary" loading={pending === 'hold'} disabled={pending !== null} onClick={() => say('hold')}>
              Hold
            </Button>
          ) : null}
          <Button size="sm" variant="ghost" render={<RouterLink href={`${BASE}/calls`} />}>
            The line
          </Button>
        </span>
      </div>
      {problem ? <Alert tone="destructive" title={problem} /> : null}
      {line.calls.length ? (
        <ul className="grid gap-0.5 text-[13px]">
          {line.calls.map((call, index) => (
            <li key={index} className="flex flex-wrap items-baseline gap-x-2">
              <Badge tone={call.state === 'out' ? 'info' : 'warning'} size="sm">
                {call.state === 'out' ? 'Out' : 'Waiting its turn'}
              </Badge>
              <span>{call.account ?? `an account of ${call.provider}`}</span>
              {call.model ? <span className="font-mono text-[12px] text-muted-foreground">{call.model}</span> : null}
              {call.about ? <span className="text-muted-foreground">{call.about}</span> : null}
              <span className="text-muted-foreground">
                since <When value={call.since} />
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

const STAGE_SAYS: Record<string, string> = {
  A: 'whether the bug shows',
  B: 'the fix, made and checked',
  C: 'the pull request and its checks',
  D: 'the deployment and the last check',
};
const MOMENT_SAYS: Record<string, string> = {
  stage: 'End of a stage',
  answer: 'Not the expected answer',
  rounds: 'More rounds than usual',
  slow: 'Longer than usual',
};
const ACTION_SAYS: Record<string, { label: string; tone: Tone }> = {
  applied: { label: 'Done', tone: 'success' },
  pending: { label: 'Waits for you', tone: 'warning' },
  accepted: { label: 'Accepted', tone: 'success' },
  rejected: { label: 'Dismissed', tone: 'neutral' },
  refused: { label: 'Refused by a rule', tone: 'destructive' },
  failed: { label: 'Failed', tone: 'destructive' },
};

/** A run that failed: taken up again at the task it failed at, with what it had made, while its volume is kept. */
function TakeUp({
  id,
  stands,
  canAdd,
  reload,
}: {
  id: string;
  stands: NonNullable<RunFollowed['take_up']>;
  canAdd: NonNullable<RunFollowed['can_add']>;
  reload: () => void;
}) {
  const [adding, setAdding] = useState<string[]>([]);
  const [keep, setKeep] = useState(true);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  if (!stands.can && !stands.why_not) return null;
  const go = (held: boolean, atPullRequest = false) => {
    setPending(true);
    setProblem(null);
    postJson<unknown>(
      `runs/${id}/take-up`,
      atPullRequest ? { at_pull_request: true } : { held, add: adding, keep: adding.length > 0 && keep },
    )
      .then(() => reload())
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be taken up.'))
      .finally(() => setPending(false));
  };
  return (
    <section className="grid gap-2 rounded-lg border border-border p-3" id="run-take-up">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-foreground">Take it up again</h2>
        {stands.can ? (
          <span className="ms-auto flex flex-wrap gap-2">
            {stands.or_at ? (
              <Button size="sm" variant="ghost" disabled={pending} onClick={() => go(false, true)}>
                Take it up at its pull request ({stands.or_at})
              </Button>
            ) : null}
            <Button size="sm" variant="ghost" disabled={pending} onClick={() => go(true)}>
              Take it up, held
            </Button>
            <Button size="sm" variant="secondary" loading={pending} disabled={pending} onClick={() => go(false)}>
              Take it up again at {stands.at}
            </Button>
          </span>
        ) : null}
      </div>
      {stands.can && stands.at_pull_request ? (
        <p className="text-[13px] text-muted-foreground">
          The run opened a pull request, and it goes on there, at <span className={mono}>{stands.at}</span>: GitHub
          and staging are read afresh, a check GitHub cancelled is started again, what is green is merged, and what is
          red is repaired on a fresh clone of the pull request. Nothing the run had made is needed for that.
          {stands.times ? ` It was taken up again ${stands.times === 1 ? 'once' : `${stands.times} times`} already.` : ''}
        </p>
      ) : stands.can ? (
        <p className="text-[13px] text-muted-foreground">
          The run failed at <span className={mono}>{stands.at}</span>. It can go on from there with everything it had made: nothing it did is done
          again. Held, it waits before that step begins, so that a note, a change of the run or something for its
          sandbox can be given it first; it goes on when you let it.
          {stands.until ? (
            <>
              {' '}
              What it made is kept until <When value={stands.until} />.
            </>
          ) : null}
          {stands.times ? ` It was taken up again ${stands.times === 1 ? 'once' : `${stands.times} times`} already.` : ''}
        </p>
      ) : (
        <p className="text-[13px] text-muted-foreground">This run cannot be taken up again where it failed. {stands.why_not}</p>
      )}
      {stands.can && canAdd.length ? (
        <div className="grid gap-1" id="run-take-up-add">
          <p className="text-[12px] text-muted-foreground">
            Add to its sandbox first, where the step failed for want of it. A step of its own adds it, then{' '}
            <span className={mono}>{stands.at}</span> runs:
          </p>
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {canAdd.map((entry) => (
              <label key={entry.key} className="flex items-baseline gap-2 text-[13px]" title={entry.adds}>
                <input
                  type="checkbox"
                  checked={adding.includes(entry.key)}
                  onChange={(event) =>
                    setAdding(event.target.checked ? [...adding, entry.key] : adding.filter((key) => key !== entry.key))
                  }
                />
                {entry.title}
              </label>
            ))}
            {adding.length ? (
              <label className="flex items-baseline gap-2 text-[13px]">
                <input type="checkbox" checked={keep} onChange={(event) => setKeep(event.target.checked)} />
                Also for this project&rsquo;s next runs
              </label>
            ) : null}
          </div>
        </div>
      ) : null}
      {problem ? <Alert tone="destructive" title={problem} /> : null}
    </section>
  );
}

/** What whoever follows the run added, said and did; the pause; and a note for a step to come. */
function Followed({ id, followed, running, spent, reload }: { id: string; followed: RunFollowed; running: boolean; spent: boolean; reload: () => void }) {
  const [pending, setPending] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [pausing, setPausing] = useState(false);
  const [why, setWhy] = useState('');
  const [noting, setNoting] = useState(false);
  const [note, setNote] = useState('');
  const [noteFor, setNoteFor] = useState(NEXT_STEP);
  const [changing, setChanging] = useState(false);
  const { paused, notes, said, actions, rounds } = followed;
  const made = followed.made ?? [];
  const provided = followed.provided ?? [];
  if (!running && !spent && !paused && notes.length === 0 && said.length === 0 && actions.length === 0 && made.length === 0) return null;
  const [offered, setOffered] = useState<{ flow: string; version: number; problems?: unknown[] } | null>(null);
  const send = (key: string, path: string, body?: Record<string, unknown>, then?: (answer: unknown) => void) => {
    setPending(key);
    setProblem(null);
    postJson<unknown>(path, body)
      .then((answer) => {
        then?.(answer);
        reload();
      })
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be changed.'))
      .finally(() => setPending(null));
  };
  const waiting = notes.filter((entry) => entry.told_to === null && !entry.taken_back);
  // The steps that are told something: only they can be given a note.
  const told = (followed.tasks ?? []).filter((entry) => 'instruction' in entry.settings || 'models' in entry.settings);
  return (
    <section className="grid gap-2 rounded-lg border border-border p-3" id="run-followed">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-foreground">Following this run</h2>
        {paused ? (
          <Badge tone="warning" size="sm">
            Held at the end of its step
          </Badge>
        ) : null}
        <span className="text-[13px] text-muted-foreground">
          {rounds.used > 1
            ? `Round ${rounds.used}` +
              (rounds.usual_most !== null ? `; the last ${rounds.read_from_runs} runs of its flow that ended well used at most ${rounds.usual_most}.` : '.')
            : ''}
        </span>
        <span className="ms-auto inline-flex flex-wrap gap-1.5">
          {paused ? (
            <Button size="sm" variant="secondary" loading={pending === 'resume'} disabled={pending !== null} onClick={() => send('resume', `runs/${id}/resume`)}>
              Let it go on
            </Button>
          ) : running ? (
            <Button size="sm" variant="secondary" disabled={pending !== null} onClick={() => setPausing(!pausing)}>
              Pause at the end of its step
            </Button>
          ) : null}
          {running ? (
            <Button size="sm" variant="secondary" disabled={pending !== null} onClick={() => setNoting(!noting)}>
              Add a note for a step
            </Button>
          ) : null}
          {(running || spent) && followed.tasks?.length ? (
            <Button size="sm" variant="secondary" disabled={pending !== null} onClick={() => setChanging(!changing)}>
              {spent ? 'Give it more time' : 'Change this run'}
            </Button>
          ) : null}
        </span>
      </div>
      {paused ? (
        <p className="text-[13px]">
          Paused by the {paused.by} <When value={paused.at} />: {paused.why} The step that was under way ended as it began;
          nothing further begins until the run is let go on. Nothing is lost.
        </p>
      ) : null}
      {problem ? <Alert tone="destructive" title={problem} /> : null}
      {offered ? (
        <Alert tone="info" title={`It is in the draft of the flow ${offered.flow} now.`}>
          The flow itself is as it was. Try the draft in the Lab and publish it like any draft; until then no other run
          follows it.
          {offered.problems?.length ? ` The draft has ${offered.problems.length} thing${offered.problems.length === 1 ? '' : 's'} to look at in the designer.` : ''}
        </Alert>
      ) : null}
      {pausing && !paused ? (
        <Field>
          <FieldLabel required>Why the run is paused</FieldLabel>
          <Textarea value={why} onValueChange={setWhy} rows={2} maxRows={5} maxLength={600} />
          <div>
            <Button
              size="sm"
              loading={pending === 'pause'}
              disabled={pending !== null || why.trim().length < 8}
              onClick={() =>
                send('pause', `runs/${id}/pause`, { why: why.trim() }, () => {
                  setPausing(false);
                  setWhy('');
                })
              }
            >
              Pause the run
            </Button>
          </div>
        </Field>
      ) : null}
      {noting ? (
        <Field>
          {told.length ? (
            <>
              <FieldLabel>For which step</FieldLabel>
              <SimpleSelect
                aria-label="For which step"
                items={[
                  { value: NEXT_STEP, label: 'The step that begins next' },
                  ...told.map((entry) => ({ value: entry.id, label: `${entry.id} (${entry.title})` })),
                ]}
                value={noteFor}
                onValueChange={(next) => setNoteFor(next || NEXT_STEP)}
              />
            </>
          ) : null}
          <FieldLabel required>The note</FieldLabel>
          <Textarea aria-label="The note" value={note} onValueChange={setNote} rows={3} maxRows={8} maxLength={1200} />
          <p className="text-[12px] text-muted-foreground">
            {note.length.toLocaleString('en')} of 1,200 characters. It is added to what that step is told, once. It takes
            nothing of the step&rsquo;s instruction away, and it can be taken back until a step was told it. A run taken up at
            its review begins with the review: a note for whoever corrects the change is for the step implement.
          </p>
          <div>
            <Button
              size="sm"
              loading={pending === 'note'}
              disabled={pending !== null || note.trim().length < 8}
              onClick={() =>
                send('note', `runs/${id}/notes`, { text: note.trim(), ...(noteFor === NEXT_STEP ? {} : { step: noteFor }) }, () => {
                  setNoting(false);
                  setNote('');
                  setNoteFor(NEXT_STEP);
                })
              }
            >
              Add the note
            </Button>
          </div>
        </Field>
      ) : null}
      {changing && (running || spent) ? (
        <ChangeRun
          tasks={followed.tasks ?? []}
          rounds={followed.rounds_allowed ?? null}
          taken={followed.minutes_taken ?? null}
          allowed={followed.minutes_allowed ?? null}
          spent={spent}
          canAdd={followed.can_add ?? []}
          pending={pending === 'amend'}
          busy={pending !== null}
          onChange={(body, then) =>
            send('amend', `runs/${id}/amendments`, body, () => {
              setChanging(false);
              then();
            })
          }
        />
      ) : null}
      {provided.length ? (
        <p className="text-[13px]" id="run-provided">
          <span className="font-medium">Added to this run&rsquo;s sandbox:</span>{' '}
          {provided.map((entry, index) => (
            <span key={entry.key} title={entry.adds}>
              {index ? ', ' : ''}
              {entry.title}
              {entry.service ? ' (beside every later step)' : ''}
              {entry.at ? `, before ${entry.at.replace(/^provide-\d+$/, 'the step that needed it')}` : ''}
            </span>
          ))}
          . The sandbox image is as it was.
        </p>
      ) : null}
      {made.length ? (
        <ul className="grid gap-1 text-[13px]" id="run-amendments">
          {made.map((entry) => (
            <Amendment
              key={entry.id}
              entry={entry}
              running={running}
              pending={pending}
              onTakeBack={() => send(entry.id, `runs/${id}/amendments/${entry.id}/take-back`)}
              onOffer={() =>
                send(`offer-${entry.id}`, `runs/${id}/amendments/${entry.id}/to-flow`, undefined, (answer) =>
                  setOffered(answer as { flow: string; version: number; problems?: unknown[] }),
                )
              }
            />
          ))}
        </ul>
      ) : null}
      {waiting.length ? (
        <ul className="grid gap-1 text-[13px]">
          {waiting.map((entry) => (
            <li key={entry.id} className="flex flex-wrap items-baseline gap-x-2">
              <Badge tone="info" size="sm">
                Note for {entry.for_step ? `the step ${entry.for_step}` : 'the next step'}
              </Badge>
              <span>{entry.text}</span>
              <span className="text-muted-foreground">
                by the {entry.by} <When value={entry.at} />
                {entry.why ? ` · ${entry.why}` : ''}
              </span>
              <Button
                size="sm"
                variant="ghost"
                loading={pending === entry.id}
                disabled={pending !== null}
                onClick={() => send(entry.id, `runs/${id}/notes/${entry.id}/take-back`)}
              >
                Take back
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {actions.length ? (
        <ul className="grid gap-1 text-[13px]">
          {actions.map((action) => {
            const shown = ACTION_SAYS[action.outcome] ?? { label: action.outcome, tone: 'neutral' as Tone };
            return (
              <li key={action.id} className="flex flex-wrap items-baseline gap-x-2">
                <Badge tone={shown.tone} size="sm">
                  {shown.label}
                </Badge>
                <span>{action.what ?? action.tool}</span>
                <span className="text-muted-foreground">
                  <When value={action.at} />
                  {action.reason ? ` · ${action.reason}` : ''}
                </span>
                {action.outcome === 'pending' ? (
                  <Button size="sm" variant="ghost" render={<RouterLink href={`${BASE}/inbox`} />}>
                    Accept or dismiss it in the inbox
                  </Button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {said.filter((entry) => entry.position === null).length ? (
        <ul className="grid gap-1 text-[13px]">
          {said
            .filter((entry) => entry.position === null)
            .map((entry) => (
              <SaidOfRun key={entry.id} entry={entry} />
            ))}
        </ul>
      ) : null}
    </section>
  );
}

/** How long the run stood without anything working on it: what its sandboxes did not take of the time from
 * its start to its end. Said when it is a quarter of an hour or more, because a run that took a day may have
 * worked an hour of it. */
function waited(run: Run): string {
  if (!run.started_at) return '';
  const until = run.finished_at ? Date.parse(run.finished_at) : Date.now();
  const whole = Math.round((until - Date.parse(run.started_at)) / 60000);
  const stood = whole - (run.usage?.minutes ?? 0);
  if (!Number.isFinite(stood) || stood < 15) return '';
  return ` From its start to ${run.finished_at ? 'its end' : 'now'}: ${minutes(whole)}, of which ${minutes(stood)} nothing worked on it: it waited for a decision, an account or its turn.`;
}

const CHANGES: { value: string; label: string }[] = [
  { value: 'minutes', label: 'How long a task may work' },
  { value: 'instruction', label: 'The instruction of a task' },
  { value: 'model', label: 'The model and effort of a task' },
  { value: 'rounds', label: 'How many rounds the run has' },
  { value: 'grant', label: 'Rounds beyond the ceiling of five' },
  { value: 'time', label: 'How long the run may take in all' },
  { value: 'skip', label: 'Pass a task' },
  { value: 'provide', label: 'Add something to the sandbox' },
  { value: 'before', label: 'Put a task before another' },
  { value: 'back', label: 'Send the run back to a task' },
];
const EFFORTS = ['default', 'low', 'medium', 'high', 'xhigh', 'max'];

/** One change for this run alone: it holds from the run's next step on, is checked like a
 * flow that is saved, and can be taken back. */
function ChangeRun({
  tasks,
  rounds,
  taken,
  allowed,
  spent,
  canAdd,
  pending,
  busy,
  onChange,
}: {
  tasks: RunTask[];
  rounds: number | null;
  taken: number | null;
  allowed: number | null;
  /** The run ended over its time: more of it is the one thing that can be changed. */
  spent: boolean;
  canAdd: { key: string; title: string; adds: string }[];
  pending: boolean;
  busy: boolean;
  onChange: (body: Record<string, unknown>, then: () => void) => void;
}) {
  const [change, setChange] = useState(spent ? 'time' : 'minutes');
  // What is about the run itself, not about one of its tasks.
  const ofRun = change === 'rounds' || change === 'time' || change === 'grant';
  const [step, setStep] = useState('');
  const [text, setText] = useState('');
  const [number, setNumber] = useState('');
  const [provider, setProvider] = useState('claude');
  const [model, setModel] = useState('');
  const [effort, setEffort] = useState('default');
  const [task, setTask] = useState('');
  const [called, setCalled] = useState('');
  const [why, setWhy] = useState('');
  const [adding, setAdding] = useState<string[]>([]);
  const [commands, setCommands] = useState('');
  const [environment, setEnvironment] = useState('');
  const [title, setTitle] = useState('');
  const [keep, setKeep] = useState(false);
  const catalogue = useResource<FlowCatalogue>(apiUrl('flows/catalogue'));
  const free = tasks.filter((entry) => !entry.under_way);
  const offered =
    change === 'minutes'
      ? free.filter((entry) => entry.minutes !== null)
      : change === 'instruction'
        ? free.filter((entry) => 'instruction' in entry.settings)
        : change === 'model'
          ? free.filter((entry) => 'models' in entry.settings)
          : change === 'back'
            ? tasks.filter((entry) => entry.where !== 'platform')
            : ofRun
              ? []
              : free.filter((entry) => !entry.next);
  const chosen = offered.find((entry) => entry.id === step) ?? null;
  const count = Number(number);
  const whole = number.trim() !== '' && Number.isInteger(count) && count > 0;
  let value: Record<string, unknown> | null = null;
  if (change === 'rounds') value = whole ? { rounds: count } : null;
  else if (change === 'time') value = whole ? { minutes: count } : null;
  else if (change === 'grant') value = whole && count <= 3 ? { more: count } : null;
  else if (!chosen) value = null;
  else if (change === 'minutes') value = whole ? { minutes: count } : null;
  else if (change === 'instruction') value = text.trim() ? { instruction: text.trim() } : null;
  else if (change === 'model')
    value = model.trim()
      ? {
          models: {
            ...(chosen.settings.models ?? {}),
            [provider]: effort === 'default' ? { model: model.trim() } : { model: model.trim(), effort },
          },
        }
      : null;
  else if (change === 'before') value = task && /^[a-z][a-z0-9_-]{0,39}$/.test(called) ? { id: called, task } : null;
  else if (change === 'provide') {
    const lines = commands
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean);
    // A name of its own among the run's tasks.
    let number = 1;
    while (tasks.some((entry) => entry.id === `provide-${number}`)) number += 1;
    const given: Record<string, unknown> = {};
    if (adding.length) given.add = adding.join(', ');
    if (adding.length && keep) given.keep = true;
    if (lines.length) given.commands = lines;
    if (environment.trim()) given.environment = environment.trim();
    if (title.trim()) given.title = title.trim();
    value =
      adding.length || lines.length || environment.trim()
        ? { id: `provide-${number}`, task: 'workspace.provide', with: given }
        : null;
  } else value = {};
  const kind =
    change === 'minutes' || change === 'instruction' || change === 'model' ? 'set' : change === 'provide' ? 'before' : change;
  const putable = (catalogue.data?.tasks ?? []).filter(
    (entry) => entry.where !== 'control' && entry.where !== 'platform' && entry.where !== 'part' && !(catalogue.data?.hidden ?? []).includes(entry.key),
  );
  return (
    <div className="grid gap-2 rounded-md border border-border p-3" id="run-change">
      <p className="text-[12px] text-muted-foreground">
        It changes this run alone, from its next step on; a step that is under way ends as it began. The run&rsquo;s flow
        with the change is checked like a flow that is saved: what would let a change go unread by the other
        subscription, untested, unscanned or undecided is refused, with the rule it breaks. It can be taken back.
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <Field>
          <FieldLabel>What is changed</FieldLabel>
          <SimpleSelect
            aria-label="What is changed"
            items={spent ? CHANGES.filter((entry) => entry.value === 'time') : CHANGES}
            value={change}
            onValueChange={(next) => {
              setChange(next ?? 'minutes');
              setStep('');
              setNumber('');
            }}
          />
        </Field>
        {!ofRun ? (
          <Field>
            <FieldLabel>
              {change === 'before'
                ? 'Before which task'
                : change === 'provide'
                  ? 'Which task needs it first'
                  : change === 'back'
                    ? 'Back to which task'
                    : 'Which task'}
            </FieldLabel>
            <SimpleSelect
              aria-label="Which task"
              items={[{ value: '', label: 'Choose a task' }, ...offered.map((entry) => ({ value: entry.id, label: `${entry.id} (${entry.title})` }))]}
              value={step}
              onValueChange={(next) => setStep(next ?? '')}
            />
          </Field>
        ) : null}
        {change === 'minutes' || ofRun ? (
          <label className="grid gap-1 text-[13px]">
            {change === 'grant'
              ? `Rounds more, one to three${rounds ? ` (it has ${rounds})` : ''}`
              : change === 'rounds'
              ? `Rounds${rounds ? ` (it has ${rounds})` : ''}`
              : change === 'time'
                ? `Minutes in all${allowed ? ` (it may take ${allowed}${taken !== null ? ` and has taken ${taken}` : ''})` : ''}`
              : `Minutes${chosen?.minutes ? ` (${chosen.minutes[0]} to ${chosen.minutes[1]}; it has ${chosen.settings.minutes ?? ''})` : ''}`}
            <Input className="w-28" type="number" min={1} value={number} onChange={(event) => setNumber(event.target.value)} />
          </label>
        ) : null}
        {change === 'model' ? (
          <>
            <Field>
              <FieldLabel>Subscription</FieldLabel>
              <SimpleSelect
                aria-label="Subscription"
                items={(catalogue.data?.providers ?? ['claude', 'chatgpt']).map((name) => ({ value: name, label: name }))}
                value={provider}
                onValueChange={(next) => setProvider(next ?? 'claude')}
              />
            </Field>
            <label className="grid gap-1 text-[13px]">
              Model, as its provider writes it
              <Input className="w-56" value={model} maxLength={100} onChange={(event) => setModel(event.target.value)} />
            </label>
            <Field>
              <FieldLabel>Effort</FieldLabel>
              <SimpleSelect
                aria-label="Effort"
                items={EFFORTS.map((name) => ({ value: name, label: name === 'default' ? 'The client’s own' : name }))}
                value={effort}
                onValueChange={(next) => setEffort(next ?? 'default')}
              />
            </Field>
          </>
        ) : null}
        {change === 'before' ? (
          <>
            <Field>
              <FieldLabel>The task put there</FieldLabel>
              <SimpleSelect
                aria-label="The task put there"
                items={[{ value: '', label: 'Choose a task' }, ...putable.map((entry) => ({ value: entry.key, label: entry.title }))]}
                value={task}
                onValueChange={(next) => setTask(next ?? '')}
              />
            </Field>
            <label className="grid gap-1 text-[13px]">
              Its name in this run
              <Input className="w-40" value={called} maxLength={40} onChange={(event) => setCalled(event.target.value)} />
            </label>
          </>
        ) : null}
      </div>
      {change === 'instruction' ? (
        <Field>
          <FieldLabel required>The instruction, in place of the one the flow gives</FieldLabel>
          <Textarea value={text} onValueChange={setText} rows={4} maxRows={12} maxLength={8000} />
          {chosen?.settings.instruction ? (
            <p className="text-[12px] text-muted-foreground">The flow gives: {chosen.settings.instruction}</p>
          ) : null}
        </Field>
      ) : null}
      {change === 'provide' ? (
        <div className="grid gap-2" id="run-provide">
          <p className="text-[12px] text-muted-foreground">
            What a step found missing is added for this run alone, by a step of its own before the task that needs it;
            the sandbox image is not changed, and every later step of the run has it. What the platform knows by name
            it also adds by itself, when a step shows that it lacks it.
          </p>
          <div className="grid gap-1">
            {canAdd.map((entry) => (
              <label key={entry.key} className="flex items-baseline gap-2 text-[13px]">
                <input
                  type="checkbox"
                  checked={adding.includes(entry.key)}
                  onChange={(event) =>
                    setAdding(event.target.checked ? [...adding, entry.key] : adding.filter((key) => key !== entry.key))
                  }
                />
                <span>
                  <span className="font-medium">{entry.title}</span>
                  <span className="text-muted-foreground"> · {entry.adds}</span>
                </span>
              </label>
            ))}
          </div>
          {adding.length ? (
            <label className="flex items-baseline gap-2 text-[13px]" id="run-provide-keep">
              <input type="checkbox" checked={keep} onChange={(event) => setKeep(event.target.checked)} />
              <span>
                Also for this project&rsquo;s next runs
                <span className="text-muted-foreground"> · they are given it after their installation, before a step has to find it missing</span>
              </span>
            </label>
          ) : null}
          <Field>
            <FieldLabel>Anything else: commands, one a line</FieldLabel>
            <Textarea value={commands} onValueChange={setCommands} rows={2} maxRows={8} maxLength={4000} />
            <p className="text-[12px] text-muted-foreground">
              Run in the repository&rsquo;s folder, without a shell, with the network open to package registries. A
              program they put in the folder /workspace/.provided/bin is found by name in every later step.
            </p>
          </Field>
          <div className="flex flex-wrap items-end gap-3">
            <label className="grid gap-1 text-[13px]">
              Settings for every later step, as NAME=value
              <Input className="w-80" value={environment} maxLength={1200} onChange={(event) => setEnvironment(event.target.value)} />
            </label>
            <label className="grid gap-1 text-[13px]">
              What the commands add, in a few words
              <Input className="w-56" value={title} maxLength={80} onChange={(event) => setTitle(event.target.value)} />
            </label>
          </div>
        </div>
      ) : null}
      {change === 'skip' ? (
        <p className="text-[12px] text-muted-foreground">
          What led to the task leads where the task leads when all is well. The task stays on the canvas, marked.
        </p>
      ) : null}
      {change === 'grant' ? (
        <p className="text-[12px] text-muted-foreground">
          Only you grant these, for this run alone and three at most; the supervisor cannot. Every round is reviewed,
          tested and scanned like any other.
        </p>
      ) : null}
      {change === 'back' ? (
        <p className="text-[12px] text-muted-foreground">
          Once, when the step that is under way has ended, the run goes back to that task instead of going on. It is a
          round like any other, and the run&rsquo;s rounds still hold.
        </p>
      ) : null}
      <Field>
        <FieldLabel required>Why</FieldLabel>
        <Textarea value={why} onValueChange={setWhy} rows={2} maxRows={5} maxLength={600} />
      </Field>
      <div>
        <Button
          size="sm"
          loading={pending}
          disabled={busy || value === null || why.trim().length < 8}
          onClick={() =>
            onChange({ kind, step: ofRun ? null : step, value: value ?? {}, why: why.trim() }, () => {
              setWhy('');
              setText('');
              setNumber('');
              setStep('');
              setAdding([]);
              setKeep(false);
              setCommands('');
              setEnvironment('');
              setTitle('');
            })
          }
        >
          Change the run
        </Button>
      </div>
    </div>
  );
}

/** One change that was made for this run, with who made it and why, and how it stands. */
function Amendment({
  entry,
  running,
  pending,
  onTakeBack,
  onOffer,
}: {
  entry: RunAmendment;
  running: boolean;
  pending: string | null;
  onTakeBack: () => void;
  onOffer: () => void;
}) {
  const gone = entry.taken_back_at !== null;
  const went = entry.kind === 'back' && entry.used_at !== null;
  return (
    <li className="flex flex-wrap items-baseline gap-x-2">
      <Badge tone={gone ? 'neutral' : 'warning'} size="sm">
        {gone ? 'Taken back' : went ? 'The run went back' : 'Changed for this run'}
      </Badge>
      <span className={gone ? 'text-muted-foreground line-through' : ''}>{entry.text}</span>
      <span className="text-muted-foreground">
        by the {entry.by} <When value={entry.at} />
        {entry.why ? ` · ${entry.why}` : ''}
        {entry.used_position !== null && entry.kind !== 'back' ? ` · step ${entry.used_position} began with it` : ''}
      </span>
      {!gone && running && !went ? (
        <Button size="sm" variant="ghost" loading={pending === entry.id} disabled={pending !== null} onClick={onTakeBack}>
          Take back
        </Button>
      ) : null}
      {!gone && entry.kind !== 'back' ? (
        <Button
          size="sm"
          variant="ghost"
          loading={pending === `offer-${entry.id}`}
          disabled={pending !== null}
          onClick={onOffer}
        >
          Offer it to the flow
        </Button>
      ) : null}
    </li>
  );
}

function SaidOfRun({ entry }: { entry: RunFollowed['said'][number] }) {
  return (
    <li className="grid gap-0.5">
      <span className="flex flex-wrap items-baseline gap-x-2">
        <Badge tone={entry.kind === 'run_moment' ? 'info' : 'destructive'} size="sm">
          {entry.kind === 'run_moment' ? (MOMENT_SAYS[entry.moment ?? ''] ?? 'A moment') : 'Trouble'}
        </Badge>
        <span>{entry.summary}</span>
        <span className="text-muted-foreground">
          <When value={entry.at} />
        </span>
      </span>
      {entry.diagnosis ? (
        <span className="text-muted-foreground">
          The supervisor{entry.confidence ? ` (confidence: ${entry.confidence})` : ''}: {entry.diagnosis}
        </span>
      ) : entry.state === 'open' || entry.state === 'looking' ? (
        <span className="text-muted-foreground">Not looked at yet.</span>
      ) : null}
    </li>
  );
}

/** Beside a step: the stage it belongs to, the notes it was told, and what was said about it. */
function BesideStep({ step, followed }: { step: RunStep; followed: RunFollowed }) {
  const told = followed.notes.filter((entry) => entry.told_to === step.position);
  const said = followed.said.filter((entry) => entry.position === step.position);
  if (told.length === 0 && said.length === 0) return null;
  return (
    <ul className="ms-4 grid gap-1 border-s-2 border-border ps-3 text-[13px]">
      {told.map((entry) => (
        <li key={entry.id} className="flex flex-wrap items-baseline gap-x-2">
          <Badge tone="info" size="sm">
            Note it was told
          </Badge>
          <span>{entry.text}</span>
          <span className="text-muted-foreground">
            by the {entry.by} <When value={entry.at} />
          </span>
        </li>
      ))}
      {said.map((entry) => (
        <SaidOfRun key={entry.id} entry={entry} />
      ))}
    </ul>
  );
}

function RunDetail({ id }: { id: string }) {
  const [busy, setBusy] = useState(true);
  const resource = useResource<Run>(apiUrl(`runs/${id}`), busy ? 4_000 : 20_000);
  const run = resource.data;
  const running = active(run);
  useEffect(() => setBusy(running), [running]);
  const [decision, setDecision] = useState<'publish' | 'discard' | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const stop = () => {
    postJson<Run>(`runs/${id}/cancel`)
      .then(resource.reload)
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        setProblem(error instanceof Error ? error.message : 'The request failed.');
      });
  };
  const pull = run?.data.pull_request;
  const outsideRed = ['failed', 'pending'].includes(pull?.merged_outside?.checks ?? '');
  return (
    <Page
      title={run ? run.title : 'Run'}
      description={
        run
          ? [KINDS[run.kind] ?? run.kind, run.project_name, run.data.repository].filter(Boolean).join(' · ')
          : undefined
      }
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ghost" size="sm" icon={ArrowLeft} render={<RouterLink href={`${BASE}/runs`} />}>
            All runs
          </Button>
          <RefreshButton resource={resource} />
          {running && !run?.cancel_requested ? (
            <Button variant="secondary" size="sm" icon={CircleSlash} onClick={stop}>
              Stop
            </Button>
          ) : null}
          {run && ENDED.includes(run.state) ? (
            <Button variant="ghost" size="sm" icon={Trash2} onClick={() => setRemoving(true)}>
              Delete the run
            </Button>
          ) : null}
          {run && removing ? (
            <Confirm
              title={`Delete the run ${run.title}?`}
              about={`It is deleted with its steps and their logs. ${ABOUT_DELETING}`}
              action="Delete the run"
              destructive
              run={() => postJson(`runs/${id}/remove`)}
              onClose={() => setRemoving(false)}
              onDone={() => navigate(`${BASE}/runs`)}
            />
          ) : null}
          {run?.state === 'waiting' ? (
            <>
              <Button variant="secondary" size="sm" icon={Trash2} onClick={() => setDecision('discard')}>
                {run.outcome === 'checks_unreadable' ? 'Stop here' : run.outcome === 'checks_passed' ? 'Leave it open' : 'Discard'}
              </Button>
              <Button size="sm" icon={GitBranch} onClick={() => setDecision('publish')}>
                {decisionWords(run).publish}
              </Button>
            </>
          ) : null}
        </div>
      }
    >
      <div className="grid gap-4">
        <LoadError resource={resource} />
        {problem ? (
          <Alert tone="destructive" title="Could not stop the run" description={problem} onDismiss={() => setProblem(null)} />
        ) : null}
        {run ? (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <RunState run={run} />
              {run.cancel_requested && running ? (
                <Badge tone="warning" size="sm">
                  Stopping
                </Badge>
              ) : null}
              <span className="text-[13px] text-muted-foreground">{run.detail}</span>
            </div>
            {pull ? (
              <Alert
                tone={outsideRed ? 'warning' : 'success'}
                title={
                  pull.merged_outside
                    ? `Pull request #${pull.number} was merged on GitHub${pull.merged_outside.by ? ` by ${pull.merged_outside.by}` : ''}, not by the platform`
                    : `Pull request #${pull.number} is ${pull.merged ? 'merged' : 'open'}`
                }
                description={
                  <>
                    {pull.merged_outside ? (
                      <span className="block">
                        {pull.merged_outside.checks === 'failed'
                          ? `Checks of GitHub’s were red on what was merged: ${pull.merged_outside.red.join(', ')}.`
                          : pull.merged_outside.checks === 'pending'
                            ? `GitHub’s checks had not finished: ${pull.merged_outside.red.join(', ')}.`
                            : pull.merged_outside.checks === 'passed'
                              ? 'All of GitHub’s checks had passed it.'
                              : pull.merged_outside.checks === 'none'
                                ? 'GitHub ran no checks on it.'
                                : 'How its checks stood could not be read.'}
                      </span>
                    ) : null}
                    <Link href={pull.url} target="_blank" rel="noreferrer">
                      {pull.url}
                    </Link>
                  </>
                }
              />
            ) : null}
            {run.data.issue?.url ? (
              <p className="text-[13px]">
                Issue{' '}
                <Link href={run.data.issue.url} target="_blank" rel="noreferrer">
                  #{run.data.issue.number} {run.data.issue.title}
                </Link>
                {run.data.branch ? (
                  <>
                    {' '}
                    · branch <span className="font-mono text-[12px]">{run.data.branch}</span>
                  </>
                ) : null}
              </p>
            ) : null}
            {run.data.flow ? (
              <p className="text-[13px] text-muted-foreground">
                Follows <Link href={`${BASE}/flow?key=${run.data.flow.key}`}>{run.data.flow.key}</Link>,{' '}
                {versionName(run.data.flow.version).toLowerCase()}
                {run.usage?.sandboxes
                  ? `. Used so far: ${tokens(run.usage.tokens)} tokens, ${minutes(run.usage.minutes)} in ${run.usage.sandboxes} ${run.usage.sandboxes === 1 ? 'sandbox' : 'sandboxes'}`
                  : ''}
                {run.usage?.asked
                  ? (run.usage.sandboxes ? ', ' : '. Used so far: ') +
                    run.usage.asked +
                    (run.usage.asked === 1 ? ' question' : ' questions') +
                    ' to a model over an API' +
                    (run.usage.cost ? ' for ' + dollars(run.usage.cost) : '')
                  : ''}
                .{waited(run)}
              </p>
            ) : null}
            {run.data.evaluation ? (
              <Alert
                tone="info"
                title="A run of the evaluation lab"
                description={
                  <>
                    It goes through the work of{' '}
                    <Link href={`${BASE}/run?id=${run.data.evaluation.of_run}`}>a run that happened</Link> again on
                    another version of its flow. Nothing leaves it: no pull request, nothing in the backlog.{' '}
                    {run.data.flow ? (
                      <Link href={`${BASE}/flow?key=${run.data.flow.key}&tab=lab`}>Open the evaluation</Link>
                    ) : null}
                  </>
                }
              />
            ) : null}
            {run.data.toolchain?.note ? <Alert tone="warning" title={run.data.toolchain.note} /> : null}
            {run.data.scope?.text ? (
              <p className="text-[13px]">
                <span className="text-muted-foreground">Asked to look at:</span> {run.data.scope.text}
              </p>
            ) : null}
            {run.line ? <LinePlace id={id} line={run.line} running={running} reload={resource.reload} /> : null}
            {run.state === 'failed' && run.followed?.take_up ? <TakeUp id={id} stands={run.followed.take_up} canAdd={(run.followed.can_add ?? []).filter((entry) => !(run.followed?.provided ?? []).some((had) => had.key === entry.key))} reload={resource.reload} /> : null}
            {run.followed ? <Followed id={id} followed={run.followed} running={running} spent={run.state === 'failed' && run.outcome === 'over_budget'} reload={resource.reload} /> : null}
            {run.data.flow ? <RunGraph run={run} /> : null}
            {run.data.result ? <Produced run={run} result={run.data.result} /> : null}
            {run.data.change ? <Change change={run.data.change} /> : null}
            <div className="grid gap-2">
              {(run.steps ?? []).map((step) => (
                <div key={step.id} className="grid gap-1">
                  {run.followed?.stages[String(step.position)] &&
                  run.followed.stages[String(step.position)] !== run.followed.stages[String(step.position - 1)] ? (
                    <p className="mt-1 text-[12px] font-medium uppercase tracking-wide text-muted-foreground">
                      Stage {run.followed.stages[String(step.position)]}: {STAGE_SAYS[run.followed.stages[String(step.position)] ?? ''] ?? ''}
                    </p>
                  ) : null}
                  <Step step={step} producer={!run.data.issue && run.kind !== 'account_check'} />
                  {run.followed ? <BesideStep step={step} followed={run.followed} /> : null}
                </div>
              ))}
            </div>
            <DecideDialog
              run={run}
              decision={decision}
              onOpenChange={(open) => (open ? null : setDecision(null))}
              onDone={resource.reload}
            />
          </>
        ) : null}
      </div>
    </Page>
  );
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function RunPage() {
  const id = useLocation().query.get('id') ?? '';
  if (!UUID.test(id)) {
    return (
      <Page title="Run">
        <EmptyState
          icon={Bot}
          title="No run is named in the address"
          description="Open a run from the list of runs."
          primaryAction={<Button render={<RouterLink href={`${BASE}/runs`} />}>All runs</Button>}
        />
      </Page>
    );
  }
  return <RunDetail key={id} id={id} />;
}
