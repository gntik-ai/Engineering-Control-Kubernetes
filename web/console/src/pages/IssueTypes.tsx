import { Alert, Badge, Button, Card, CardBody, CardHeader, CardTitle, Link } from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { IssueRef, LoadError, When } from '../parts';
import { RouterLink, placeUrl } from '../router';
import { type Model, type Run, dollars, isAsking, some, whole } from './ChoiceRun';

type Kind = 'bug' | 'enhancement';
interface Quote {
  side: string;
  text: string;
  /** Whether the words are in the issue they are said to be from. */
  found: boolean;
}
interface Row {
  id: string;
  number: number | null;
  title: string;
  url: string | null;
}
interface Waiting extends Row {
  answer: Kind | 'unclear' | null;
  reason: string | null;
  quote: Quote | null;
  model: string | null;
  second: { answer: Kind | 'unclear' | null; reason: string | null; model: string | null } | null;
  /** Why it waits for the administrator. */
  why: 'agreed' | 'single' | 'unclear' | 'unchecked' | 'differ';
  stale: boolean;
}
interface Plan {
  to_ask: number;
  answer: Model | null;
  judge: Model | null;
  tokens: number;
  dollars: number | null;
  limit: number;
  spent: number;
  can_start: boolean;
  why_not: string | null;
}
interface Trial {
  candidates: number;
  asked: number;
  agreed: number;
  right: number;
  wrong: number;
  error: number | null;
  accepted: number;
  least: number;
  trusted: boolean;
  why: string;
  examples: { id: string; number: number | null; title: string; tag: Kind; said: Kind; reason: string | null }[];
  plan: Plan;
  run: Run | null;
}
interface Shown {
  untyped: number;
  /** Open issues that are enhancements because they stand under a User Story. */
  by_story: number;
  /** Of the tagged issues under a User Story, how many their tag calls a bug. */
  plan_rule: { tagged: number; bugs: number };
  waiting: number;
  needs_you: Waiting[];
  kept: number;
  labels: (Row & { type: Kind })[];
  plan: Plan;
  run: Run | null;
  trial: Trial;
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';
const named = (row: { number: number | null; title: string }) =>
  row.number ? `#${row.number} ${row.title}` : row.title;
const KINDS = { bug: 'Bug', enhancement: 'Enhancement', unclear: 'It cannot tell' } as const;
const kind = (value: keyof typeof KINDS | null) => KINDS[value ?? 'unclear'];
const WHY: Record<Waiting['why'], { says: string; tone: 'success' | 'warning' | 'neutral' }> = {
  agreed: { says: 'Two models say the same', tone: 'success' },
  differ: { says: 'The two models differ', tone: 'warning' },
  unclear: { says: 'A model cannot tell', tone: 'warning' },
  unchecked: { says: 'The passage is not in the issue', tone: 'warning' },
  single: { says: 'One model was asked', tone: 'neutral' },
};
const RUN_SAID: Record<Run['state'], string> = {
  queued: 'A run is about to ask',
  running: 'A run is asking',
  paused: 'The run is stopped',
  held: 'The run is on hold',
  complete: 'The last run finished',
  cancelled: 'You ended the last run',
  failed: 'The last run failed',
};
const cost = (plan: Plan) =>
  `${plan.answer?.model ?? 'A model'} answers and ${plan.judge?.model ?? 'a second model'} answers the same without seeing it. It is likely to cost ${
    plan.dollars === null ? 'a sum its account does not say' : 'about ' + dollars(plan.dollars)
  } and ${whole(plan.tokens)} tokens; ${dollars(plan.spent)} of this month's ${dollars(plan.limit)} are spent.`;

/** A run of either kind, with what it did and the buttons that stop, resume or end it. */
function RunBox({
  run,
  base,
  trial,
  onChanged,
}: {
  run: Run;
  base: string;
  trial: boolean;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const live = ['queued', 'running', 'paused', 'held'].includes(run.state);
  const control = (action: 'stop' | 'resume' | 'end') => {
    setBusy(action);
    setProblem(null);
    postJson(base + '/control', { action, trial })
      .then(onChanged)
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <p className="text-foreground">
        {RUN_SAID[run.state]}
        {!live && run.ended_at ? ' ' : ''}
        {!live && run.ended_at ? <When value={run.ended_at} /> : null}: {whole(run.done)} of{' '}
        {some(run.total, 'issue', 'issues')} asked about
        {run.judge ? `, ${whole(run.judge.agreed)} with both models saying the same` : ''}
        {run.failed ? `, ${whole(run.failed)} without an answer` : ''}. {whole(run.spent)} tokens
        {run.cost !== null && run.cost !== undefined ? `, ${dollars(run.cost)}` : ''}.
      </p>
      {run.detail ? <p className="text-muted-foreground">{run.detail}</p> : null}
      {live ? (
        <div className="flex flex-wrap gap-2">
          {isAsking(run) ? (
            <Button size="sm" variant="secondary" loading={busy === 'stop'} onClick={() => control('stop')}>
              Stop
            </Button>
          ) : (
            <Button size="sm" variant="secondary" loading={busy === 'resume'} onClick={() => control('resume')}>
              Resume
            </Button>
          )}
          <Button size="sm" variant="ghost" loading={busy === 'end'} onClick={() => control('end')}>
            End the run
          </Button>
        </div>
      ) : null}
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
    </div>
  );
}

/** One answer that waits, with what each model said, and the administrator's word on it. */
function Answer({ base, row, onDone }: { base: string; row: Waiting; onDone: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const send = (choice: Kind | 'aside') => {
    setBusy(choice);
    setProblem(null);
    postJson(`${base}/${row.id}`, { choice })
      .then(onDone)
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  const second = row.second;
  return (
    <li className="grid gap-2 rounded-lg border border-border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {row.number ? <IssueRef number={row.number} url={row.url} /> : null}
        <span className="font-medium text-foreground">{row.title}</span>
        <Badge tone={WHY[row.why].tone} size="sm">
          {WHY[row.why].says}
        </Badge>
        {row.stale ? (
          <Badge tone="warning" size="sm">
            The issue changed since: the next run asks again
          </Badge>
        ) : null}
      </div>
      <p>
        <span className="text-muted-foreground">{row.model ?? 'The first model'}: </span>
        <span className="text-foreground">{kind(row.answer)}</span>
        {row.reason ? `. ${row.reason}` : ''}
        {row.quote ? (
          <span className="text-muted-foreground">
            {' '}
            &ldquo;{row.quote.text}&rdquo;
            {row.quote.found ? '' : ' (these words are not in the issue)'}
          </span>
        ) : null}
      </p>
      {second ? (
        <p>
          <span className="text-muted-foreground">{second.model ?? 'The second model'}: </span>
          <span className="text-foreground">{kind(second.answer)}</span>
          {second.reason ? `. ${second.reason}` : ''}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2" role="group" aria-label={`Type of ${named(row)}`}>
        <Button size="sm" variant="secondary" loading={busy === 'bug'} onClick={() => send('bug')}>
          It is a bug
        </Button>
        <Button size="sm" variant="secondary" loading={busy === 'enhancement'} onClick={() => send('enhancement')}>
          It is an enhancement
        </Button>
        <Button size="sm" variant="ghost" loading={busy === 'aside'} onClick={() => send('aside')}>
          Set aside
        </Button>
      </div>
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
    </li>
  );
}

/**
 * Bug or enhancement, for the issues no tag gives a type: two models say, a trial on
 * tagged issues says whether the two can be trusted, and the labels go to GitHub in a
 * batch the administrator approves.
 */
export function IssueTypes({ project }: { project: string }) {
  const base = 'projects/' + encodeURIComponent(project) + '/issue-types';
  const [fast, setFast] = useState(false);
  const shown = useResource<Shown>(apiUrl(base), fast ? 4000 : 20000, { keepPreviousData: true });
  const [asking, setAsking] = useState<'run' | 'trial' | 'agreed' | 'labels' | null>(null);
  const data = shown.data;
  useEffect(() => setFast(isAsking(data?.run ?? null) || isAsking(data?.trial.run ?? null)), [data]);
  if (!data) return <LoadError resource={shown} />;
  const { plan, trial } = data;
  const agreed = data.needs_you.filter((row) => row.why === 'agreed' && !row.stale).length;
  const settings = placeUrl(project, 'settings');
  const reload = () => shown.reload();
  return (
    <Card id="issue-types" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Bug or enhancement</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3 text-sm">
        <p className="text-muted-foreground">
          A queue holds one type of work, so an issue has to be a bug or an enhancement before it can be queued. A tag
          decides first: your word, the type on GitHub, a label, the title. Then the plan: a bug belongs to no User
          Story, so an issue that stands under one is an enhancement, and no model is asked. For the issues that
          neither says, on your word a model reads the issue and says which it is, with the passage that shows it, and
          a second model of another maker answers the same without seeing the first. The models are those of{' '}
          <Link render={<RouterLink href={settings} />}>Reviews, Settings</Link>, and a run counts toward what this
          project&rsquo;s reviews may cost.
        </p>
        <LoadError resource={shown} />
        {data.by_story ? (
          <p className="text-foreground">
            {some(data.by_story, 'open issue is an enhancement', 'open issues are enhancements')} because{' '}
            {data.by_story === 1 ? 'it stands' : 'they stand'} under a User Story and no tag calls{' '}
            {data.by_story === 1 ? 'it' : 'them'} a bug.{' '}
            <span className="text-muted-foreground">
              {data.plan_rule.tagged
                ? `Of the ${some(data.plan_rule.tagged, 'issue that carries a tag and stands', 'issues that carry a tag and stand')} under a User Story, ${some(data.plan_rule.bugs, 'is', 'are')} tagged a bug.`
                : 'No issue that carries a tag stands under a User Story, so this cannot be checked against tags here.'}{' '}
              Say on an issue that it is a bug, and it is one.
            </span>
          </p>
        ) : null}
        <p className="text-foreground">
          {some(data.untyped, 'open issue carries', 'open issues carry')} no type.{' '}
          {plan.to_ask ? `A run would ask about ${plan.to_ask === 1 ? 'one' : whole(plan.to_ask)}. ${cost(plan)}` : ''}
        </p>
        {plan.to_ask && plan.why_not ? <Alert tone="warning" title={plan.why_not} /> : null}
        {plan.to_ask ? (
          <div>
            <Button disabled={!plan.can_start} onClick={() => setAsking('run')}>
              Ask what {plan.to_ask === 1 ? 'it is' : 'they are'}
            </Button>
          </div>
        ) : null}
        {data.run ? <RunBox run={data.run} base={base} trial={false} onChanged={reload} /> : null}

        <h3 className="font-medium text-foreground">Whether the two can be trusted</h3>
        <p className="text-muted-foreground">
          The same question is asked about issues that do carry a tag, with the tag hidden. Where the two models agree,
          their answer is compared with the tag. Only when at least {whole(trial.least)} were compared and no more than{' '}
          {(trial.accepted * 100).toFixed(0)}% were wrong are agreed answers kept without you; until then every answer
          waits for you below.
        </p>
        <p className="text-foreground">
          <Badge tone={trial.trusted ? 'success' : 'neutral'} size="sm">
            {trial.trusted ? 'Agreed answers are kept' : 'Every answer waits for you'}
          </Badge>{' '}
          {trial.why}
          {trial.asked
            ? ` Asked about ${whole(trial.asked)} of ${some(trial.candidates, 'tagged issue', 'tagged issues')}.`
            : ` ${some(trial.candidates, 'tagged issue', 'tagged issues')} can be tried.`}
        </p>
        {trial.plan.to_ask && trial.plan.why_not ? <Alert tone="warning" title={trial.plan.why_not} /> : null}
        {trial.plan.to_ask ? (
          <div>
            <Button variant="secondary" disabled={!trial.plan.can_start} onClick={() => setAsking('trial')}>
              {trial.asked ? 'Go on with the trial' : 'Run the trial'}
            </Button>
          </div>
        ) : null}
        {trial.run ? <RunBox run={trial.run} base={base} trial onChanged={reload} /> : null}
        {trial.examples.length ? (
          <details>
            <summary>
              {some(trial.wrong, 'issue was', 'issues were')} typed otherwise than the tag says
            </summary>
            <ul className="mt-2 grid gap-1">
              {trial.examples.map((row) => (
                <li key={row.id}>
                  <span className="text-foreground">{named(row)}</span>: the tag says {kind(row.tag).toLowerCase()}, the
                  two say {kind(row.said).toLowerCase()}
                  {row.reason ? `. ${row.reason}` : ''}
                </li>
              ))}
            </ul>
          </details>
        ) : null}

        {data.waiting ? (
          <>
            <h3 className="font-medium text-foreground">{some(data.waiting, 'answer waits', 'answers wait')} for you</h3>
            {agreed ? (
              <div>
                <Button variant="secondary" onClick={() => setAsking('agreed')}>
                  Keep the {whole(agreed)} the two agree on
                </Button>
              </div>
            ) : null}
            <ul className="grid gap-2">
              {data.needs_you.map((row) => (
                <Answer key={row.id} base={base} row={row} onDone={reload} />
              ))}
            </ul>
            {data.waiting > data.needs_you.length ? (
              <p className="text-xs text-muted-foreground">
                The first {whole(data.needs_you.length)} are shown; the rest follow as these are decided.
              </p>
            ) : null}
          </>
        ) : null}

        {data.kept ? (
          <>
            <h3 className="font-medium text-foreground">Labels for GitHub</h3>
            <p className="text-foreground">
              {some(data.kept, 'issue has', 'issues have')} a type the two models gave.{' '}
              {data.labels.length
                ? `${some(data.labels.length, 'of them has', 'of them have')} no label for it on GitHub yet: nothing is written there until you approve the batch.`
                : 'The labels of all of them were approved.'}
            </p>
            {data.labels.length ? (
              <>
                <details>
                  <summary>The batch</summary>
                  <ul className="mt-2 grid gap-1">
                    {data.labels.map((row) => (
                      <li key={row.id}>
                        <IssueRef number={row.number} url={row.url} /> <span className="text-foreground">{row.title}</span>
                        : {kind(row.type).toLowerCase()}
                      </li>
                    ))}
                  </ul>
                </details>
                <div>
                  <Button variant="secondary" onClick={() => setAsking('labels')}>
                    Approve the labels
                  </Button>
                </div>
              </>
            ) : null}
          </>
        ) : null}

        {asking === 'run' ? (
          <Confirm
            title="Ask what these issues are?"
            about={`${some(plan.to_ask, 'issue with no type is', 'issues with no type are')} asked about: the title, the text and the labels are sent. ${cost(plan)} ${
              trial.trusted
                ? 'Where both say the same from a passage that is in the issue, the type is kept; the rest waits for you.'
                : 'Every answer waits for you: no trial says yet that the two can be trusted.'
            } Nothing is written to GitHub.`}
            action="Ask about them"
            run={() => postJson(base + '/runs', { trial: false })}
            onClose={() => setAsking(null)}
            onDone={reload}
          />
        ) : null}
        {asking === 'trial' ? (
          <Confirm
            title="Run the trial on tagged issues?"
            about={`${some(trial.plan.to_ask, 'tagged issue is', 'tagged issues are')} asked about, with what says their type left out. ${cost(trial.plan)} Nothing is changed by a trial: it only measures how often the two type an issue as its tag does.`}
            action="Run the trial"
            run={() => postJson(base + '/runs', { trial: true })}
            onClose={() => setAsking(null)}
            onDone={reload}
          />
        ) : null}
        {asking === 'agreed' ? (
          <Confirm
            title={`Keep the ${whole(agreed)} the two agree on?`}
            about="Each of these issues gets the type both models gave it, and can be queued. You can change a type on the issue at any time. Nothing is written to GitHub: their labels wait in the batch below."
            action="Keep them"
            run={() => postJson(base + '/agreed')}
            onClose={() => setAsking(null)}
            onDone={reload}
          />
        ) : null}
        {asking === 'labels' ? (
          <Confirm
            title={`Write ${some(data.labels.length, 'label', 'labels')} to GitHub?`}
            about="Each issue of the batch gets the label of its type on GitHub, as it does when you say the type yourself. A label can be taken off again there or by changing the type here."
            action="Approve the labels"
            run={() => postJson(base + '/labels')}
            onClose={() => setAsking(null)}
            onDone={reload}
          />
        ) : null}
      </CardBody>
    </Card>
  );
}
