import { Alert, Badge, Button, Card, CardBody, CardHeader, CardTitle, Input, Link, SimpleSelect, Skeleton, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError, TableFrame, When, mono } from '../parts';
import { BASE, reviewUrl } from '../router';
import { type Model, some, subscriptionsFirst, via, whole } from './ChoiceRun';

const said = (error: unknown) => (error instanceof Error ? error.message : 'The change could not be made.');
const key = (model: Model | null | undefined) => (model ? JSON.stringify([model.provider, model.model]) : '');
const shown = (model: Model) => `${model.model} (${via(model.provider)})`;

interface FixModelsShown {
  decision: Model | null;
  third: Model | null;
  sure: number;
  why: { decision?: string; third?: string };
  decision_models: Model[];
  models: Model[];
}

/**
 * Which decision model weighs a fix its reader passed, and which model reads one that
 * stays in doubt. Under Reviews, Settings, with a Save of its own.
 */
export function FixModels({ project }: { project: string }) {
  const base = 'projects/' + encodeURIComponent(project) + '/review-settings/fixes';
  const resource = useResource<FixModelsShown>(apiUrl(base), 120_000, { keepPreviousData: true });
  const data = resource.data;
  const [decision, setDecision] = useState('');
  const [third, setThird] = useState('');
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!data) return;
    setDecision(key(data.decision));
    setThird(key(data.third));
  }, [data]);
  if (!data) return resource.error ? <LoadError resource={resource} /> : <Skeleton className="h-24 w-full" />;
  const pick = (value: string) => (value ? (JSON.parse(value) as [string, string]) : [null, null]);
  const changed = decision !== key(data.decision) || third !== key(data.third);
  const save = () => {
    const [decisionProvider, decisionModel] = pick(decision);
    const [thirdProvider, thirdModel] = pick(third);
    setPending(true);
    setProblem(null);
    setSaved(false);
    postJson(base, {
      decision_provider: decisionProvider,
      decision_model: decisionModel,
      third_provider: thirdProvider,
      third_model: thirdModel,
    })
      .then(() => {
        setSaved(true);
        resource.reload();
      })
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setPending(false));
  };
  const decisions = data.decision_models.map((entry) => ({ value: key(entry), label: shown(entry) }));
  const thirds = subscriptionsFirst(data.models)
    .map((entry) => ({ value: key(entry), label: shown(entry) }))
    .filter((entry) => entry.value !== decision);
  // A model that is named and can no longer be asked stays in the list, so that it is seen.
  for (const [named, list] of [
    [data.decision, decisions],
    [data.third, thirds],
  ] as const) {
    if (named && !list.some((entry) => entry.value === key(named))) list.push({ value: key(named), label: shown(named) });
  }
  return (
    <Card id="fix-models" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Fixes of bugs</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-4">
        <p className="text-sm text-muted-foreground">
          In the flow “Fix a bug, weighed”, an agent of the other subscription reads the fix and answers four
          questions, each with a passage that is checked to be in the change. What it passes can be weighed by a
          decision model, which says how sure it is that the change fixes the bug and breaks nothing. Where it is
          less sure than the number below asks, or the reader passed with a reservation, a third model reads the
          change; what it leaves in doubt waits for you with the reasons. Neither approves anything: every change
          still waits for your decision before it is published. Without a decision model the reader’s pass stands;
          without a third model a doubt goes to you as it is.
        </p>
        {problem ? <Alert tone="destructive" title={problem} /> : null}
        {saved ? <Alert tone="success" title="Saved." /> : null}
        {data.why.decision ? <Alert tone="warning" title="The decision model is not asked now." description={data.why.decision} /> : null}
        {data.why.third ? <Alert tone="warning" title="The third model is not asked now." description={data.why.third} /> : null}
        <div className="grid gap-4 md:grid-cols-2">
          <label className="grid gap-1 text-sm">
            The decision model that weighs a fix
            <SimpleSelect
              aria-label="Decision model that weighs a fix"
              value={decision || 'none'}
              items={[
                {
                  value: 'none',
                  label: decisions.length ? 'None: the reader’s pass stands' : 'None: no account offers a decision model',
                },
                ...decisions,
              ]}
              onValueChange={(value) => setDecision(value === 'none' ? '' : String(value ?? ''))}
            />
          </label>
          <label className="grid gap-1 text-sm">
            The third model, for a fix that stays in doubt
            <SimpleSelect
              aria-label="Third model that reads a fix in doubt"
              value={third || 'none'}
              items={[{ value: 'none', label: 'None: a doubt goes to you as it is' }, ...thirds]}
              onValueChange={(value) => setThird(value === 'none' ? '' : String(value ?? ''))}
            />
          </label>
        </div>
        <p className="text-[13px] text-muted-foreground">
          The decision model has to be {whole(data.sure)}% sure for a fix to go on without a third reading: that is
          the number “How sure the decision model must be of a fix” under Numbers, below. A third model of the
          family that made a change is not asked about it: choose one of another maker than your subscriptions
          where you can. A model that writes code only is never offered here.
        </p>
        <div>
          <Button variant="primary" loading={pending} disabled={!changed} onClick={save}>
            Save the models for fixes
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

interface Counted {
  runs: number;
  read: number;
  /** Absent in a measurement counted before this was. */
  a_fix?: number;
  passed: number;
  weighed: number;
  sure: number;
  on: number;
  third_asked: number;
  asked_twice: number;
  unsupported: number;
  numbers: number[];
}
interface Case {
  run: string;
  kind: 'own' | 'other';
  bug: number | null;
  fix_of: number | null;
  pull: number | null;
  state: string;
  detail: string | null;
  reader: 'pass' | 'changes' | 'stopped' | 'failed' | null;
  answers: Record<string, string>;
  unsupported: string[];
  asked: number;
  number: number | null;
  weighed: string | null;
  third: string | null;
}
interface Reading {
  models: { decision: Model | null; third: Model | null; sure: number; why: Record<string, string> };
  fixes: { closed: number; found: number; with_commit: number; not_taken: number };
  can_measure: boolean;
  most: number;
  measurement: {
    started_at: string;
    under_way: number;
    cases: Case[];
    counted: { own: Counted; other: Counted };
  } | null;
}

const READER: Record<string, string> = {
  pass: 'passed it',
  changes: 'asked for changes',
  stopped: 'stopped it',
  failed: 'gave no answer',
};
const WEIGHED: Record<string, string> = { sound: 'sure enough', in_doubt: 'in doubt', unweighed: 'not weighed' };
const THIRD: Record<string, string> = { passed: 'passed it', changes_requested: 'asked for changes', in_doubt: 'left it in doubt' };
const percent = (value: number | null) => (value === null ? '' : `${Math.round(value * 100)}%`);

/**
 * How a fix is read in this project, and how that reading did on fixes of the past: each
 * closed bug's own fix read against its report, and another closed bug's fix read against
 * the same report.
 */
export function BugReading({ project }: { project: string }) {
  const base = 'projects/' + encodeURIComponent(project) + '/bugs/reading';
  const [asking, setAsking] = useState(false);
  const [bugs, setBugs] = useState('4');
  const peek = useResource<Reading>(apiUrl(base), 60_000, { keepPreviousData: true });
  const busy = Boolean(peek.data?.measurement?.under_way);
  const live = useResource<Reading>(apiUrl(base), busy ? 8000 : 600_000, { keepPreviousData: true });
  const data = (busy ? live.data : null) ?? peek.data;
  const most = data?.most ?? 0;
  useEffect(() => {
    // No more than there are fixes to try it on.
    if (most > 0) setBugs((before) => (Number(before) > most ? String(most) : before));
  }, [most]);
  if (!data) return peek.error ? <LoadError resource={peek} /> : <Skeleton className="h-24 w-full" />;
  const { models, fixes, measurement } = data;
  const wanted = Number(bugs);
  const valid = Number.isInteger(wanted) && wanted >= 1 && wanted <= Math.max(1, data.most);
  const settings = reviewUrl(project, 'settings') + '#fix-models';
  const row = (label: string, counted: Counted, own: boolean) => (
    <TableRow>
      <TableCell>{label}</TableCell>
      <TableCell className={mono + ' text-right'}>
        {whole(counted.a_fix ?? 0)} of {whole(counted.read)}
      </TableCell>
      <TableCell className={mono + ' text-right'}>
        {whole(counted.passed)} of {whole(counted.read)}
      </TableCell>
      <TableCell className={mono + ' text-right'}>
        {counted.weighed ? `${whole(counted.sure)} of ${whole(counted.weighed)}` : ''}
      </TableCell>
      <TableCell className={mono + ' text-right'}>{whole(counted.on)}</TableCell>
      <TableCell className="text-[13px] text-muted-foreground">
        {own
          ? 'A fix that was merged: calling it the fix is right.'
          : 'Not the fix of this bug: calling it the fix is wrong.'}
      </TableCell>
    </TableRow>
  );
  return (
    <Card id="bug-reading" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>How a fix is read</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3 text-sm">
        <p className="text-[13px] text-muted-foreground">
          In “Fix a bug, weighed” an agent of the other subscription reads the fix and answers four questions, each
          with a passage that is checked to be in the change.{' '}
          {models.decision ? (
            <>
              What it passes is weighed by <span className="text-foreground">{shown(models.decision)}</span>, which
              has to be {whole(models.sure)}% sure.{' '}
            </>
          ) : (
            'No decision model is named: what the reader passes stands. '
          )}
          {models.third ? (
            <>
              What stays in doubt is read by <span className="text-foreground">{shown(models.third)}</span>.{' '}
            </>
          ) : (
            'No third model is named: a doubt goes to you as it is. '
          )}
          <Link href={settings}>Choose the models under Reviews, Settings.</Link>
        </p>
        <p>
          {fixes.with_commit
            ? `The reading can be tried on ${some(fixes.with_commit, 'closed bug', 'closed bugs')} whose fix is a commit that is known.`
            : fixes.found
              ? 'The commits of the fixes are being read from GitHub: the reading can be tried once two are known.'
              : 'No fix of a closed bug is known yet.'}
          {fixes.not_taken
            ? ` ${some(fixes.not_taken, 'closed bug has a pull request that named it', 'closed bugs have a pull request that named them')} and was closed without a merge.`
            : ''}
        </p>
        {measurement?.under_way ? (
          <Alert
            tone="info"
            title={`${some(measurement.under_way, 'run is', 'runs are')} reading past fixes.`}
            description="Each waits for a subscription like any run. What has ended is counted below."
          />
        ) : null}
        {measurement ? (
          <div className="grid gap-2">
            <p>
              Tried <When value={measurement.started_at} /> on{' '}
              {some(measurement.counted.own.runs, 'closed bug', 'closed bugs')}.
            </p>
            <TableFrame>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>What was read against the bug’s report</TableHead>
                    <TableHead className="text-right">The reader said it is the fix</TableHead>
                    <TableHead className="text-right">The reader passed</TableHead>
                    <TableHead className="text-right">The decision model was sure</TableHead>
                    <TableHead className="text-right">Went on without a doubt</TableHead>
                    <TableHead />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {row('The bug’s own fix', measurement.counted.own, true)}
                  {row('The fix of another closed bug', measurement.counted.other, false)}
                </TableBody>
              </Table>
            </TableFrame>
            <p className="text-[12px] text-muted-foreground">
              {measurement.counted.own.asked_twice + measurement.counted.other.asked_twice
                ? `${some(measurement.counted.own.asked_twice + measurement.counted.other.asked_twice, 'reading was', 'readings were')} asked a second time because a passage was not in the change; ${whole(measurement.counted.own.unsupported + measurement.counted.other.unsupported)} still rested on one that is not. `
                : 'Every passage the readers gave is in the change it was said to be from. '}
              “Said it is the fix”: the reader answered that the change removes the cause and that the test is the
              bug’s, whatever else it asked for. The decision model is asked about every fix that was read, also one
              its reader turned down. The other bug’s fix is good code that fixes something else: turning it down is
              easy. It says that not everything is passed, not how a near miss would fare.
            </p>
            <details className="text-[13px]">
              <summary>Run by run</summary>
              <ul className="mt-2 grid gap-1.5">
                {measurement.cases.map((entry) => (
                  <li key={entry.run}>
                    <Link href={`${BASE}/run?id=${entry.run}`}>
                      #{entry.bug} against {entry.kind === 'own' ? 'its own fix' : `the fix of #${entry.fix_of}`}
                    </Link>
                    <span className="text-muted-foreground">
                      {' · '}
                      {entry.reader
                        ? `the reader ${READER[entry.reader] ?? entry.reader}`
                        : entry.state === 'failed' || entry.state === 'cancelled'
                          ? `ended without a reading${entry.detail ? ': ' + entry.detail : ''}`
                          : 'not read yet'}
                      {entry.weighed
                        ? ` · the decision model: ${WEIGHED[entry.weighed] ?? entry.weighed}${entry.number !== null ? ' (' + percent(entry.number) + ')' : ''}`
                        : ''}
                      {entry.third ? ` · the third reader ${THIRD[entry.third] ?? entry.third}` : ''}
                      {entry.unsupported.length ? ` · passage not in the change: ${entry.unsupported.join(', ')}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          </div>
        ) : (
          <p className="text-muted-foreground">The reading was not tried on this project’s past fixes yet.</p>
        )}
        <div className="flex flex-wrap items-end gap-3">
          <label className="grid gap-1 text-[13px]">
            On how many closed bugs
            <Input
              className="w-28"
              type="number"
              min={1}
              max={Math.max(1, data.most)}
              value={bugs}
              aria-invalid={!valid}
              onChange={(event) => setBugs(event.target.value)}
            />
          </label>
          <Button variant="secondary" disabled={busy || !data.can_measure || !valid} onClick={() => setAsking(true)}>
            Try the reading on past fixes
          </Button>
        </div>
        {asking ? (
          <Confirm
            title="Try the reading on past fixes?"
            about={`${some(wanted * 2, 'run starts', 'runs start')}: for each of the ${some(wanted, 'closed bug', 'closed bugs')} closed last, its own fix and the fix of another bug are read against its report. Each run is one agent’s step on a subscription, with its installation before it${models.decision ? ', one question to the decision model where the reader passes' : ''}${models.third ? ', and one to the third model where that stays in doubt' : ''}. Nothing is changed in the repository and nothing is published.`}
            action="Start the runs"
            run={() => postJson(base + '/measure', { bugs: wanted })}
            onClose={() => setAsking(false)}
            onDone={() => {
              peek.reload();
              live.reload();
            }}
          />
        ) : null}
      </CardBody>
    </Card>
  );
}

const ASKED: Record<string, string> = {
  cause: 'Does it remove the cause, or hide the symptom?',
  test: 'Is the test the bug’s?',
  scope: 'Does it change more than the fix needs?',
  breaks: 'What could it break?',
};
const ANSWERED: Record<string, { label: string; good: boolean }> = {
  removes_the_cause: { label: 'It removes the cause', good: true },
  hides_the_symptom: { label: 'It hides the symptom', good: false },
  neither: { label: 'Neither', good: false },
  is_the_bugs: { label: 'It is the bug’s', good: true },
  is_not_the_bugs: { label: 'It is not the bug’s', good: false },
  no_test: { label: 'The change has no test', good: true },
  what_the_fix_needs: { label: 'What the fix needs', good: true },
  more_than_the_fix_needs: { label: 'More than the fix needs', good: false },
  nothing_seen: { label: 'Nothing was seen', good: true },
  could_break_something: { label: 'It could break something', good: false },
};

export interface FixRead {
  answers?: Record<string, { answer: string; file: string; passage: string; why: string; found: boolean | null }>;
}

/** The reader's four answers, each with its passage and whether that is in the change. */
export function FixAnswers({ read }: { read: FixRead }) {
  const answers = read.answers ?? {};
  const names = Object.keys(ASKED).filter((name) => answers[name]);
  if (!names.length) return null;
  return (
    <div className="grid gap-1.5">
      <div className="text-[12px] font-medium text-muted-foreground">What the reader answered</div>
      <ul className="grid gap-2 text-[13px]">
        {names.map((name) => {
          const entry = answers[name]!;
          const known = ANSWERED[entry.answer];
          return (
            <li key={name} className="grid gap-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-muted-foreground">{ASKED[name]}</span>
                <Badge tone={!known ? 'neutral' : known.good ? 'success' : 'warning'} size="sm">
                  {known?.label ?? (entry.answer || 'No answer')}
                </Badge>
                {entry.found === false ? (
                  <Badge tone="destructive" size="sm">
                    Its passage is not in the change
                  </Badge>
                ) : entry.found === true ? (
                  <span className="text-[12px] text-muted-foreground">its passage is in the change</span>
                ) : null}
              </div>
              {entry.why ? <div>{entry.why}</div> : null}
              {entry.passage ? (
                <pre className="max-h-32 overflow-auto rounded-md border border-border bg-muted/40 px-2 py-1 text-[12px] whitespace-pre-wrap break-words">
                  {entry.file ? entry.file + ': ' : ''}
                  {entry.passage}
                </pre>
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export interface FixPlanned {
  cause?: string;
  changes?: { file: string; change: string }[];
  test?: string;
  risk?: string;
  times?: number;
}

/** The plan of a fix: the cause, what will change, how the test will tell, and the risk. */
export function FixPlan({ plan }: { plan: FixPlanned }) {
  if (!plan.cause) return null;
  return (
    <div className="grid gap-1.5 text-[13px]">
      <div className="text-[12px] font-medium text-muted-foreground">
        The plan of the fix{plan.times && plan.times > 1 ? `, made a ${plan.times === 2 ? 'second' : 'further'} time` : ''}
      </div>
      <div>
        <span className="text-muted-foreground">Cause: </span>
        {plan.cause}
      </div>
      {plan.changes?.length ? (
        <ul className="grid gap-0.5">
          {plan.changes.map((change) => (
            <li key={change.file + change.change}>
              <span className="font-mono text-[12px] text-foreground">{change.file}</span>
              <span className="text-muted-foreground"> · {change.change}</span>
            </li>
          ))}
        </ul>
      ) : null}
      {plan.test ? (
        <div>
          <span className="text-muted-foreground">How the test will tell: </span>
          {plan.test}
        </div>
      ) : null}
      {plan.risk ? (
        <div>
          <span className="text-muted-foreground">Risk: </span>
          {plan.risk}
        </div>
      ) : null}
    </div>
  );
}

export interface FixWeighing {
  number?: number | null;
  sure?: number;
  fixes?: number | null;
  breaks?: number | null;
  verdict?: string;
  in_doubt?: boolean;
  why?: string[];
  unweighed?: string;
}

/** What the decision model's number came to, and why the fix is in doubt where it is. */
export function FixWeighed({ weighed }: { weighed: FixWeighing }) {
  if (weighed.number === undefined && !weighed.why?.length) return null;
  return (
    <div className="grid gap-1 text-[13px]">
      {typeof weighed.number === 'number' ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-muted-foreground">Fixes the bug and breaks nothing:</span>
          <Badge tone={weighed.in_doubt ? 'warning' : 'success'} size="sm">
            {percent(weighed.number)} sure
          </Badge>
          <span className="text-[12px] text-muted-foreground">
            {typeof weighed.sure === 'number' ? `${percent(weighed.sure)} is asked` : ''}
            {typeof weighed.fixes === 'number' && typeof weighed.breaks === 'number'
              ? ` · fixes it ${percent(weighed.fixes)}, breaks something ${percent(weighed.breaks)}`
              : ''}
          </span>
        </div>
      ) : null}
      {weighed.in_doubt && weighed.why?.length ? (
        <ul className="grid gap-0.5">
          {weighed.why.map((reason) => (
            <li key={reason} className="text-muted-foreground">
              In doubt: {reason}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
